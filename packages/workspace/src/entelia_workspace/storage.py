"""Local storage (H_W): each resource is a directory named by the Worker's configuration
(``storage: {resource: directory}``). The operator trusts the resource's directory itself (it
may be a link); everything under it is resolved by descriptor.

**Confinement without a race.** A path is never resolved by name and then used. The resource's
directory is opened once, and each component of the scope prefix and the path is opened relative
to the previous one with ``O_NOFOLLOW``. **No link is ever followed**: not out of the scope, and
not inside it either. A link anywhere on the way is refused ``OutOfScope``. Replacing a directory
with a link between a check and a use (TOCTOU) therefore cannot redirect an operation: there is no
separate check.

**Durability.** ``write``, ``create`` and ``delete`` return after the data and the directory entry
are on stable storage (``fsync`` of the file and its directory), on a filesystem that honours
``fsync``. A reader never sees a partial file: text goes to a temporary name and is moved into place
by ``rename`` (``write``: the whole file replaced) or ``link`` (``create``: never replaces,
backend.py).

**Writers' lock.** Every writer of a resource (this storage, a Sandbox's write-back) changes a
file only while it holds an exclusive ``flock`` on the file's directory, so that a writer that
compares a file before replacing it (the Sandbox's conditional write-back) does so atomically
against every other writer. The lock is advisory: anything else that writes into the resource's
directory is outside this contract."""

from __future__ import annotations

import errno
import fcntl
import os
import posixpath
import stat as st
from typing import Any

from .backend import OutOfScope, Unavailable

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _parts(prefix: str, path: str) -> tuple[list[str], list[str]]:
    """The prefix's and the path's components; the path must be within the prefix."""
    for p in (prefix, path):  # an absolute path of text only: no relative path, no NUL
        if not isinstance(p, str) or not p.startswith("/") or "\x00" in p:
            raise OutOfScope(repr(path))
    pre = [c for c in posixpath.normpath(prefix).split("/") if c]
    raw = [c for c in path.split("/") if c and c != "."]
    if ".." in raw or ".." in [c for c in prefix.split("/")]:
        raise OutOfScope(path)
    if raw[:len(pre)] != pre:
        raise OutOfScope(path)
    return pre, raw[len(pre):]


class _Walk:
    """Directory descriptors opened along a path, closed together."""

    def __init__(self) -> None:
        self.fds: list[int] = []

    def __enter__(self) -> _Walk:
        return self

    def __exit__(self, *_: Any) -> None:
        for fd in self.fds:
            os.close(fd)

    def open(self, name: str, at: int | None, create: bool = False) -> int | None:
        """The directory ``name`` under ``at`` (never through a link); None if absent or not a
        directory (a file in the way), unless ``create``."""
        try:
            fd = os.open(name, DIR, dir_fd=at)
        except FileNotFoundError:
            if not create:
                return None
            try:
                os.mkdir(name, 0o755, dir_fd=at)
                os.fsync(at)
            except FileExistsError:
                pass
            return self.open(name, at, create=False)
        except OSError as e:
            if e.errno in (errno.ELOOP, errno.ENOTDIR):
                if st.S_ISLNK(os.stat(name, dir_fd=at, follow_symlinks=False).st_mode):
                    raise OutOfScope(f"a link on the way: {name!r}") from None
                if create:
                    raise OutOfScope(f"not a directory: {name!r}") from None
                return None
            raise
        self.fds.append(fd)
        return fd


class LocalStorage:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.dirs = dict(cfg.get("storage") or {})

    def serves(self, resource: str) -> bool:
        return resource in self.dirs

    def _root(self, w: _Walk, resource: str) -> int:
        if resource not in self.dirs:
            raise OutOfScope(f"no storage for {resource!r}")
        try:
            fd = os.open(self.dirs[resource], os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)  # the operator's
        except OSError as e:
            raise Unavailable(f"storage {resource!r}: {e.strerror}") from None
        w.fds.append(fd)
        return fd

    def _dir(self, w: _Walk, resource: str, comps: list[str], create: bool = False) -> int | None:
        fd: int | None = self._root(w, resource)
        for c in comps:
            fd = w.open(c, fd, create)
            if fd is None:
                return None
        return fd

    def _split(self, prefix: str, path: str) -> tuple[list[str], str | None]:
        """The directory components from the resource's root, and the last name (None: the scope)."""
        pre, rest = _parts(prefix, path)
        if not rest:
            return pre, None
        return pre + rest[:-1], rest[-1]

    def _kind(self, d: int, name: str) -> int | None:
        try:
            return os.stat(name, dir_fd=d, follow_symlinks=False).st_mode
        except FileNotFoundError:
            return None

    def read(self, resource: str, prefix: str, path: str) -> str | None:
        data = self.read_bytes(resource, prefix, path)
        try:
            return data.decode() if data is not None else None
        except UnicodeDecodeError:
            return None

    def read_bytes(self, resource: str, prefix: str, path: str) -> bytes | None:
        return self.read_range(resource, prefix, path, 0, -1)

    def read_range(self, resource: str, prefix: str, path: str, offset: int, length: int) -> bytes | None:
        comps, name = self._split(prefix, path)
        with _Walk() as w:
            d = self._dir(w, resource, comps)
            if d is None or name is None:
                return None
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=d)
            except FileNotFoundError:
                return None
            except OSError as e:
                if e.errno == errno.ELOOP:
                    raise OutOfScope(f"a link: {path!r}") from None
                return None  # a directory, for one
            if not st.S_ISREG(os.fstat(fd).st_mode):  # a directory opens too
                os.close(fd)
                return None
            with os.fdopen(fd, "rb") as f:
                f.seek(offset)
                return f.read(length)

    def _put(self, resource: str, prefix: str, path: str, data: str | bytes, exclusive: bool) -> bool:
        data = data.encode() if isinstance(data, str) else data
        comps, name = self._split(prefix, path)
        if name is None:
            raise OutOfScope(path)  # the scope itself is not a file
        with _Walk() as w:
            d = self._dir(w, resource, comps, create=True)
            if d is None:  # a directory on the way vanished as it was made: someone else's change
                raise OutOfScope(f"the scope changed under {path!r}")
            fcntl.flock(d, fcntl.LOCK_EX)  # the writers' lock, released when the walk closes d
            mode = self._kind(d, name)
            if mode is not None and st.S_ISLNK(mode):
                raise OutOfScope(f"a link: {path!r}")
            tmp = f".{name}.{os.getpid()}.{os.urandom(4).hex()}.part"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=d)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                if exclusive:
                    try:
                        os.link(tmp, name, src_dir_fd=d, dst_dir_fd=d, follow_symlinks=False)
                        created = True
                    except FileExistsError:
                        created = False
                else:
                    os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
                    created = True
                os.fsync(d)
            finally:
                try:
                    os.unlink(tmp, dir_fd=d)
                except FileNotFoundError:
                    pass
        if exclusive and not created:
            return self.read_bytes(resource, prefix, path) == data
        return created

    def write(self, resource: str, prefix: str, path: str, data: str | bytes) -> None:
        self._put(resource, prefix, path, data, exclusive=False)

    def create(self, resource: str, prefix: str, path: str, data: str | bytes) -> bool:
        """Atomic create-if-absent (backend.py): True if created, or if it already holds ``data``."""
        return self._put(resource, prefix, path, data, exclusive=True)

    def list(self, resource: str, prefix: str, path: str) -> list[str]:
        pre, rest = _parts(prefix, path)
        with _Walk() as w:
            d = self._dir(w, resource, pre + rest)
            if d is None:
                return []
            return sorted(n for n in os.listdir(d) if not (n.startswith(".") and n.endswith(".part")))

    def stat(self, resource: str, prefix: str, path: str) -> dict | None:
        comps, name = self._split(prefix, path)
        with _Walk() as w:
            d = self._dir(w, resource, comps)
            if d is None:
                return None
            if name is None:
                return {"kind": "dir"}
            mode = self._kind(d, name)
            if mode is None:
                return None
            if st.S_ISLNK(mode):
                raise OutOfScope(f"a link: {path!r}")
            if st.S_ISDIR(mode):
                return {"kind": "dir"}
            if st.S_ISREG(mode):
                return {"kind": "file", "size": os.stat(name, dir_fd=d, follow_symlinks=False).st_size}
            return None

    def delete(self, resource: str, prefix: str, path: str) -> bool:
        comps, name = self._split(prefix, path)
        if name is None:
            return False
        with _Walk() as w:
            d = self._dir(w, resource, comps)
            if d is None:
                return False
            fcntl.flock(d, fcntl.LOCK_EX)  # the writers' lock
            mode = self._kind(d, name)
            if mode is None or not st.S_ISREG(mode):
                if mode is not None and st.S_ISLNK(mode):
                    raise OutOfScope(f"a link: {path!r}")
                return False
            os.unlink(name, dir_fd=d)
            os.fsync(d)
            return True
