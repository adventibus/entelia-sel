"""A Workspace scope seen by a Sandbox runtime (docs/spec/proposals/sandbox-runtime-lifecycle.md).

The attachment is the Workspace's credential ``{driver, resource, prefix, mode}``. The Sandbox
reaches the storage through its own Worker's bindings (``storage``, ``s3``), the same as the
Workspace's Workers (entelia-workspace ``targets``). The Sandbox does not import the Workspace
package: packages meet only through their protocol and the configuration.

A runtime keeps a copy of the scope in its own directory, plus a manifest: each file's digest as
last agreed with the storage.

- **Before a run** (``refresh``): files the storage changed since the manifest are pulled in, where
  the runtime's copy is unchanged.
- **After a run** (``write_back``, ``rw`` only): files the run changed are written to the storage,
  where the storage is unchanged; files the run deleted are deleted. A file changed on both sides is
  a **conflict**: the storage's version is kept, the runtime's is left in place, and the conflict is
  reported. Nothing is overwritten blindly: each change is **conditional at the backend**, so a
  writer in between makes it a conflict, never a lost update. On a filesystem the writers' lock
  (``flock`` of the file's directory, kept by every writer: entelia-workspace storage). On S3 the
  store's own conditions: ``If-Match`` on the compared ETag, ``If-None-Match`` for a new file.
  Deletion on S3 is made only where the target says the store honours ``If-Match`` on DELETE
  (``conditional_delete: true``; MinIO ignores it). Otherwise it is reported as ``not_deleted``,
  never made unconditionally.

Anything that cannot be attached raises ``NotAttachable`` **before a run**: an unknown driver or
resource, a scope whose directory leaves its resource, a key leaving the scope, a scope over the
size limit, an unreachable service. Nothing runs on an empty copy in its place. Links in a
filesystem scope are copied as links and never followed.

**A user's ``.entelia`` directory is no part of it** (``private``): it holds the transcripts of all
their conversations and their settings, which the system keeps and no command needs. It is neither
copied in nor counted nor listed, and what a command leaves at such a path stays in the runtime: it
is never written back, so a command cannot change a transcript or the settings."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any, Iterator


class NotAttachable(Exception):
    pass


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


MARKER = ".entelia-resource"  # the storage's own identity (entelia-workspace targets), never synchronized
_proven: set[str] = set()


PRIVATE = ".entelia"


def private(rel: str) -> bool:
    """``rel`` is in a user's ``.entelia`` (the scope can hold several users' directories)."""
    return PRIVATE in rel.split("/")


def _rel_ok(rel: str) -> bool:
    parts = rel.split("/")
    return bool(rel) and not rel.startswith("/") and all(p not in ("", ".", "..") for p in parts) and "\x00" not in rel


class FsScope:
    """A scope on a filesystem resource (``storage: {resource: directory}``)."""

    def __init__(self, cfg: dict[str, Any], attached: dict) -> None:
        self.dir = filesystem_source(cfg, attached)
        self.root = os.path.realpath((cfg.get("storage") or {})[attached["resource"]]) == str(self.dir)

    def files(self) -> Iterator[tuple[str, int]]:
        if not self.dir.is_dir():
            return
        for root, dirs, names in os.walk(self.dir):
            dirs[:] = [d for d in dirs if d != PRIVATE]
            for n in names:
                p = Path(root) / n
                if p.is_symlink() or not p.is_file():
                    continue  # only regular files are synchronized; links stay where they are
                rel = str(p.relative_to(self.dir))
                if not (self.root and rel == MARKER) and not private(rel):
                    yield rel, p.lstat().st_size

    def _path(self, rel: str) -> Path:
        if not _rel_ok(rel) or (self.root and rel.split("/")[0] == MARKER):
            raise NotAttachable(f"a name leaves the scope: {rel!r}")
        p = self.dir / rel
        real = os.path.realpath(p.parent)
        if real != str(self.dir) and not real.startswith(str(self.dir) + "/"):
            raise NotAttachable(f"a name leaves the scope: {rel!r}")
        return p

    def read(self, rel: str) -> bytes | None:
        p = self._path(rel)
        return p.read_bytes() if p.is_file() and not p.is_symlink() else None

    def marker(self) -> bytes | None:
        """The identity entry at the resource's root (this scope made with prefix "/")."""
        p = self.dir / MARKER
        return p.read_bytes() if p.is_file() and not p.is_symlink() else None

    def write(self, rel: str, data: bytes) -> None:
        p = self._path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        self._path(rel)  # again, now that the parents exist
        tmp = p.with_name(f".{p.name}.{os.getpid()}.part")
        tmp.write_bytes(data)
        os.replace(tmp, p)

    def delete(self, rel: str) -> None:
        p = self._path(rel)
        if p.is_file() and not p.is_symlink():
            p.unlink()

    def _locked_dir(self, rel: str, create: bool) -> int | None:
        """The file's directory, opened without following a link and locked with the writers'
        lock (entelia-workspace storage): None if it is absent and not ``create``."""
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

    def put_if(self, rel: str, allowed: set, data: bytes) -> str:
        """``data`` written only if the stored file's digest (None: absent) is in ``allowed``,
        compared and replaced under the writers' lock: "done" or "conflict"."""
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
                os.fsync(f.fileno())
            os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
            os.fsync(d)
            return "done"
        finally:
            os.close(d)

    def delete_if(self, rel: str, allowed: set) -> str:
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
    """A scope on an S3-compatible resource (``s3: {resource: {endpoint, bucket, root?, …}}``)."""

    def __init__(self, cfg: dict[str, Any], attached: dict) -> None:
        t = (cfg.get("s3") or {}).get(attached.get("resource"))
        if t is None:
            raise NotAttachable(f"no s3 storage {attached.get('resource')!r} here")
        try:
            import boto3
            from botocore.config import Config
        except ImportError as e:
            raise NotAttachable("the s3 driver needs entelia-sandbox[s3]") from e
        prefix = os.path.normpath("/" + str(attached.get("prefix", "/"))).lstrip("/")
        self.root = prefix == ""
        key = "/".join(p for p in (str(t.get("root", "")).strip("/"), prefix) if p)
        self.base = f"{key}/" if key else ""
        self.bucket = t["bucket"]
        # a store that honours If-Match on DELETE (AWS S3 does; MinIO ignores it): only then is a
        # deletion written back; otherwise it is reported, never made unconditionally
        self.conditional_delete = t.get("conditional_delete") is True
        self.client = boto3.client("s3", endpoint_url=t["endpoint"], region_name=t.get("region", "us-east-1"),
                                   aws_access_key_id=os.environ.get(t["access_key_env"]),
                                   aws_secret_access_key=os.environ.get(t["secret_key_env"]),
                                   config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 2},
                                                 connect_timeout=5, read_timeout=30))

    def files(self) -> Iterator[tuple[str, int]]:
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=self.base):
            for o in page.get("Contents", []):
                rel = o["Key"][len(self.base):]
                if not _rel_ok(rel):
                    raise NotAttachable(f"a key leaves the scope: {o['Key']!r}")
                if not (self.root and rel == MARKER) and not private(rel):
                    yield rel, o["Size"]

    def read(self, rel: str) -> bytes | None:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self.base + rel)["Body"].read()
        except self.client.exceptions.NoSuchKey:
            return None

    def marker(self) -> bytes | None:
        return self.read(MARKER)  # with prefix "/": the resource's root

    def write(self, rel: str, data: bytes) -> None:
        if not _rel_ok(rel) or (self.root and rel.split("/")[0] == MARKER):
            raise NotAttachable(f"a name leaves the scope: {rel!r}")
        self.client.put_object(Bucket=self.bucket, Key=self.base + rel, Body=data)

    def delete(self, rel: str) -> None:
        if _rel_ok(rel) and not (self.root and rel.split("/")[0] == MARKER):
            self.client.delete_object(Bucket=self.bucket, Key=self.base + rel)

    def _current(self, rel: str) -> tuple[str | None, str | None]:
        """The stored object's digest and ETag, or (None, None) if absent."""
        try:
            got = self.client.get_object(Bucket=self.bucket, Key=self.base + rel)
        except self.client.exceptions.NoSuchKey:
            return None, None
        return digest(got["Body"].read()), got["ETag"]

    def _precondition(self, e: Exception) -> bool:
        return getattr(e, "response", {}).get("Error", {}).get("Code") in ("PreconditionFailed", "412")

    def put_if(self, rel: str, allowed: set, data: bytes) -> str:
        """Written only over the version compared, by the store's own condition (If-Match on its
        ETag, If-None-Match when absent): "done" or "conflict"."""
        if not _rel_ok(rel) or (self.root and rel.split("/")[0] == MARKER):
            raise NotAttachable(f"a name leaves the scope: {rel!r}")
        now, etag = self._current(rel)
        if now not in allowed:
            return "conflict"
        cond = {"IfMatch": etag} if etag is not None else {"IfNoneMatch": "*"}
        try:
            self.client.put_object(Bucket=self.bucket, Key=self.base + rel, Body=data, **cond)
        except self.client.exceptions.ClientError as e:
            if self._precondition(e):
                return "conflict"
            raise
        return "done"

    def delete_if(self, rel: str, allowed: set) -> str:
        if not _rel_ok(rel) or (self.root and rel.split("/")[0] == MARKER):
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


def filesystem_source(cfg: dict[str, Any], attached: dict) -> Path:
    """The filesystem scope's physical directory, if it is inside its resource."""
    dirs = cfg.get("storage") or {}
    if attached.get("resource") not in dirs:
        raise NotAttachable(f"no filesystem storage {attached.get('resource')!r} here")
    base = os.path.realpath(dirs[attached["resource"]])
    src = os.path.realpath(Path(base) / str(attached.get("prefix", "/")).lstrip("/"))
    if src != base and not src.startswith(base.rstrip("/") + "/"):
        raise NotAttachable("the scope's directory is outside its resource")
    return Path(src)


SCOPES: dict[str, type[FsScope] | type[S3Scope]] = {"filesystem": FsScope, "s3": S3Scope}


def scope(cfg: dict[str, Any], attached: dict) -> Any:
    if private(str(attached.get("prefix", "/"))):
        raise NotAttachable(f"a user's {PRIVATE} directory is not given to a command")
    kind = SCOPES.get(attached.get("driver", "filesystem"))
    if kind is None:
        raise NotAttachable(f"no storage driver {attached.get('driver')!r} here")
    proof = json.dumps([attached.get("driver", "filesystem"), attached.get("resource"),
                        (cfg.get("storage") or {}).get(attached.get("resource")),
                        (cfg.get("s3") or {}).get(attached.get("resource"))], sort_keys=True, default=str)
    if proof not in _proven:  # the storage this Worker reaches says it is the attached resource
        whole = kind(cfg, {**attached, "prefix": "/"})
        try:
            found = json.loads(whole.marker() or b"null")
        except ValueError:
            found = None
        name = found.get("resource") if isinstance(found, dict) else None
        if name != attached.get("resource"):
            raise NotAttachable(f"the storage bound here as {attached.get('resource')!r} is "
                                f"{'unstamped' if name is None else repr(name)}")
        _proven.add(proof)
    return kind(cfg, attached)


def _guard(f: Any) -> Any:
    def call(*a: Any, **k: Any) -> Any:
        try:
            return f(*a, **k)
        except NotAttachable:
            raise
        except Exception as e:  # noqa: BLE001 — the storage failed: not attached, nothing runs
            raise NotAttachable(f"storage: {type(e).__name__}: {e}") from None
    return call


def _local_files(work: Path) -> dict[str, Path]:
    out = {}
    for root, dirs, names in os.walk(work):
        dirs[:] = [d for d in dirs if d != PRIVATE]
        for n in names:
            p = Path(root) / n
            if p.is_file() and not p.is_symlink() and n != PRIVATE:
                out[str(p.relative_to(work))] = p
    return out


LISTED = 200  # the names one list of an answer gives, and its bytes: an answer is committed several times
LISTED_BYTES = 16 << 10


def listed(names: list[str]) -> list[str]:
    """``names`` as an answer tells them: the first ones, then how many more there are. A name that is
    not Unicode is told with its bytes replaced (the answer could not be committed otherwise)."""
    out, size = [], 0
    for n in names[:LISTED]:
        n = n.encode(errors="replace").decode()
        size += len(n.encode())
        if size > LISTED_BYTES:
            break
        out.append(n)
    return out if len(out) == len(names) else [*out, f"({len(names) - len(out)} more)"]


def _load(manifest: Path) -> dict[str, str]:
    return json.loads(manifest.read_text()) if manifest.exists() else {}


def _save(manifest: Path, m: dict[str, str]) -> None:
    tmp = manifest.with_suffix(".part")
    tmp.write_text(json.dumps(m, sort_keys=True))
    os.replace(tmp, manifest)


@_guard
def materialize(cfg: dict[str, Any], attached: dict, work: str, max_bytes: int, manifest: str | None = None) -> None:
    """Copies the scope into ``work`` (a new runtime); records the manifest if one is given."""
    sc = scope(cfg, attached)
    if isinstance(sc, FsScope) and manifest is None:  # a per-run copy: links kept as links
        total = sum(size for _, size in sc.files())
        if total > max_bytes:
            raise NotAttachable(f"the scope is over {max_bytes} bytes")
        if sc.dir.is_dir():
            shutil.copytree(sc.dir, work, symlinks=True, dirs_exist_ok=True,
                            ignore=(lambda d, names: [PRIVATE, *([MARKER] if sc.root and d == str(sc.dir) else [])]))
        return
    m: dict[str, str] = {}
    total = 0
    top = Path(work)
    for rel, size in list(sc.files()):
        total += size
        if total > max_bytes:
            raise NotAttachable(f"the scope is over {max_bytes} bytes")
        data = sc.read(rel)
        if data is None:
            continue
        p = top / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        m[rel] = digest(data)
    if manifest is not None:
        _save(Path(manifest), m)


@_guard
def refresh(cfg: dict[str, Any], attached: dict, work: str, manifest: str, max_bytes: int) -> dict:
    """Pulls the storage's changes since the manifest into ``work`` where the runtime's copy is
    unchanged; reports the files changed on both sides as conflicts."""
    sc, top, man = scope(cfg, attached), Path(work), Path(manifest)
    m = _load(man)
    local = _local_files(top)
    remote = dict(sc.files())
    if sum(remote.values()) > max_bytes:
        raise NotAttachable(f"the scope is over {max_bytes} bytes")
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
    return {"pulled": listed(pulled), "conflicts": listed(conflicts)}


def unwritten(work: str, manifest: str) -> bool:
    """The runtime's copy holds a change (since the manifest) that the next ``write_back`` would make in
    the storage. What cannot be read now counts as one."""
    try:
        m, local = _load(Path(manifest)), _local_files(Path(work))
        return set(local) != set(m) or any(digest(p.read_bytes()) != m[rel] for rel, p in local.items())
    except (OSError, ValueError):
        return True


@_guard
def write_back(cfg: dict[str, Any], attached: dict, work: str, manifest: str) -> dict:
    """Writes the run's changes (since the manifest) to the storage where it is unchanged."""
    if attached.get("mode") != "rw":
        return {"written": [], "deleted": [], "conflicts": []}
    sc, top, man = scope(cfg, attached), Path(work), Path(manifest)
    m = _load(man)
    local = _local_files(top)
    written, deleted, conflicts, kept = [], [], [], []
    for rel in sorted(set(local) | set(m)):
        data = local[rel].read_bytes() if rel in local else None
        mine = digest(data) if data is not None else None
        if mine == m.get(rel):
            continue  # the run did not change it
        # conditional, by the backend: changed only if the storage still holds what the run
        # started from (or already what the run made); never a check, then a separate write
        allowed = {m.get(rel), mine}
        got = sc.delete_if(rel, allowed) if data is None else sc.put_if(rel, allowed, data)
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
    return {"written": listed(written), "deleted": listed(deleted), "conflicts": listed(conflicts),
            **({"not_deleted": listed(kept)} if kept else {})}
