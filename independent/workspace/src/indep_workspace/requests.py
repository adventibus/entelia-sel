"""Request forms (workspace.md §4.2, tool.md §4.2): which operations exist, who may ask them, their typed fields.

`check(req)` returns None for a well-formed request, else the refusal `bad_request {field}`. Paths are checked
separately against the asking end's scope (`within`)."""

from __future__ import annotations

from typing import Any

# What each end may ask (workspace.md §3, §4.2). Uploads, attachments and the sweep are not offered by this
# implementation (describe: `parts: null`, `attachment: null`; parts and `attach` are refused `unsupported`).
READS = ("describe", "stat", "read", "list", "glob", "search")
CHANGES = ("write", "delete", "mkdir", "move", "edit")
PARTS = ("write_part", "write_end", "write_status", "write_cancel")
ENDS = ("narrow", "derive", "attach")
SETTLE = ("check_effect", "record_resolution", "resolver", "reconcile", "unsettled")
MANAGE = ("holders", "uploads", "cancel_upload", "close")
ALL = READS + CHANGES + PARTS + ENDS + SETTLE + MANAGE

STORAGE = READS[1:] + CHANGES          # served with a storage call (an intent first, in a nonrepeatable Workspace)
EFFECT_FREE = READS
CONDITIONAL = ("edit", "move")         # and write/delete with expected_version

_S, _I, _B = "str", "int", "bool"
PATH = "path"

FIELDS: dict[str, dict[str, tuple[str, bool]]] = {   # op -> field -> (kind, required)
    "describe": {},
    "stat": {"path": (PATH, True)},
    "read": {"path": (PATH, True), "encoding": (_S, False), "offset": (_I, False), "length": (_I, False),
             "line": (_I, False), "lines": (_I, False)},
    "list": {"path": (PATH, True), "limit": (_I, False), "cursor": (_S, False)},
    "glob": {"pattern": (_S, True), "path": (PATH, False), "limit": (_I, False), "cursor": (_S, False)},
    "search": {"query": (_S, True), "path": (PATH, False), "glob": (_S, False), "regex": (_B, False),
               "case": (_B, False), "limit": (_I, False), "cursor": (_S, False)},
    "write": {"path": (PATH, True), "text": (_S, False), "data": (_S, False), "encoding": (_S, False),
              "exclusive": (_B, False), "expected_version": ("version?", False)},
    "delete": {"path": (PATH, True), "expected_version": ("version?", False)},
    "mkdir": {"path": (PATH, True)},
    "move": {"from": (PATH, True), "to": (PATH, True), "expected_version": (_S, False), "to_version": (_S, False)},
    "edit": {"path": (PATH, True), "expected_version": (_S, True), "edits": ("edits", True)},
    "narrow": {"prefix": (PATH, True), "mode": ("mode", False)},
    "derive": {},
    "check_effect": {"call_id": (_S, True), "disposition": (_S, True), "by": (_S, False), "evidence": (_S, False)},
    "record_resolution": {"call_id": (_S, True), "resolution": ("map", True)},
    "resolver": {"calls": ("strs", True), "rights": ("strs", True)},
    "reconcile": {"call_id": (_S, True)},
    "unsettled": {"limit": (_I, False), "cursor": (_S, False)},
    "holders": {"limit": (_I, False), "cursor": (_S, False)},
    "uploads": {"limit": (_I, False), "cursor": (_S, False)},
    "cancel_upload": {"id": (_S, True)},
    "close": {},
}


def normal(path: Any) -> bool:
    """A contract Path: absolute, no `.`/`..`/empty part, no NUL, no trailing slash (but `/`)."""
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path or len(path) > 4096:
        return False
    return path == "/" or all(p not in ("", ".", "..") for p in path[1:].split("/"))


def _kind_ok(kind: str, v: Any) -> bool:
    if kind == PATH:
        return normal(v)
    if kind == _S:
        return isinstance(v, str)
    if kind == _I:
        return isinstance(v, int) and not isinstance(v, bool)
    if kind == _B:
        return isinstance(v, bool)
    if kind == "version?":
        return v is None or isinstance(v, str)
    if kind == "mode":
        return v in ("r", "rw")
    if kind == "map":
        return isinstance(v, dict)
    if kind == "strs":
        return isinstance(v, list) and 1 <= len(v) <= 64 and all(isinstance(x, str) for x in v) \
            and len(set(v)) == len(v)
    if kind == "edits":
        return isinstance(v, list) and 1 <= len(v) <= 64 and all(
            isinstance(e, dict) and set(e) == {"old", "new"} and isinstance(e["old"], str) and e["old"]
            and isinstance(e["new"], str) for e in v)
    raise AssertionError(kind)


def check(req: dict) -> str | None:
    """The first field that is wrong, or None."""
    op = req["op"]
    fields = FIELDS.get(op)
    if fields is None:
        return None                       # an operation this implementation refuses as `unsupported`
    for k in req:
        if k != "op" and k not in fields:
            return k
    for k, (kind, required) in fields.items():
        if k not in req:
            if required:
                return k
        elif not _kind_ok(kind, req[k]):
            return k
    if op == "read":
        lines, bytes_ = {"line", "lines"} & set(req), {"offset", "length"} & set(req)
        if lines and (bytes_ or len(lines) != 2 or req["line"] < 1 or req["lines"] < 1):
            return "line"
        if req.get("offset", 0) < 0 or req.get("length", 1) < 1:
            return "offset"
        if req.get("encoding", "base64") != "base64":
            return "encoding"
    if op == "write":
        if ("text" in req) == ("data" in req):
            return "text"
        if ("data" in req) != (req.get("encoding") == "base64") or ("text" in req and "encoding" in req):
            return "encoding"
        if req.get("exclusive") and "expected_version" in req:
            return "exclusive"
    if op in ("glob",) and (req["pattern"].startswith("/") or ".." in req["pattern"].split("/") or not req["pattern"]):
        return "pattern"
    if op == "search" and not req["query"]:
        return "query"
    if "limit" in fields and "limit" in req and req["limit"] < 1:
        return "limit"
    if op == "resolver" and not set(req["rights"]) <= {"check", "settle"}:
        return "rights"
    if op == "check_effect":
        if req["disposition"] not in ("happened", "not_happened", "superseded"):
            return "disposition"
        if ("by" in req) != (req["disposition"] == "superseded"):
            return "by"
        if len(req.get("evidence", "")) > 1024:
            return "evidence"
    return None


def paths(req: dict) -> list[str]:
    """The request's paths, each to be within the end's scope."""
    return [req[k] for k in ("path", "from", "to") if k in req]


def within(path: str, prefix: str) -> bool:
    return prefix == "/" or path == prefix or path.startswith(prefix + "/")


def hidden(path: str) -> bool:
    """workspace.md §9 (and the G5 ruling): `/.entelia-resource` and all of `/.entelia` are no caller's path."""
    return path == "/.entelia-resource" or path == "/.entelia" or path.startswith("/.entelia/")
