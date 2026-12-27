"""The holder's side of an attachment (attachment.md): the Sandbox's own storage modules for the kinds it asks for.

An attachment is the issuer's typed answer to ``attach`` (attachment.md §4.1): ``{kind, connection, resource, scope:
{prefix, mode}, excluded, versions_return, conditional, proof, credential, enforced}``. The Sandbox depends on that
answer and on the published rules of its kind (attachment.md §4.3), never on the issuer's state, configuration or
code. Its Worker reaches ``resource`` by **its own** configuration (``sandbox_storage: {resource: directory}``,
``sandbox_s3: {resource: {endpoint, bucket, root?, region?, access_key_env, secret_key_env}}``; where these are
absent, the deployment's shared ``storage`` and ``s3`` maps, read in the same form). That Worker could reach the
whole resource: the scope, the mode and the excluded paths are kept by this code alone (``enforced: holder``, a
trusted-Worker limit, never isolation; attachment.md §3).

A runtime keeps a copy of the scope in its own directory, plus a manifest: each file's digest as last agreed with
the storage.

- **Before a command** (``refresh``): files the storage changed since the manifest are pulled in, where the copy is
  unchanged; changed on both sides is a conflict (the copy is kept).
- **After a command** (``write_back``, ``rw`` only; the Sandbox's own ``SYNC`` step, never part of running it): each file the command changed is replaced **conditionally** by
  the kind's method (items 5 and 6): only if the storage still holds what the manifest says, or already exactly the
  command's content. A writer in between makes it a conflict, never a lost update. A store that cannot delete
  conditionally leaves the file and reports it ``not_deleted``.
- The manifest is saved only at the end of a pull or a write-back, so a lost one is repeated safely.

Anything that cannot be attached raises ``NotAttachable`` **before a command**: an unknown kind or resource, a
storage that is not the attached resource, a scope leaving its resource, a key leaving the scope, a scope over the
size limit, a storage that does not answer. Excluded paths are never copied in, counted, listed or written."""

from __future__ import annotations

import fcntl
import fnmatch
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterator

KINDS = ("filesystem/v1", "s3/v1")  # what this holder implements, best first
IDENTITY = ".entelia-resource"      # item 2 of both kinds: the storage's identity at its root, never synchronised
ALWAYS = ("/.entelia-resource", "**/.entelia")  # excluded whatever the issuer says (attachment.md §9)


class NotAttachable(Exception):
    """The attachment cannot be used: nothing ran. ``why`` is a short reason for ``not_attachable {why}``."""

    def __init__(self, message: str, why: str = "storage") -> None:
        super().__init__(message)
        self.why = why


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rel_ok(rel: str) -> bool:
    parts = rel.split("/")
    return bool(rel) and not rel.startswith("/") and all(p not in ("", ".", "..") for p in parts) and "\x00" not in rel


def _norm(prefix: Any) -> str:
    return "/" + os.path.normpath("/" + str(prefix or "/")).strip("/")


# ---- excluded paths (attachment.md §4.1 ``excluded``, §9) ------------------------------------------------------


def _matches(pattern: list[str], parts: list[str]) -> bool:
    if not pattern:
        return not parts
    if pattern[0] == "**":
        return any(_matches(pattern[1:], parts[i:]) for i in range(len(parts) + 1))
    return bool(parts) and fnmatch.fnmatchcase(parts[0], pattern[0]) and _matches(pattern[1:], parts[1:])


class Excluded:
    """The excluded patterns of an attachment, relative to the resource root; a path is excluded when it or any
    folder above it matches one."""

    def __init__(self, attachment: dict) -> None:
        self.prefix = _norm(attachment["scope"]["prefix"]).strip("/")
        self.patterns = [p.strip("/").split("/") for p in {*ALWAYS, *(attachment.get("excluded") or [])} if p.strip("/")]

    def __call__(self, rel: str) -> bool:
        parts = [p for p in (self.prefix + "/" + rel).split("/") if p]
        return any(_matches(pat, parts[:n]) for n in range(1, len(parts) + 1) for pat in self.patterns)


# ---- the two kinds (attachment.md §4.3) --------------------------------------------------------------------------


class FsScope:
    """``filesystem/v1``: a directory this Worker binds ``resource`` to."""

    def __init__(self, cfg: dict[str, Any], attachment: dict, whole: bool = False) -> None:
        dirs = cfg.get("sandbox_storage") or cfg.get("storage") or {}
        resource = attachment["resource"]
        if resource not in dirs:
            raise NotAttachable(f"no filesystem storage {resource!r} here", "storage")
        self.base = Path(os.path.realpath(dirs[resource]))
        prefix = "/" if whole else _norm(attachment["scope"]["prefix"])
        src = os.path.realpath(self.base / prefix.lstrip("/"))  # item 3: the prefix's real path stays inside the root
        if src != str(self.base) and not src.startswith(str(self.base).rstrip("/") + "/"):
            raise NotAttachable("the scope's directory is outside its resource", "confinement")
        self.dir = Path(src)
        self.excluded = (lambda rel: False) if whole else Excluded(attachment)
        self.proof = bool(attachment.get("proof"))

    def identity(self) -> bytes | None:
        p = self.base / IDENTITY
        return p.read_bytes() if p.is_file() and not p.is_symlink() else None

    def files(self) -> Iterator[tuple[str, int]]:
        if not self.dir.is_dir():
            return
        for root, dirs, names in os.walk(self.dir):
            here = Path(root)
            dirs[:] = [d for d in dirs if not self.excluded(str((here / d).relative_to(self.dir)))]
            for n in names:
                p = here / n
                if p.is_symlink() or not p.is_file():
                    continue  # item 3: only regular files are synchronised; links stay where they are
                rel = str(p.relative_to(self.dir))
                if not self.excluded(rel):
                    yield rel, p.lstat().st_size

    def _path(self, rel: str) -> Path:
        if not _rel_ok(rel) or self.excluded(rel):
            raise NotAttachable(f"a name leaves the scope: {rel!r}", "confinement")
        p = self.dir / rel
        real = os.path.realpath(p.parent)
        if real != str(self.dir) and not real.startswith(str(self.dir) + "/"):
            raise NotAttachable(f"a name leaves the scope: {rel!r}", "confinement")
        return p

    def read(self, rel: str) -> bytes | None:
        p = self._path(rel)
        return p.read_bytes() if p.is_file() and not p.is_symlink() else None

    def _locked_dir(self, rel: str, create: bool) -> int | None:
        """Item 5: the file's directory, opened without following a link and locked (exclusive ``flock``); None
        if it is absent and not ``create``."""
        p = self._path(rel)
        if create:
            p.parent.mkdir(parents=True, exist_ok=True)
            self._path(rel)  # again, now that the parents exist
        try:
            d = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return None
        fcntl.flock(d, fcntl.LOCK_EX)
        return d

    @staticmethod
    def _current(d: int, name: str) -> str | None:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=d)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as f:
            return digest(f.read())

    def put_if(self, rel: str, allowed: set, data: bytes, tag: str | None = None) -> str:
        """Item 5: ``data`` written only if the stored file's digest (None: absent) is in ``allowed``, compared and
        replaced under the lock, durable on ``done``: "done" or "conflict"."""
        d, name = self._locked_dir(rel, create=True), rel.rsplit("/", 1)[-1]
        if d is None:  # created just above and removed meanwhile by another writer: not what was compared
            return "conflict"
        try:
            if self._current(d, name) not in allowed:
                return "conflict"
            tmp = f".{name}.{os.getpid()}.{os.urandom(4).hex()}.part"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=d)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                if self.proof and tag:  # item 7: the request tag, before the rename
                    try:
                        os.setxattr(f.fileno(), "user.entelia.call", tag.encode())
                    except OSError:
                        pass
                os.fsync(f.fileno())
            os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
            os.fsync(d)
            return "done"
        finally:
            os.close(d)

    def delete_if(self, rel: str, allowed: set, tag: str | None = None) -> str:
        """Item 6: the same lock, compare, ``unlink``, ``fsync`` the directory."""
        d, name = self._locked_dir(rel, create=False), rel.rsplit("/", 1)[-1]
        if d is None:
            return "done" if None in allowed else "conflict"
        try:
            now = self._current(d, name)
            if now not in allowed:
                return "conflict"
            if now is not None:
                os.unlink(name, dir_fd=d)
                os.fsync(d)
            return "done"
        finally:
            os.close(d)


class S3Scope:
    """``s3/v1``: an endpoint, bucket and optional root this Worker binds ``resource`` to, with its own keys."""

    def __init__(self, cfg: dict[str, Any], attachment: dict, whole: bool = False) -> None:
        t = (cfg.get("sandbox_s3") or cfg.get("s3") or {}).get(attachment["resource"])
        if t is None:
            raise NotAttachable(f"no s3 storage {attachment['resource']!r} here", "storage")
        try:
            import boto3
            from botocore.config import Config
        except ImportError as e:
            raise NotAttachable("the s3 kind needs entelia-sandbox[s3]", "storage") from e
        prefix = "" if whole else _norm(attachment["scope"]["prefix"]).lstrip("/")
        key = "/".join(p for p in (str(t.get("root", "")).strip("/"), prefix) if p)
        self.base = f"{key}/" if key else ""
        self.bucket = t["bucket"]
        self.excluded = (lambda rel: False) if whole else Excluded(attachment)
        self.proof = bool(attachment.get("proof"))
        # item 6: a conditional delete only where the attachment says the store honours it
        self.conditional_delete = (attachment.get("conditional") or {}).get("delete") is True
        self.client = boto3.client("s3", endpoint_url=t["endpoint"], region_name=t.get("region", "us-east-1"),
                                   aws_access_key_id=os.environ.get(t["access_key_env"]),
                                   aws_secret_access_key=os.environ.get(t["secret_key_env"]),
                                   config=Config(s3={"addressing_style": "path"},
                                                 # one attempt per request (attachment.md change 3): a conditional PUT
                                                 # the client sent again after the first landed would answer 412, and
                                                 # the holder's own write would be reported a conflict
                                                 retries={"total_max_attempts": 1, "mode": "standard"},
                                                 connect_timeout=5, read_timeout=30))

    def identity(self) -> bytes | None:
        return self.read(IDENTITY)  # made with ``whole``: the resource's root

    def files(self) -> Iterator[tuple[str, int]]:
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=self.base):
            for o in page.get("Contents", []):
                rel = o["Key"][len(self.base):]
                if not _rel_ok(rel):  # item 3
                    raise NotAttachable(f"a key leaves the scope: {o['Key']!r}", "confinement")
                if not self.excluded(rel):
                    yield rel, o["Size"]

    def read(self, rel: str) -> bytes | None:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self.base + rel)["Body"].read()
        except self.client.exceptions.NoSuchKey:
            return None

    def _current(self, rel: str) -> tuple[str | None, str | None]:
        """The stored object's digest and ETag, or (None, None) if absent."""
        try:
            got = self.client.get_object(Bucket=self.bucket, Key=self.base + rel)
        except self.client.exceptions.NoSuchKey:
            return None, None
        return digest(got["Body"].read()), got["ETag"]

    def _precondition(self, e: Exception) -> bool:
        return getattr(e, "response", {}).get("Error", {}).get("Code") in ("PreconditionFailed", "412")

    def put_if(self, rel: str, allowed: set, data: bytes, tag: str | None = None) -> str:
        """Item 5: ``If-Match`` on the compared ETag, ``If-None-Match: *`` when it was absent; 412 is a conflict."""
        if not _rel_ok(rel) or self.excluded(rel):
            raise NotAttachable(f"a name leaves the scope: {rel!r}", "confinement")
        now, etag = self._current(rel)
        if now not in allowed:
            return "conflict"
        cond = {"IfMatch": etag} if etag is not None else {"IfNoneMatch": "*"}
        meta = {"Metadata": {"entelia-call": tag}} if self.proof and tag else {}
        try:
            self.client.put_object(Bucket=self.bucket, Key=self.base + rel, Body=data, **cond, **meta)
        except self.client.exceptions.ClientError as e:
            if self._precondition(e):
                return "conflict"
            raise
        return "done"

    def delete_if(self, rel: str, allowed: set, tag: str | None = None) -> str:
        if not _rel_ok(rel) or self.excluded(rel):
            return "conflict"
        now, etag = self._current(rel)
        if now not in allowed:
            return "conflict"
        if now is None:
            return "done"
        if not self.conditional_delete:
            return "unsupported"
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self.base + rel, IfMatch=etag)
        except self.client.exceptions.ClientError as e:
            if self._precondition(e):
                return "conflict"
            raise
        return "done"


SCOPES: dict[str, type[FsScope] | type[S3Scope]] = {"filesystem/v1": FsScope, "s3/v1": S3Scope}


def scope(cfg: dict[str, Any], attachment: dict) -> Any:
    """The storage module of the attachment's kind, after item 2: the storage this Worker reaches says it is the
    attached resource (checked on every use, so a storage swapped behind the same configuration is noticed)."""
    kind = SCOPES.get(attachment.get("kind"))
    if kind is None:
        raise NotAttachable(f"no storage kind {attachment.get('kind')!r} here", "kind")
    if Excluded(attachment)(""):
        raise NotAttachable("the scope is an excluded path", "excluded")
    try:
        found = json.loads(kind(cfg, attachment, whole=True).identity() or b"null")
    except ValueError:
        found = None
    name = found.get("resource") if isinstance(found, dict) else None
    if name != attachment["resource"]:
        raise NotAttachable(f"the storage bound here as {attachment['resource']!r} is "
                            f"{'unstamped' if name is None else repr(name)}", "identity")
    return kind(cfg, attachment)


def _guard(f: Any) -> Any:
    def call(*a: Any, **k: Any) -> Any:
        try:
            return f(*a, **k)
        except NotAttachable:
            raise
        except Exception as e:  # noqa: BLE001 — the storage failed: not attached, nothing runs
            raise NotAttachable(f"storage: {type(e).__name__}: {e}", "storage") from None
    return call


def local_files(work: Path, excluded: Any) -> dict[str, Path]:
    """The regular files of a runtime's copy that are part of the scope."""
    out = {}
    for root, dirs, names in os.walk(work):
        here = Path(root)
        dirs[:] = [d for d in dirs if not excluded(str((here / d).relative_to(work)))]
        for n in names:
            p = here / n
            rel = str(p.relative_to(work))
            if p.is_file() and not p.is_symlink() and not excluded(rel):
                out[rel] = p
    return out


LISTED = 200  # the names one list of an answer gives, and its bytes: an answer is committed several times
LISTED_BYTES = 16 << 10


def listed(names: list[str]) -> tuple[list[str], bool]:
    """``names`` as an answer tells them, and whether that is all of them (``Changes.complete``). A name that is not
    Unicode is told with its bytes replaced (the answer could not be committed otherwise)."""
    out, size = [], 0
    for n in names[:LISTED]:
        n = n.encode(errors="replace").decode()
        size += len(n.encode())
        if size > LISTED_BYTES:
            break
        out.append(n)
    return out, len(out) == len(names)


def _load(manifest: Path) -> dict[str, str]:
    return json.loads(manifest.read_text()) if manifest.exists() else {}


def _save(manifest: Path, m: dict[str, str]) -> None:
    tmp = manifest.with_suffix(".part")
    tmp.write_text(json.dumps(m, sort_keys=True))
    os.replace(tmp, manifest)


@_guard
def materialize(cfg: dict[str, Any], attachment: dict, work: str, max_bytes: int, manifest: str) -> None:
    """Copies the scope into ``work`` (a new runtime) and records the manifest."""
    sc, m, total, top = scope(cfg, attachment), {}, 0, Path(work)
    for rel, size in list(sc.files()):
        total += size
        if total > max_bytes:
            raise NotAttachable(f"the scope is over {max_bytes} bytes", "size")
        data = sc.read(rel)
        if data is None:
            continue
        p = top / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        m[rel] = digest(data)
    _save(Path(manifest), m)


@_guard
def refresh(cfg: dict[str, Any], attachment: dict, work: str, manifest: str, max_bytes: int) -> dict:
    """Pulls the storage's changes since the manifest into ``work`` where the copy is unchanged: ``{pulled,
    conflicts, complete}``."""
    sc, top, man = scope(cfg, attachment), Path(work), Path(manifest)
    m = _load(man)
    local = local_files(top, sc.excluded)
    remote = dict(sc.files())
    if sum(remote.values()) > max_bytes:
        raise NotAttachable(f"the scope is over {max_bytes} bytes", "size")
    pulled, conflicts = [], []
    for rel in sorted(set(remote) | set(m)):
        data = sc.read(rel) if rel in remote else None
        theirs = digest(data) if data is not None else None
        if theirs == m.get(rel):
            continue  # the storage did not change it
        mine = digest(local[rel].read_bytes()) if rel in local else None
        if mine != m.get(rel) and mine != theirs:
            conflicts.append(rel)
            continue
        if data is None:
            if rel in local:
                local[rel].unlink()
            m.pop(rel, None)
        else:
            p = top / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            assert theirs is not None  # the digest of data
            m[rel] = theirs
        pulled.append(rel)
    _save(man, m)
    (p_list, p_all), (c_list, c_all) = listed(pulled), listed(conflicts)
    return {"pulled": p_list, "conflicts": c_list, "complete": p_all and c_all}


def unwritten(work: str, manifest: str, attachment: dict | None) -> bool:
    """The copy holds a change (since the manifest) that the next ``write_back`` would make in the storage. What
    cannot be read now counts as one."""
    try:
        excluded = Excluded(attachment) if attachment else Excluded({"scope": {"prefix": "/"}})
        m, local = _load(Path(manifest)), local_files(Path(work), excluded)
        return set(local) != set(m) or any(digest(p.read_bytes()) != m[rel] for rel, p in local.items())
    except (OSError, ValueError):
        return True


@_guard
def write_back(cfg: dict[str, Any], attachment: dict, work: str, manifest: str, tag: str | None = None) -> dict:
    """Writes the command's changes (since the manifest) to the storage where it is unchanged, or already holds
    exactly the command's content (convergent, attachment.md §6): ``{written, deleted, not_deleted, conflicts,
    complete}``."""
    if attachment["scope"]["mode"] != "rw":
        return {"written": [], "deleted": [], "not_deleted": [], "conflicts": [], "complete": True}
    sc, top, man = scope(cfg, attachment), Path(work), Path(manifest)
    m = _load(man)
    local = local_files(top, sc.excluded)
    written, deleted, conflicts, kept = [], [], [], []
    for rel in sorted(set(local) | set(m)):
        data = local[rel].read_bytes() if rel in local else None
        mine = digest(data) if data is not None else None
        if mine == m.get(rel):
            continue  # the command did not change it
        allowed = {m.get(rel), mine}  # conditional at the backend; never a check, then a separate write
        got = sc.delete_if(rel, allowed, tag) if data is None else sc.put_if(rel, allowed, data, tag)
        if got == "conflict":
            conflicts.append(rel)
        elif got == "unsupported":  # the store cannot delete conditionally: the file is left there
            kept.append(rel)
        elif data is None:
            m.pop(rel, None)
            deleted.append(rel)
        else:
            assert mine is not None  # the digest of data
            m[rel] = mine
            written.append(rel)
    _save(man, m)
    lists = {name: listed(names) for name, names in
             (("written", written), ("deleted", deleted), ("not_deleted", kept), ("conflicts", conflicts))}
    return {**{name: names for name, (names, _) in lists.items()}, "complete": all(whole for _, whole in lists.values())}
