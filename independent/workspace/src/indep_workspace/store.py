"""The storage: one resource as a directory on a filesystem. Every path here is a contract `Path` (absolute,
normalized, already checked against the caller's scope); this module only touches files.

- Versions are `inode.mtime_ns.size` of the file, read from the same open file as its bytes (they can recur).
- Every change is published by writing a temporary file under `/.entelia/tmp`, then one `rename`; a conditional
  change compares the version under an exclusive `flock` of the file's directory, held until the rename.
- Links are never followed: a link on the way is `out_of_scope`.
- A failure before the rename is `Refused("unavailable")` (nothing changed); after it, `Lost` (it may have landed).
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat as st
from typing import Any, Iterator

PRIVATE = ".entelia"                 # the staging place: no caller's path
STAMP = ".entelia-resource"          # the resource's identity
HIDDEN_AT_ROOT = {PRIVATE, STAMP}
ABSENT = object()                    # "no expected_version given"


class Refused(Exception):
    def __init__(self, why: str, **detail: Any) -> None:
        super().__init__(why)
        self.why, self.detail = why, detail


class Lost(Exception):
    """A change may have landed, and no usable answer says whether."""


def version_of(s: os.stat_result) -> str:
    return f"{s.st_ino:x}.{s.st_mtime_ns:x}.{s.st_size:x}"


def cursor(after: Any, request: dict) -> str:
    """An opaque cursor, valid only with the same request fields (README §7)."""
    q = {k: v for k, v in request.items() if k not in ("cursor", "limit")}
    digest = hashlib.sha256(json.dumps(q, sort_keys=True).encode()).hexdigest()[:16]
    return base64.urlsafe_b64encode(json.dumps({"a": after, "q": digest}).encode()).decode()


def after_of(c: str | None, request: dict) -> Any:
    if c is None:
        return None
    try:
        v = json.loads(base64.urlsafe_b64decode(c.encode()))
        if v["q"] == json.loads(base64.urlsafe_b64decode(cursor(None, request).encode()))["q"]:
            return v["a"]
    except Exception:  # noqa: BLE001 - any other text is no cursor of this request
        pass
    raise Refused("bad_request", field="cursor")


def glob_regex(pattern: str) -> re.Pattern:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:[^/]+/)*", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        elif pattern[i] == "[":
            j = pattern.find("]", i + 2)
            if j < 0:
                raise Refused("bad_request", field="pattern")
            body = pattern[i + 1:j].replace("\\", "\\\\")
            out, i = out + "[" + ("^" + body[1:] if body.startswith("!") else body) + "]", j + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


class Store:
    def __init__(self, root: str, resource: str) -> None:
        self.root, self.resource = root, resource
        self.landing = False    # past the point after which a failure may have changed the file

    # ---- identity, paths -----------------------------------------------------------------------------------

    def open(self) -> None:
        """The root exists and is this resource (`.entelia-resource`, `{"resource": name}`); a new root is stamped."""
        os.makedirs(os.path.join(self.root, PRIVATE, "tmp"), exist_ok=True)
        stamp = os.path.join(self.root, STAMP)
        try:
            with open(stamp) as f:
                name = json.load(f).get("resource")
        except FileNotFoundError:
            with open(stamp, "x") as f:
                json.dump({"resource": self.resource}, f)
            return
        if name != self.resource:
            raise Refused("unavailable", cause="another resource")

    def _parts(self, path: str) -> list[str]:
        return [p for p in path.split("/") if p]

    def resolve(self, path: str, make_parents: bool = False) -> tuple[str, os.stat_result | None]:
        """The OS path and its `lstat` (None: absent). A link on the way is `out_of_scope`; a file on the way is
        `not_a_directory` when parents are to be made, else the path is absent."""
        cur = self.root
        parts = self._parts(path)
        if not parts:
            return cur, os.lstat(cur)
        for i, name in enumerate(parts):
            nxt, last = os.path.join(cur, name), i == len(parts) - 1
            try:
                s = os.lstat(nxt)
            except FileNotFoundError:
                if last:
                    return nxt, None
                if not make_parents:
                    return os.path.join(self.root, *parts), None
                os.mkdir(nxt)
                s = os.lstat(nxt)
            if st.S_ISLNK(s.st_mode):
                raise Refused("out_of_scope")
            if last:
                return nxt, s
            if not st.S_ISDIR(s.st_mode):
                if make_parents:
                    raise Refused("not_a_directory")
                return os.path.join(self.root, *parts), None
            cur = nxt
        raise AssertionError("unreachable")

    @contextlib.contextmanager
    def locked(self, *dirs: str) -> Iterator[None]:
        fds = []
        try:
            for d in sorted(set(dirs)):
                fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                fds.append(fd)
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            for fd in fds:
                os.close(fd)

    def _sync_dir(self, d: str) -> None:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _publish(self, osp: str, content: bytes, exclusive: bool) -> str:
        """`content` at `osp` in one step (a rename; a link when it must not replace); its version."""
        tmp = os.path.join(self.root, PRIVATE, "tmp", secrets.token_hex(8) + ".part")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            os.write(fd, content) if content else None
            os.fsync(fd)
            version = version_of(os.fstat(fd))
        finally:
            os.close(fd)
        try:
            if exclusive:
                os.link(tmp, osp)          # never replaces: FileExistsError if something is there
                self.landing = True
            else:
                self.landing = True
                os.replace(tmp, osp)
            self._sync_dir(os.path.dirname(osp))
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
        return version

    # ---- reads ---------------------------------------------------------------------------------------------

    def stat(self, path: str) -> dict:
        _, s = self.resolve(path)
        if s is None:
            raise Refused("not_found")
        if st.S_ISDIR(s.st_mode):
            return {"kind": "dir"}
        return {"kind": "file", "size": s.st_size, "version": version_of(s)}

    def _open_file(self, path: str) -> int:
        osp, s = self.resolve(path)
        if s is None:
            raise Refused("not_found")
        if not st.S_ISREG(s.st_mode):
            raise Refused("not_a_file")
        return os.open(osp, os.O_RDONLY | os.O_NOFOLLOW)

    def read(self, req: dict, most: int) -> dict:
        fd = self._open_file(req["path"])
        try:
            s = os.fstat(fd)
            size, version = s.st_size, version_of(s)
            with os.fdopen(os.dup(fd), "rb") as f:
                if "line" in req:
                    return self._lines(f, req["line"], req["lines"], version, most)
                offset = req.get("offset", 0)
                if "offset" not in req and "length" not in req:
                    if size > most:
                        raise Refused("too_large", size=size, most=most)
                    data = f.read(size)
                else:
                    f.seek(offset)
                    data = f.read(min(req.get("length", most), most))
        finally:
            os.close(fd)
        out: dict = {"version": version, "size": size}
        used = len(data)
        if req.get("encoding") == "base64":
            out["data"] = base64.b64encode(data).decode()
        else:
            try:
                out["text"] = data.decode()
            except UnicodeDecodeError as e:
                if "offset" in req or "length" in req:
                    if e.reason != "unexpected end of data":
                        raise Refused("not_text") from None
                    used = e.start                       # cut inside a character: the next part starts at it
                    out["text"] = data[:used].decode()
                else:
                    raise Refused("not_text") from None
        if ("offset" in req or "length" in req) and offset + used < size:
            out["next"] = offset + used
        return out

    def _lines(self, f: Any, line: int, lines: int, version: str, most: int) -> dict:
        got, n, more = [], 0, False
        for n, raw in enumerate(f, 1):
            if n >= line + lines:
                more = True
                break
            if n >= line:
                got.append(raw)
                if sum(map(len, got)) > most:
                    raise Refused("too_large", size=sum(map(len, got)), most=most)
        try:
            text = b"".join(got).decode()
        except UnicodeDecodeError:
            raise Refused("not_text") from None
        return {"text": text, "version": version, "next_line": line + lines if more else None}

    def list(self, req: dict, page: int) -> dict:
        osp, s = self.resolve(req["path"])
        if s is None:
            raise Refused("not_found")
        if not st.S_ISDIR(s.st_mode):
            raise Refused("not_a_directory")
        names = sorted(n for n in os.listdir(osp) if not (req["path"] == "/" and n in HIDDEN_AT_ROOT))
        after = after_of(req.get("cursor"), req)
        if after is not None:
            names = [n for n in names if n > after]
        limit = min(req.get("limit", page), page)
        out: dict = {"names": names[:limit]}
        if len(names) > limit:
            out["next"] = cursor(names[limit - 1], req)
        return out

    def files(self, base: str) -> Iterator[tuple[str, str]]:
        """(contract path, OS path) of every regular file below `base`, in path order, links not followed."""
        osp, s = self.resolve(base)
        if s is None or not st.S_ISDIR(s.st_mode):
            return

        def walk(d: str, path: str) -> Iterator[tuple[str, str]]:
            for name in sorted(os.listdir(d)):
                if path == "" and name in HIDDEN_AT_ROOT:
                    continue
                full, p = os.path.join(d, name), f"{path}/{name}"
                m = os.lstat(full).st_mode
                if st.S_ISDIR(m):
                    yield from walk(full, p)
                elif st.S_ISREG(m):
                    yield p, full
        yield from walk(osp, "" if base == "/" else base)

    def glob(self, req: dict, base: str, page: int) -> dict:
        rx = glob_regex(req["pattern"])
        after = after_of(req.get("cursor"), req)
        limit = min(req.get("limit", page), page)
        found: list[str] = []
        prefix = "" if base == "/" else base
        for p, _ in self.files(base):
            if after is not None and p.split("/") <= after.split("/"):
                continue
            if rx.match(p[len(prefix) + 1:]):
                if len(found) == limit:
                    return {"paths": found, "next": cursor(found[-1], req)}
                found.append(p)
        return {"paths": found}

    def search(self, req: dict, base: str, page: int, budget: int, file_most: int) -> dict:
        flags = 0 if req.get("case", True) else re.IGNORECASE
        try:
            rx = re.compile(req["query"] if req.get("regex") else re.escape(req["query"]), flags)
        except re.error:
            raise Refused("bad_request", field="query") from None
        only = glob_regex(req["glob"]) if "glob" in req else None
        after = after_of(req.get("cursor"), req)          # [path, line]
        limit = min(req.get("limit", page), page)
        matches, skipped, read = [], [], 0
        prefix = "" if base == "/" else base
        for p, full in self.files(base):
            if after is not None and p.split("/") < after[0].split("/"):
                continue
            if only is not None and not only.match(p[len(prefix) + 1:]):
                continue
            if read >= budget:
                return {"matches": matches, "skipped": skipped, "next": cursor([p, 0], req)}
            if os.lstat(full).st_size > file_most:
                skipped.append({"path": p, "why": "too_large"})
                continue
            with open(full, "rb") as f:
                data = f.read()
            read += len(data)
            try:
                text = data.decode()
            except UnicodeDecodeError:
                text = None
            if text is None or "\0" in text:
                skipped.append({"path": p, "why": "not_text"})
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if after is not None and p == after[0] and n <= after[1]:
                    continue
                if rx.search(line):
                    if len(matches) == limit:
                        last = matches[-1]
                        return {"matches": matches, "skipped": skipped,
                                "next": cursor([last["path"], last["line"]], req)}
                    matches.append({"path": p, "line": n, "text": line[:512]})
        return {"matches": matches, "skipped": skipped}

    # ---- changes -------------------------------------------------------------------------------------------

    def _expect(self, expected: Any, s: os.stat_result | None) -> None:
        current = version_of(s) if s is not None else None
        if expected is not ABSENT and expected != current:
            raise Refused("version_conflict", version=current)

    def write(self, path: str, content: bytes, exclusive: bool, expected: Any) -> dict:
        osp, _ = self.resolve(path, make_parents=True)
        with self.locked(os.path.dirname(osp)):
            _, s = self.resolve(path)
            if s is not None and not st.S_ISREG(s.st_mode):
                raise Refused("not_a_file")
            self._expect(expected, s)
            if exclusive and s is not None:
                with open(osp, "rb") as f:
                    if f.read(len(content) + 1) == content:
                        return {"version": version_of(s)}
                raise Refused("exists")
            try:
                return {"version": self._publish(osp, content, exclusive)}
            except FileExistsError:
                raise Refused("exists") from None

    def delete(self, path: str, expected: Any) -> dict:
        osp, s = self.resolve(path)
        if s is None:
            self._expect(expected if expected is not None else ABSENT, None)
            return {"deleted": False}
        with self.locked(os.path.dirname(osp)):
            _, s = self.resolve(path)
            if s is None:
                self._expect(expected if expected is not None else ABSENT, None)
                return {"deleted": False}
            if not st.S_ISREG(s.st_mode):
                raise Refused("not_a_file")
            self._expect(expected, s)
            self.landing = True
            os.unlink(osp)
            self._sync_dir(os.path.dirname(osp))
            return {"deleted": True}

    def mkdir(self, path: str) -> dict:
        _, s = self.resolve(path)
        if s is not None:
            if st.S_ISDIR(s.st_mode):
                return {"created": False}
            raise Refused("not_a_directory")
        osp, _ = self.resolve(os.path.dirname(path.rstrip("/")) or "/", make_parents=True)
        self.landing = True
        try:
            os.mkdir(os.path.join(osp, os.path.basename(path)))
        except FileExistsError:
            return {"created": False}
        return {"created": True}

    def move(self, src: str, dst: str, expected: Any, to_version: Any) -> dict:
        sp, s = self.resolve(src)
        if s is None:
            raise Refused("not_found")
        dp, _ = self.resolve(dst, make_parents=True)
        with self.locked(os.path.dirname(sp), os.path.dirname(dp)):
            _, s = self.resolve(src)
            if s is None:
                raise Refused("not_found")
            if not st.S_ISREG(s.st_mode):
                raise Refused("not_a_file")
            self._expect(expected, s)
            _, d = self.resolve(dst)
            if to_version is ABSENT:
                if d is not None:
                    raise Refused("exists")
            elif d is None or version_of(d) != to_version:
                raise Refused("version_conflict", version=version_of(d) if d is not None else None)
            self.landing = True
            os.rename(sp, dp)
            self._sync_dir(os.path.dirname(dp))
            return {"version": version_of(os.lstat(dp))}

    def edit(self, path: str, expected: str, edits: list[dict], most: int) -> dict:
        osp, s = self.resolve(path)
        if s is None:
            raise Refused("not_found")
        with self.locked(os.path.dirname(osp)):
            fd = self._open_file(path)
            try:
                fs = os.fstat(fd)
                self._expect(expected, fs)
                if fs.st_size > most:
                    raise Refused("too_large", size=fs.st_size, most=most)
                with os.fdopen(os.dup(fd), "rb") as f:
                    raw = f.read()
            finally:
                os.close(fd)
            try:
                text = raw.decode()
            except UnicodeDecodeError:
                raise Refused("not_text") from None
            spans = []
            for i, e in enumerate(edits):
                at = [k for k in range(len(text)) if text.startswith(e["old"], k)]
                if not at:
                    raise Refused("no_match", index=i)
                if len(at) > 1:
                    raise Refused("ambiguous", index=i, count=len(at))
                spans.append((at[0], at[0] + len(e["old"]), i))
            spans.sort()
            for (_, end_a, a), (start_b, _, b) in zip(spans, spans[1:]):
                if start_b < end_a:
                    raise Refused("overlap", a=min(a, b), b=max(a, b))
            out, pos = [], 0
            for start, end, i in spans:
                out += [text[pos:start], edits[i]["new"]]
                pos = end
            out.append(text[pos:])
            return {"version": self._publish(osp, "".join(out).encode(), exclusive=False)}
