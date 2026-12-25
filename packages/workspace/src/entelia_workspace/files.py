"""The Workspace's reads (workspace.md Part I §4.2): ``read`` by bytes or by lines, ``list`` in pages, ``glob`` and
``search`` by a bounded walk of the storage. Each is one view at the moment it ran, never a snapshot; a cut list says
so with ``next``, and the next page starts after the last name shown (README §7). Every function takes a path already
checked against the scope, and the committed ``limits``, so that every Worker answers one request alike (F1)."""

from __future__ import annotations

import base64
import binascii
import fnmatch
import json
import re
from typing import Any, Iterator

from entelia_std import bounds
from entelia_std import protocol as P

from . import targets
from .requests import refuse

VISITS = 4096           # entries one glob or search looks at; past it the page is cut (``next``)
LINE = 500              # characters of a matching line shown


def comps(path: str) -> list[str]:
    return [c for c in path.split("/") if c]


def cursor(*value: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode()


def uncursor(text: str | None) -> Any:
    """The value a cursor carries; ``None`` when there is none; ``ValueError`` when it is none of ours."""
    if text is None:
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(text.encode()))
    except (ValueError, binascii.Error) as e:
        raise ValueError("cursor") from e


# ---- read -----------------------------------------------------------------------------------------------------


def read(store: Any, resource: str, prefix: str, path: str, req: dict, limits: Any) -> dict:
    """A file's text, or its bytes (``encoding: base64``): whole, or the part ``offset``, ``length`` names, with the
    file's ``size`` and where the ``next`` part starts (text is cut between characters); with the file's ``version``.
    More than ``read_bytes`` is refused, with the size, before anything is read. Bytes, size and version come from one
    open file or one storage answer, where the backend has ``read_version``."""
    if "line" in req:
        return lines(store, resource, prefix, path, req, limits)
    binary, part = req.get("encoding") == "base64", "offset" in req or "length" in req
    most = limits.read_bytes // 4 * 3 if binary else limits.read_bytes
    offset, length = req.get("offset", 0), req.get("length", most)
    st = store.stat(resource, prefix, path)
    if st is None or st.get("kind") != "file":
        return P.refused("not_found")
    size, version = st["size"], st.get("version")
    if min(length, size) > most or not part and size > most:
        return refuse("too_large", size=size, most=most)
    if hasattr(store, "read_version"):
        found = store.read_version(resource, prefix, path, offset, length if part else most + 1)
        data, size, version = found or (None, size, version)
    elif not part:
        data = store.read_bytes(resource, prefix, path)
    elif offset >= size or not length:
        data = b""
    elif hasattr(store, "read_range"):
        data = store.read_range(resource, prefix, path, offset, length)
    else:
        data = (store.read_bytes(resource, prefix, path) or b"")[offset:offset + length]
    if data is None:
        return P.refused("not_found")
    if len(data) > most:  # it grew since
        return refuse("too_large", size=len(data), most=most)
    said = {"version": version} if version else {}
    if binary:
        return P.ok({"data": base64.b64encode(data).decode(), **({"size": size, "next": offset + len(data)} if part else {}), **said})
    try:
        text = data.decode()
    except UnicodeDecodeError as e:
        if not part or offset + len(data) >= size or e.start < len(data) - 3:
            return P.refused("not_text")
        data = data[:e.start]  # the part ends inside a character: the next one starts with it
        text = data.decode()
    return P.ok({"text": text, **({"size": size, "next": offset + len(data)} if part else {}), **said})


def whole(store: Any, resource: str, prefix: str, path: str, most: int) -> tuple[bytes, str | None] | None:
    """A file's bytes and version from one observation, if it has at most ``most`` bytes; ``None`` if absent;
    ``ValueError`` if larger."""
    if hasattr(store, "read_version"):
        found = store.read_version(resource, prefix, path, 0, most + 1)
        if found is None:
            return None
        data, _, version = found
    else:
        st = store.stat(resource, prefix, path)
        if st is None or st.get("kind") != "file":
            return None
        data, version = store.read_bytes(resource, prefix, path), st.get("version")
        if data is None:
            return None
    if len(data) > most:
        raise ValueError(len(data))
    return data, version


def lines(store: Any, resource: str, prefix: str, path: str, req: dict, limits: Any) -> dict:
    """Lines ``line`` .. ``line + lines - 1`` (from 1) of a text file of at most ``read_bytes``, with its version, and
    ``next_line`` (null at the end of the file)."""
    try:
        found = whole(store, resource, prefix, path, limits.read_bytes)
    except ValueError as e:
        return refuse("too_large", size=e.args[0], most=limits.read_bytes)
    if found is None:
        return P.refused("not_found")
    data, version = found
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return P.refused("not_text")
    every = text.splitlines(keepends=True)
    first = req["line"] - 1
    shown = every[first:first + req["lines"]]
    after = first + len(shown)
    return P.ok({"text": "".join(shown), "version": version, "next_line": after + 1 if after < len(every) else None})


# ---- list, glob, search ------------------------------------------------------------------------------------------


def visible(store: Any, resource: str, prefix: str, path: str) -> list[str]:
    """The names in a directory a caller may see, in name order."""
    return [n for n in store.list(resource, prefix, path) if not targets.hidden(f"{path.rstrip('/')}/{n}")]


def list_page(store: Any, resource: str, prefix: str, path: str, req: dict, limits: Any) -> dict:
    """At most ``limit`` names after ``cursor``, in name order, within the answer's room; ``next`` iff more follow."""
    try:
        after = uncursor(req.get("cursor"))
    except ValueError:
        return refuse("bad_request", field="cursor")
    if after is not None and not (isinstance(after, list) and len(after) == 1 and isinstance(after[0], str)):
        return refuse("bad_request", field="cursor")
    names = [n for n in visible(store, resource, prefix, path) if after is None or n > after[0]]
    limit, room, shown = req.get("limit", limits.list_page), bounds.content() - bounds.SMALL, []
    for n in names[:limit]:
        room -= len(json.dumps(n)) + 1
        if room < 0:
            break
        shown.append(n)
    out: dict = {"names": shown}
    if len(shown) < len(names):
        out["next"] = cursor(shown[-1] if shown else (after or [""])[0])
    return P.ok(out)


def matches(pattern: list[str], rel: list[str]) -> bool:
    """``rel`` matches the pattern's segments: ``**`` any number of segments, else ``*``, ``?``, ``[...]`` within one."""
    if not pattern:
        return not rel
    if pattern[0] == "**":
        return any(matches(pattern[1:], rel[i:]) for i in range(len(rel) + 1))
    return bool(rel) and fnmatch.fnmatchcase(rel[0], pattern[0]) and matches(pattern[1:], rel[1:])


def walk(store: Any, resource: str, prefix: str, base: str, after: list[str] | None, depth: int | None,
         also: bool = False) -> Iterator[tuple[list[str], str]]:
    """Every entry below ``base`` (relative segments, ``"file"`` or ``"dir"``) in path order (by segments, each level
    in name order), from after ``after`` (``also``: from ``after`` itself), at most ``depth`` levels down."""
    def below(rel: list[str]) -> Iterator[tuple[list[str], str]]:
        here = "/".join([base.rstrip("/"), *rel]) or "/"
        for n in visible(store, resource, prefix, here):
            r = [*rel, n]
            if after is not None and r < after and after[:len(r)] != r:
                continue                    # it and all below it came before
            st = store.stat(resource, prefix, f"{here.rstrip('/')}/{n}") or {}
            kind = st.get("kind")
            if kind is None:
                continue                    # gone meanwhile
            if after is None or r > after or also and r == after:
                yield r, kind
            if kind == "dir" and (depth is None or len(r) < depth):
                yield from below(r)
    yield from below([])


def glob(store: Any, resource: str, prefix: str, base: str, req: dict, limits: Any) -> dict:
    """The paths below ``base`` matching ``pattern``, in path order, at most ``limit``; ``next`` when ``limit`` or the
    walk's bound stopped it."""
    try:
        after = uncursor(req.get("cursor"))
    except ValueError:
        return refuse("bad_request", field="cursor")
    if after is not None and not (isinstance(after, list) and all(isinstance(c, str) for c in after)):
        return refuse("bad_request", field="cursor")
    pattern = comps(req["pattern"])
    limit, found, seen = req.get("limit", limits.glob_limit), [], 0
    depth = None if "**" in pattern else len(pattern)
    for rel, _ in walk(store, resource, prefix, base, after, depth):
        seen += 1
        if matches(pattern, rel):
            found.append("/".join([base.rstrip("/"), *rel]))
            if len(found) == limit:
                return P.ok({"paths": found, "next": cursor(*rel)})
        if seen >= VISITS:
            return P.ok({"paths": found, "next": cursor(*rel)})
    return P.ok({"paths": found})


def search(store: Any, resource: str, prefix: str, base: str, req: dict, limits: Any) -> dict:
    """Lines of the text files below ``base`` (those matching ``glob``) that contain ``query``; ``next`` when ``limit``
    matches were found, ``search_bytes`` were read or the walk's bound was met; ``skipped``: files of this page not
    searched (``too_large``, ``not_text``). The next page goes on after both. A cursor is ``[segments, line]``: after
    that line of that file, or (line 0) after that file."""
    try:
        after = uncursor(req.get("cursor"))
    except ValueError:
        return refuse("bad_request", field="cursor")
    if after is not None and not (isinstance(after, list) and len(after) == 2 and isinstance(after[0], list) and after[0]
                                  and all(isinstance(c, str) for c in after[0]) and type(after[1]) is int and after[1] >= 0):
        return refuse("bad_request", field="cursor")
    flags = 0 if req.get("case", True) else re.IGNORECASE
    query = re.compile(req["query"] if req.get("regex") else re.escape(req["query"]), flags)
    only = comps(req["glob"]) if "glob" in req else None
    limit, room = req.get("limit", limits.search_limit), bounds.content() - 4 * bounds.SMALL
    found: list[dict] = []
    skipped: list[dict] = []
    spent = seen = 0
    last: tuple[list[str], int] | None = None
    start, inside = (after[0], after[1]) if after else (None, 0)
    for rel, kind in walk(store, resource, prefix, base, start, None, also=inside > 0):
        seen += 1
        if kind == "file" and (only is None or matches(only, rel)):
            path = "/".join([base.rstrip("/"), *rel])
            skip_to = inside if rel == start else 0
            why = None
            try:
                got = whole(store, resource, prefix, path, limits.read_bytes)
            except ValueError:
                got, why = None, "too_large"
            if got is not None:
                try:
                    text = got[0].decode()
                except UnicodeDecodeError:
                    why = "not_text"
                else:
                    spent += len(got[0])
                    for n, line in enumerate(text.splitlines(), 1):
                        if n <= skip_to or not query.search(line):
                            continue
                        hit = {"path": path, "line": n, "text": line[:LINE]}
                        room -= len(json.dumps(hit)) + 1
                        if (len(found) == limit or room < 0) and last is not None:
                            return P.ok({"matches": found, "next": cursor(*last), "skipped": skipped})
                        found.append(hit)
                        last = (rel, n)
            if why is not None:
                skipped.append({"path": path, "why": why})
            if spent >= limits.search_bytes:
                return P.ok({"matches": found, "next": cursor(rel, 0), "skipped": skipped})
        if seen >= VISITS:
            return P.ok({"matches": found, "next": cursor(rel, 0), "skipped": skipped})
    return P.ok({"matches": found, "skipped": skipped})
