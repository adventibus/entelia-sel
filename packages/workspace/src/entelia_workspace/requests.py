"""The Workspace's requests, as Part I §4.2 types them (workspace.md): what each operation takes, checked by the handler
before anything is recorded (Part II §4, H1), and the input schemas its ``describe`` offers. Pure functions only."""

from __future__ import annotations

import base64
import re
from typing import Any

from entelia_std import scope as S

from . import parts

PATHS = {"move": ("from", "to"), "glob": ("path",), "search": ("path",), "narrow": (), "derive": (), "attach": ()}
CHANGES = frozenset({"write", "delete", "mkdir", "move", "edit", "write_part", "write_end", "write_cancel"})
FILES = frozenset({"stat", "read", "list", "glob", "search", "write", "delete", "mkdir", "move", "edit", *parts.OPS})
SCOPED = frozenset({"narrow", "derive", "attach"})
MANAGE = frozenset({"holders", "uploads", "cancel_upload", "close"})
CONDITIONAL = frozenset({"edit", "move"})       # always conditional on the storage's lock or ETag
EDITS = 64                                      # replacements in one ``edit``
TEXT = 1024                                     # characters of a pattern or a query


refuse = parts.refuse     # a refusal: the reason's name, and a typed detail where there is one (workspace.md §5)


def why(out: dict) -> str | None:
    """The reason's name of a refusal, in either form."""
    r = out.get("refused") if isinstance(out, dict) else None
    return r.get("why") if isinstance(r, dict) else r.split(":")[0] if isinstance(r, str) else None


def natural(v: Any, least: int = 0) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= least


def decoded(data: Any) -> bytes | None:
    """A base64 ``data`` field's bytes; None if it is not valid base64."""
    if not isinstance(data, str):
        return None
    try:
        return base64.b64decode(data, validate=True)
    except ValueError:
        return None


def page_fault(req: dict, most: int) -> str | None:
    """``{limit?: 1..most, cursor?: str}`` (README §7)."""
    if "limit" in req and not (natural(req["limit"], 1) and req["limit"] <= most):
        return "limit"
    if "cursor" in req and not (isinstance(req["cursor"], str) and 0 < len(req["cursor"]) <= 4096):
        return "cursor"
    return None


def pattern_fault(p: Any) -> bool:
    return not isinstance(p, str) or not p or len(p) > TEXT or p.startswith("/") or "\x00" in p \
        or any(c in ("", ".", "..") for c in p.split("/"))


def fault(op: str, req: dict, limits: Any) -> str | None:
    """The first field of ``req`` that does not have the operation's type; None if it is well formed. Paths are only
    seen to be text here; their scope is the caller's to check."""
    for f in PATHS.get(op, ("path",)) if op in FILES else ():
        if not isinstance(req.get(f), str) and not (op in ("glob", "search") and f not in req):
            return f
    page = {"list": limits.list_page, "glob": limits.glob_limit, "search": limits.search_limit}
    if op in page and (f := page_fault(req, page[op])):
        return f
    if op in ("holders", "uploads") and (f := page_fault(req, 64)):
        return f
    if op == "read":
        lines = "line" in req or "lines" in req
        if lines:
            if not natural(req.get("line"), 1):
                return "line"
            if not natural(req.get("lines"), 1):
                return "lines"
            if any(f in req for f in ("offset", "length", "encoding")):
                return next(f for f in ("offset", "length", "encoding") if f in req)
        else:
            if req.get("encoding", "base64") != "base64":
                return "encoding"
            for f in ("offset", "length"):
                if f in req and not natural(req[f]):
                    return f
    elif op == "glob":
        if pattern_fault(req.get("pattern")):
            return "pattern"
    elif op == "search":
        q = req.get("query")
        if not isinstance(q, str) or not q or len(q) > TEXT:
            return "query"
        if "glob" in req and pattern_fault(req["glob"]):
            return "glob"
        for f in ("regex", "case"):
            if f in req and not isinstance(req[f], bool):
                return f
        if req.get("regex"):
            try:
                re.compile(q)
            except re.error:
                return "query"
    elif op == "write":
        if "data" in req or req.get("encoding") is not None:
            if req.get("encoding") != "base64" or decoded(req.get("data")) is None or "text" in req:
                return "data"
        elif not isinstance(req.get("text"), str):
            return "text"
        if "exclusive" in req and not isinstance(req["exclusive"], bool):
            return "exclusive"
        if "expected_version" in req:
            if not (req["expected_version"] is None or isinstance(req["expected_version"], str)):
                return "expected_version"
            if req.get("exclusive"):
                return "exclusive"
    elif op == "delete":
        if "expected_version" in req and not isinstance(req["expected_version"], str):
            return "expected_version"
    elif op == "move":
        if "expected_version" in req and not (req["expected_version"] is None or isinstance(req["expected_version"], str)):
            return "expected_version"
        if "replace" in req:                    # gone in v0.1: a move never replaces silently (``to_version``)
            return "replace"
        if "to_version" in req and not isinstance(req["to_version"], str):
            return "to_version"
    elif op == "edit":
        if not isinstance(req.get("expected_version"), str):
            return "expected_version"
        edits = req.get("edits")
        if not isinstance(edits, list) or not 0 < len(edits) <= EDITS or not all(
                isinstance(e, dict) and isinstance(e.get("old"), str) and e["old"] and isinstance(e.get("new"), str) for e in edits):
            return "edits"
    elif op == "narrow":
        if S.norm(req.get("prefix")) is None:
            return "prefix"
        if "mode" in req and req["mode"] not in ("r", "rw"):
            return "mode"
    elif op == "attach":
        if "prefix" in req and S.norm(req["prefix"]) is None:
            return "prefix"
        if req.get("mode") not in ("r", "rw"):
            return "mode"
        if req.get("connection") not in ("copy", "direct"):
            return "connection"
        kinds = req.get("kinds")
        if not isinstance(kinds, list) or not kinds or not all(isinstance(k, str) and 0 < len(k) <= 64 for k in kinds):
            return "kinds"
    elif op == "cancel_upload":
        if not isinstance(req.get("id"), str) or not parts.ID.fullmatch(req["id"]):
            return "id"
    return None


def changes(req: dict) -> bool:
    """Whether the request changes files: what an ``r`` end may not ask (``write_status`` reads)."""
    return req["op"] in CHANGES


def conditional(req: dict) -> bool:
    """A change on a version: ``write``/``delete``/``move`` with ``expected_version``, and ``edit``."""
    return req["op"] == "edit" or req["op"] in ("write", "delete", "move") and "expected_version" in req


# ---- what ``describe`` offers (agent.md "Standard bindings": ToolEntry) ----------------------------------------

PATH = {"type": "string", "description": "absolute path"}
PAGE = {"limit": {"type": "integer", "minimum": 1}, "cursor": {"type": "string", "description": "the next of a cut list"}}
SCHEMAS: dict[str, dict] = {
    "read": {"type": "object", "required": ["path"], "properties": {
        "path": PATH, "encoding": {"type": "string", "enum": ["base64"]}, "offset": {"type": "integer", "minimum": 0},
        "length": {"type": "integer", "minimum": 0}, "line": {"type": "integer", "minimum": 1},
        "lines": {"type": "integer", "minimum": 1}}},
    "list": {"type": "object", "required": ["path"], "properties": {"path": PATH, **PAGE}},
    "glob": {"type": "object", "required": ["pattern"], "properties": {
        "pattern": {"type": "string", "description": "relative to path: *, **, ?, [...]"}, "path": PATH, **PAGE}},
    "search": {"type": "object", "required": ["query"], "properties": {
        "query": {"type": "string"}, "path": PATH, "glob": {"type": "string"}, "regex": {"type": "boolean"},
        "case": {"type": "boolean"}, **PAGE}},
    "write": {"type": "object", "required": ["path"], "properties": {
        "path": PATH, "text": {"type": "string"}, "encoding": {"type": "string", "enum": ["base64"]}, "data": {"type": "string"},
        "exclusive": {"type": "boolean"}, "expected_version": {"type": ["string", "null"]}}},
    "edit": {"type": "object", "required": ["path", "expected_version", "edits"], "properties": {
        "path": PATH, "expected_version": {"type": "string"},
        "edits": {"type": "array", "minItems": 1, "maxItems": EDITS, "items": {
            "type": "object", "required": ["old", "new"], "properties": {"old": {"type": "string"}, "new": {"type": "string"}}}}}},
    "delete": {"type": "object", "required": ["path"], "properties": {"path": PATH, "expected_version": {"type": "string"}}},
    "move": {"type": "object", "required": ["from", "to"], "properties": {
        "from": PATH, "to": PATH, "expected_version": {"type": ["string", "null"]},
        "to_version": {"type": "string", "description": "the version to must have; without it, to must be absent"}}},
}
DESCRIPTIONS = {
    "read": "Read a file of the workspace: its text, or with encoding base64 its bytes; a large file in parts (offset, "
            "length, go on from next) or by lines (line, lines, go on from next_line). The answer carries its version.",
    "list": "List the names in a directory of the workspace; go on from next with cursor.",
    "glob": "Find paths by a pattern relative to path (*, **, ?, [...]); go on from next with cursor.",
    "search": "Search text files below path for query (regex: true for a regular expression); go on from next.",
    "write": "Write a whole file (parent directories are made); exclusive: true creates only; expected_version "
             "writes only if the file is still at that version (null: only if absent).",
    "edit": "Replace exact text in a file at expected_version: each old must match exactly once in that version.",
    "delete": "Delete a file; with expected_version only if it is still at that version.",
}
