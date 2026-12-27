"""Files written in parts (docs/spec/programs.md §10.1): a file larger than one request.

A client names an **upload**: the path, an id of its own, and the whole file's ``size`` and
``sha256``. Every call carries all four; together with the scope they say which parts belong together,
so two uploads, also to one path, never mix.

- ``write_part``: the bytes at ``offset``. Parts come in order, without gaps. The same part again is ok.
- ``write_end``: puts the file at its path, whole, if the parts are exactly the ``size`` bytes with that
  ``sha256``. Else it is refused, and what was at the path stays.
- ``write_status``: where the next part starts (a client that continues after a failure asks this).
- ``write_cancel``: forgets the parts.

**Staged in the storage itself**, under ``STAGE`` at the root of the resource:
``<scope>/<upload>/<offset>-<length>``, one immutable file or object per part, the same on every
backend. So another Worker continues an upload, and nothing about it is in a state. The place is no
user's path (``targets.hidden``), and a Sandbox gets nothing below a ``.entelia`` directory.

**Whole or not at all.** ``write_end`` reads the parts, and the backend's ``place`` publishes the
file in one atomic step (a rename, a PUT) after the last byte was checked. A kill before that step leaves
the path as it was; after it, the file is there. Then ``ended`` is written with the answer, and the
parts are removed: the same call again finds the answer. Between the two steps the same call again
publishes the same bytes once more, as a repeated ``write`` does. So every one of these calls is
``idempotent`` (SEL4).

**Bounds** (the executor's committed ``limits``, the same on every Worker): ``max_file_bytes`` for one file;
``upload_bytes`` for all parts staged in one scope; ``OPEN`` uploads in one scope. Uploads with no new part for
``upload_ttl_s`` are removed by ``sweep``, a guarded step of the Workspace's own state function (workspace.md §5.1
(f)), never by a thread.

**For management** (workspace.md §4.2): ``staged`` lists the uploads under way, each named by an ``id``
``<scope dir>/<upload name>``, an identifier for the management end and never authority; ``cancel`` removes one."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Iterator, TypeGuard

from entelia_std import bounds
from entelia_std import protocol as P

STAGE = "/.entelia/uploads"
ENDED = "ended"
PART = 720 << 10  # bytes of a part: in base64 it fits in the gateway's default body of 1 MiB
OPEN = 16  # uploads under way in one scope
KEPT = 32  # ended uploads whose answer is kept, in one scope
NAME = re.compile(r"(\d{15})-(\d{7})")
OPS = ("write_part", "write_end", "write_status", "write_cancel")


ID = re.compile(r"[0-9a-f]{24}/[0-9a-f]{32}")


def part_most() -> int:
    return min(PART, (bounds.content() - bounds.SMALL) // 4 * 3)


def scope_dir(prefix: str) -> str:
    return f"{STAGE}/{hashlib.sha256(prefix.encode()).hexdigest()[:24]}"


def natural(v: Any) -> TypeGuard[int]:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


class Upload:
    """One upload, as the storage has it: its parts, read once."""

    def __init__(self, store: Any, resource: str, prefix: str, path: str, req: dict) -> None:
        self.store, self.resource = store, resource
        self.size, self.sha256 = req["size"], req["sha256"]
        self.scope = scope_dir(prefix)
        self.name = hashlib.sha256(json.dumps([path, req["upload"], self.size, self.sha256]).encode()).hexdigest()[:32]
        self.dir = f"{self.scope}/{self.name}"
        self.uploads: dict[str, dict[str, tuple[int, float]]] = {}  # of the scope: upload → {name: (bytes, age)}
        for rel, size, age in store.tree(resource, self.scope):
            upload, _, name = rel.partition("/")
            self.uploads.setdefault(upload, {})[name] = (size, age)
        self.parts = {int(m[1]): int(m[2]) for n in self.uploads.get(self.name, {}) if (m := NAME.fullmatch(n))}

    @property
    def ended(self) -> dict | None:
        if ENDED not in self.uploads.get(self.name, {}):
            return None
        return json.loads(self.store.read_bytes(self.resource, "/", f"{self.dir}/{ENDED}") or b"null")

    def file(self, offset: int, length: int) -> str:
        return f"{self.dir}/{offset:015d}-{length:07d}"

    def chain(self) -> list[tuple[int, int]]:
        """The parts from 0 on without a gap."""
        out, at = [], 0
        while at in self.parts:
            out.append((at, self.parts[at]))
            at += self.parts[at]
        return out

    @property
    def next(self) -> int:
        return sum(n for _, n in self.chain())

    def bytes(self) -> Iterator[bytes]:
        """The whole file, checked: ``Wrong`` after its last byte if it is not the one announced."""
        digest, size = hashlib.sha256(), 0
        for at, n in self.chain():
            data = self.store.read_bytes(self.resource, "/", self.file(at, n))
            if data is None or len(data) != n:
                raise Wrong("missing_part", next=at)  # removed since it was listed
            digest.update(data)
            size += n
            yield data
        if size != self.size or digest.hexdigest() != self.sha256:
            raise Wrong("wrong_sha256")         # the parts are not the file announced

    def drop_parts(self) -> None:
        for at, n in self.parts.items():
            self.store.delete(self.resource, "/", self.file(at, n))

    def remove(self, name: str | None = None) -> None:
        self.store.remove(self.resource, f"{self.scope}/{name or self.name}")


class Wrong(Exception):
    """What was sent is not the file announced: nothing was published. The refusal's name and typed detail."""

    def __init__(self, why: str, **detail: Any) -> None:
        super().__init__(why)
        self.why, self.detail = why, detail

    def refusal(self) -> dict:
        return refuse(self.why, **self.detail)


def refuse(why: str, **detail: Any) -> dict:
    """A refusal: the reason's name, then a typed detail where there is one (workspace.md §5, parts)."""
    return {"refused": {"why": why, **detail} if detail else why}


def operate(store: Any, resource: str, prefix: str, path: str, req: dict, limits: Any) -> dict:
    """One of ``OPS``, on a path already checked against the scope."""
    op, upload, size, sha = req["op"], req.get("upload"), req.get("size"), req.get("sha256")
    if not isinstance(upload, str) or not 0 < len(upload) <= 128 or not natural(size) \
            or not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha):
        field = "upload" if not isinstance(upload, str) or not 0 < len(upload) <= 128 else "size" if not natural(size) else "sha256"
        return refuse("bad_request", field=field)
    if not hasattr(store, "place"):
        return refuse("unsupported")            # this storage takes no file in parts
    if size > limits.max_file_bytes:
        return refuse("too_large", size=size, most=limits.max_file_bytes)
    up = Upload(store, resource, prefix, path, req)
    if op == "write_cancel":
        up.remove()
        return P.ok()
    ended = up.ended
    if op == "write_status":
        return P.ok({"next": size if ended else up.next, "ended": ended is not None, "part_bytes": part_most(),
                     "max_bytes": limits.max_file_bytes})
    at = store.stat(resource, prefix, path)  # a link on the way, or a directory there: refused before any part is kept
    if at is not None and at["kind"] != "file":
        return refuse("not_a_file")
    if op == "write_end":
        if ended:
            up.drop_parts()  # a kill may have left some
        return ended or end(up, prefix, path, req)
    return refuse("ended") if ended else part(up, req, limits)


def part(up: Upload, req: dict, limits: Any) -> dict:
    from .requests import decoded
    offset, data = req.get("offset"), decoded(req.get("data"))
    if not natural(offset):
        return refuse("bad_request", field="offset")
    if not data:
        return refuse("bad_request", field="data")
    if len(data) > part_most():
        return refuse("too_large", size=len(data), most=part_most())
    if offset + len(data) > up.size:
        return refuse("beyond_size", size=up.size)
    here = up.next
    if offset > here or offset < here and up.parts.get(offset) != len(data):
        return refuse("wrong_order", next=here)
    if offset == here:
        under_way = [u for u, names in up.uploads.items() if ENDED not in names]
        if up.name not in under_way and len(under_way) >= OPEN:
            return refuse("too_many_uploads", most=OPEN)
        staged = sum(size for names in up.uploads.values() for size, _ in names.values())
        if staged + len(data) > limits.upload_bytes:
            return refuse("quota", staged=staged, most=limits.upload_bytes)
    if not up.store.create(up.resource, "/", up.file(offset, len(data)), data):
        return refuse("part_conflict", offset=offset)     # another part was sent for this offset
    return P.ok({"next": max(here, offset + len(data)), "size": up.size})


def end(up: Upload, prefix: str, path: str, req: dict) -> dict:
    if up.next != up.size:
        return refuse("missing_part", next=up.next)
    try:
        placed = up.store.place(up.resource, prefix, path, up.bytes(), req.get("exclusive") is True, up.dir)
    except Wrong as e:
        if e.why == "wrong_sha256":
            up.remove()  # these parts can never be that file: the client begins again
        return e.refusal()
    if placed or digest_of(up.store, up.resource, prefix, path, up.size) == up.sha256:  # a retry of an exclusive one is ok
        out = P.ok({"size": up.size, **{k: v for k, v in (up.store.stat(up.resource, prefix, path) or {}).items() if k == "version"}})
    else:
        out = refuse("exists")
    up.store.write(up.resource, "/", f"{up.dir}/{ENDED}", json.dumps(out))
    up.drop_parts()
    done = sorted((names[ENDED][1], u) for u, names in up.uploads.items() if ENDED in names)
    for _, old in done[KEPT - 1:]:  # the oldest answers go
        up.remove(old)
    return out


def digest_of(store: Any, resource: str, prefix: str, path: str, size: int) -> str | None:
    """The sha256 of the file at ``path``, if it has ``size`` bytes."""
    if (store.stat(resource, prefix, path) or {}).get("size") != size:
        return None
    digest = hashlib.sha256()
    for at in range(0, size, 8 << 20):
        digest.update(store.read_range(resource, prefix, path, at, min(8 << 20, size - at)) or b"")
    return digest.hexdigest()


# ---- uploads nobody continues ------------------------------------------------------------------------


def sweep(store: Any, resource: str, older_than: float) -> int:
    """Removes every upload with nothing new for ``older_than`` seconds; how many."""
    newest: dict[str, float] = {}
    for rel, _, age in store.tree(resource, STAGE):
        upload = "/".join(rel.split("/")[:2])
        newest[upload] = min(age, newest.get(upload, age))
    old = [u for u, age in newest.items() if age > older_than]
    for u in old:
        store.remove(resource, f"{STAGE}/{u}")
    return len(old)


def staged(store: Any, resource: str) -> dict[str, tuple[int, float]]:
    """Every upload staged in the storage, by its ``id``: the bytes of its files and the age of its newest one."""
    out: dict[str, tuple[int, float]] = {}
    for rel, size, age in store.tree(resource, STAGE):
        upload = "/".join(rel.split("/")[:2])
        if ID.fullmatch(upload):
            n, newest = out.get(upload, (0, age))
            out[upload] = (n + size, min(age, newest))
    return out


def cancel(store: Any, resource: str, id_: str) -> bool:
    """Removes the upload ``id_`` (never a caller's file): whether something was staged."""
    scope, name = id_.split("/")
    if not any(rel.split("/")[0] == name for rel, _, _ in store.tree(resource, f"{STAGE}/{scope}")):
        return False
    store.remove(resource, f"{STAGE}/{id_}")
    return True
