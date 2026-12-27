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

**Writers' lock** (the ``filesystem/v1`` kind, attachment.md §4.3). Every writer of a resource (Workspace Workers,
attachment holders following the kind) changes a file only while it holds an exclusive ``flock`` on the file's
directory, so that a writer that compares a file before replacing it does so atomically against every other such
writer. The lock is advisory: an outside program that writes into the resource's directory, or a command of a
``direct`` attachment, is not covered.

**Declared facts** (workspace.md Part II §6): versions are made of the inode, times and size, each of which can recur
(``versions_return``), so no version is a permanent fence; no deadline; no deduplication by ``call_id``. A
conditional change carries its request's ``call_id`` in the extended attribute ``user.entelia.call`` (``proof``);
on a filesystem without extended attributes no tag is kept, and ``tag_of`` finds none (a call is then never shown to
have happened by its tag).

**Failures:** a resource directory that cannot be opened is ``NotSent`` (nothing reached the storage); a missing file
for a ``move`` is ``Rejected("not_found")``; any other ``OSError`` is left as it is, and counts as ``Unknown``."""

from __future__ import annotations

import builtins
import errno
import fcntl
import os
import posixpath
import stat as st
import time
from typing import Any, Iterator

from .backend import Conflict, Done, Exists, NotSent, OutOfScope, Rejected

TAG = "user.entelia.call"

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

    def open(self, name: str, at: int, create: bool = False) -> int | None:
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


def _version(found: os.stat_result) -> str:
    """A replaced file is another inode; one changed in place has other times."""
    return f"{found.st_ino:x}-{found.st_mtime_ns:x}-{found.st_ctime_ns:x}-{found.st_size:x}"


def _tag(fd: int, tag: str) -> None:
    """The request's proof on an open file, where the filesystem keeps extended attributes; else nothing."""
    try:
        os.setxattr(fd, TAG, tag.encode())
    except OSError as e:
        if e.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM):
            raise


class LocalStorage:
    versions_return = True          # inode, times and size can all recur
    proof = True                    # where the filesystem has extended attributes
    covers = "workspace_and_attachments"
    effect_deadline_ms = None
    deduplicates = False
    conditional_delete = True
    move = "atomic"
    kind = "filesystem/v1"
    connections = ("copy", "direct")
    search = True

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
            raise NotSent(f"storage {resource!r}: {e.strerror}") from None
        w.fds.append(fd)
        return fd

    def _dir(self, w: _Walk, resource: str, comps: list[str], create: bool = False) -> int | None:
        fd = self._root(w, resource)
        for c in comps:
            inner = w.open(c, fd, create)
            if inner is None:
                return None
            fd = inner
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
        found = self.read_version(resource, prefix, path, offset, length)
        return found[0] if found else None

    def read_version(self, resource: str, prefix: str, path: str, offset: int, length: int) -> tuple[bytes, int, str] | None:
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
            found = os.fstat(fd)
            if not st.S_ISREG(found.st_mode):  # a directory opens too
                os.close(fd)
                return None
            with os.fdopen(fd, "rb") as f:
                f.seek(offset)
                data = f.read(length)
                return data, found.st_size, _version(found)

    def _put(self, resource: str, prefix: str, path: str, data: str | bytes, exclusive: bool) -> tuple[bool, str | None]:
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
                version = _version(os.stat(name, dir_fd=d, follow_symlinks=False)) if created else None
            finally:
                try:
                    os.unlink(tmp, dir_fd=d)
                except FileNotFoundError:
                    pass
        if exclusive and not created:
            return self.read_bytes(resource, prefix, path) == data, None
        return created, version

    def write(self, resource: str, prefix: str, path: str, data: str | bytes) -> str | None:
        """The whole file replaced; the version it has then, read under the writers' lock."""
        return self._put(resource, prefix, path, data, exclusive=False)[1]

    def create(self, resource: str, prefix: str, path: str, data: str | bytes) -> bool:
        """Atomic create-if-absent (backend.py): True if created, or if it already holds ``data``."""
        return self._put(resource, prefix, path, data, exclusive=True)[0]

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
                found = os.stat(name, dir_fd=d, follow_symlinks=False)
                return {"kind": "file", "size": found.st_size, "version": _version(found)}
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

    # ---- conditional changes (workspace.md §6.3; the filesystem/v1 method) -------------------------------

    def _current(self, d: int, name: str, path: str) -> str | None:
        """The version of the regular file ``name`` in ``d`` (None: absent); a link or another kind is out of scope."""
        mode = self._kind(d, name)
        if mode is None:
            return None
        if not st.S_ISREG(mode):
            raise OutOfScope(f"a link, or no file: {path!r}")
        return _version(os.stat(name, dir_fd=d, follow_symlinks=False))

    def replace_if(self, resource: str, prefix: str, path: str, expected: str | None, data: bytes, tag: str) -> Done | Conflict:
        """Under the writers' lock: compare, write to a temporary name carrying the tag, ``fsync``, ``rename``, ``fsync``
        the directory."""
        comps, name = self._split(prefix, path)
        if name is None:
            raise OutOfScope(path)
        with _Walk() as w:
            d = self._dir(w, resource, comps, create=expected is None)
            if d is None:                   # the directory is not there: neither is the file expected
                return Conflict(None)
            fcntl.flock(d, fcntl.LOCK_EX)
            now = self._current(d, name, path)
            if now != expected:
                return Conflict(now)
            tmp = f".{name}.{os.getpid()}.{os.urandom(4).hex()}.part"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=d)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    _tag(f.fileno(), tag)
                    os.fsync(f.fileno())
                if expected is None:
                    os.link(tmp, name, src_dir_fd=d, dst_dir_fd=d, follow_symlinks=False)
                else:
                    os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
                os.fsync(d)
            finally:
                try:
                    os.unlink(tmp, dir_fd=d)
                except FileNotFoundError:
                    pass
            return Done(_version(os.stat(name, dir_fd=d, follow_symlinks=False)))

    def delete_if(self, resource: str, prefix: str, path: str, expected: str, tag: str) -> Done | Conflict:
        comps, name = self._split(prefix, path)
        if name is None:
            raise OutOfScope(path)
        with _Walk() as w:
            d = self._dir(w, resource, comps)
            if d is None:
                return Conflict(None)
            fcntl.flock(d, fcntl.LOCK_EX)
            now = self._current(d, name, path)
            if now != expected:
                return Conflict(now)
            os.unlink(name, dir_fd=d)
            os.fsync(d)
            return Done(None)

    def move_if(self, resource: str, prefix: str, src: str, dst: str, expected: str | None, to_version: str | None,
                tag: str) -> Done | Conflict | Exists:
        """One ``rename`` under the writers' lock of both directories (taken in path order, so that two moves never
        wait for each other). ``expected``: the version ``src`` must have (None: any). ``to_version``: the version
        ``dst`` must have; None: ``dst`` must be absent (``Exists`` otherwise). So a move never replaces a file
        silently (workspace.md §4.2 ``move``)."""
        (sc, sn), (dc, dn) = self._split(prefix, src), self._split(prefix, dst)
        if sn is None or dn is None:
            raise OutOfScope(src if sn is None else dst)
        with _Walk() as w:
            sd = self._dir(w, resource, sc)
            if sd is None:
                raise Rejected("not_found")
            dd = sd if dc == sc else self._dir(w, resource, dc, create=True)
            if dd is None:
                raise OutOfScope(f"the scope changed under {dst!r}")
            for fd in [sd] if dd == sd else [fd for _, fd in sorted([(sc, sd), (dc, dd)])]:
                fcntl.flock(fd, fcntl.LOCK_EX)
            now = self._current(sd, sn, src)
            if now is None:
                raise Rejected("not_found")
            if expected is not None and now != expected:
                return Conflict(now)
            there = self._current(dd, dn, dst)        # a link or another kind there: out of scope
            if to_version is None and there is not None:
                return Exists()
            if to_version is not None and there != to_version:
                return Conflict(there)
            fd = os.open(sn, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=sd)
            try:
                _tag(fd, tag)
            finally:
                os.close(fd)
            try:
                os.rename(sn, dn, src_dir_fd=sd, dst_dir_fd=dd)
            except OSError as e:
                if e.errno == errno.EXDEV:
                    raise Rejected("unsupported") from None   # two filesystems: nothing was moved
                raise
            os.fsync(dd)
            if dd != sd:
                os.fsync(sd)
            return Done(_version(os.stat(dn, dir_fd=dd, follow_symlinks=False)))

    def tag_of(self, resource: str, prefix: str, path: str) -> str | None:
        """The ``call_id`` of the conditional change that made the file as it is now; None if none says so."""
        comps, name = self._split(prefix, path)
        if name is None:
            return None
        with _Walk() as w:
            d = self._dir(w, resource, comps)
            if d is None:
                return None
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=d)
            except OSError:
                return None
            try:
                return os.getxattr(fd, TAG).decode()
            except OSError:
                return None
            finally:
                os.close(fd)

    def mkdir(self, resource: str, prefix: str, path: str) -> bool:
        """The directory and those above it; True if the last was made now. A file in the way is
        ``Rejected("not_a_directory")``."""
        comps, name = self._split(prefix, path)
        if name is None:
            return False
        with _Walk() as w:
            try:
                d = self._dir(w, resource, comps, create=True)
            except OutOfScope as e:
                if "not a directory" in str(e):
                    raise Rejected("not_a_directory") from None
                raise
            if d is None:
                raise OutOfScope(f"the scope changed under {path!r}")
            mode = self._kind(d, name)
            if mode is not None:
                if st.S_ISDIR(mode):
                    return False
                if st.S_ISLNK(mode):
                    raise OutOfScope(f"a link: {path!r}")
                raise Rejected("not_a_directory")
            try:
                os.mkdir(name, 0o755, dir_fd=d)
            except FileExistsError:
                return False
            os.fsync(d)
            return True

    # ---- files in parts (parts.py) ---------------------------------------------------------------------

    def place(self, resource: str, prefix: str, path: str, chunks: Iterator[bytes], exclusive: bool, stage: str) -> bool:
        """Written beside the parts, then moved to its path by one rename (or link). The resource is one
        filesystem: where a part of it is another one, this is ``Rejected("unavailable")``."""
        comps, name = self._split(prefix, path)
        if name is None:
            raise OutOfScope(path)
        with _Walk() as w:
            staged = self._dir(w, resource, _parts("/", stage)[1], create=True)
            tmp = f"whole.{os.urandom(8).hex()}"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=staged)
            try:
                with os.fdopen(fd, "wb") as f:
                    for data in chunks:
                        f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                d = self._dir(w, resource, comps, create=True)
                if d is None:
                    raise OutOfScope(f"the scope changed under {path!r}")
                fcntl.flock(d, fcntl.LOCK_EX)  # the writers' lock
                mode = self._kind(d, name)
                if mode is not None and not st.S_ISREG(mode):
                    raise OutOfScope(f"a link, or no file: {path!r}")
                if exclusive:
                    os.link(tmp, name, src_dir_fd=staged, dst_dir_fd=d, follow_symlinks=False)
                else:
                    os.replace(tmp, name, src_dir_fd=staged, dst_dir_fd=d)
                os.fsync(d)
                return True
            except FileExistsError:
                return False
            except OSError as e:
                if e.errno in (errno.EXDEV, errno.ENOSPC, errno.EDQUOT):
                    raise Rejected("unavailable") from None   # refused by the filesystem before anything was placed
                raise
            finally:
                try:
                    os.unlink(tmp, dir_fd=staged)
                except FileNotFoundError:
                    pass

    def tree(self, resource: str, path: str) -> builtins.list[tuple[str, int, float]]:  # ``list`` is the method above
        now, out = time.time(), []
        with _Walk() as w:
            top = self._dir(w, resource, _parts("/", path)[1])
            if top is None:
                return []
            for base, _, names, fd in os.fwalk(".", dir_fd=top, follow_symlinks=False):
                for n in names:
                    try:
                        found = os.stat(n, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:  # removed meanwhile
                        continue
                    out.append((posixpath.normpath(f"{base}/{n}"), found.st_size, now - found.st_mtime))
        return out

    def remove(self, resource: str, path: str) -> None:
        comps = _parts("/", path)[1]
        with _Walk() as w:
            above = self._dir(w, resource, comps[:-1])
            if above is None or self._kind(above, comps[-1]) is None:
                return
            for _, dirs, names, fd in os.fwalk(comps[-1], topdown=False, dir_fd=above, follow_symlinks=False):
                for n, unlink in [*((n, os.unlink) for n in names), *((n, os.rmdir) for n in dirs)]:
                    try:
                        unlink(n, dir_fd=fd)
                    except OSError:  # gone, or something new in it: the next time
                        pass
            try:
                os.rmdir(comps[-1], dir_fd=above)
            except OSError:
                pass
