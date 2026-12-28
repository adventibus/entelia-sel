"""Pure checks of what arrives and of what the creator gives (model.md §4.1, §5, §8; tool.md §4.2)."""

from __future__ import annotations

import hashlib
from decimal import Decimal, InvalidOperation
from typing import Any

from entelia import codec

CLASSES = ("read", "idempotent", "deduplicated", "nonrepeatable")
NAMED_PARTS = ("image", "document")   # named so that a request carrying one is refused by name


def is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def good_key(k: Any) -> bool:
    return is_int(k) or (isinstance(k, str) and 1 <= len(k) <= 128)


def digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(codec.encode(value)).hexdigest()


def identity(req: dict) -> dict:
    """What makes two requests the same call: all of it but the display hint ``stream``."""
    return {k: v for k, v in req.items() if k != "stream"}


# ---- infer ------------------------------------------------------------------------------------------------------


def _part(p: Any, accepted: list[str]) -> str | dict | None:
    if not isinstance(p, dict) or not isinstance(p.get("type"), str):
        return "bad_message"
    if p["type"] == "text":
        return None if isinstance(p.get("text"), str) else "bad_message"
    if p["type"] in NAMED_PARTS:
        return None if p["type"] in accepted else {"why": "unsupported", "what": p["type"]}
    return "bad_message"


def _call(c: Any) -> bool:
    return isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str) \
        and isinstance(c.get("input"), dict)


def _out_part(p: Any) -> bool:
    if not isinstance(p, dict):
        return False
    t = p.get("type")
    if t == "text":
        return isinstance(p.get("text"), str)
    if t == "call":
        return _call(p)
    if t == "opaque":
        return isinstance(p.get("data"), dict)
    return False


def message_error(m: Any, accepted: list[str]) -> str | dict | None:
    if not isinstance(m, dict):
        return "bad_message"
    role = m.get("role")
    if role == "user":
        if set(m) == {"role", "text"}:
            return None if isinstance(m["text"], str) else "bad_message"
        if set(m) == {"role", "parts"} and isinstance(m["parts"], list) and m["parts"]:
            for p in m["parts"]:
                why = _part(p, accepted)
                if why:
                    return why
            return None
        return "bad_message"
    if role == "assistant":
        if "parts" in m:
            ok = set(m) == {"role", "parts"} and isinstance(m["parts"], list) and all(_out_part(p) for p in m["parts"])
            return None if ok else "bad_message"
        if not set(m) <= {"role", "text", "calls"}:
            return "bad_message"
        if "text" in m and not isinstance(m["text"], str):
            return "bad_message"
        if "calls" in m and not (isinstance(m["calls"], list) and all(_call(c) for c in m["calls"])):
            return "bad_message"
        return None
    if role == "tool":
        ok = set(m) <= {"role", "id", "content", "error"} and isinstance(m.get("id"), str) and "content" in m \
            and isinstance(m.get("error", False), bool)
        return None if ok else "bad_message"
    return "bad_message"


def infer_error(req: dict, retry_s: int | None, limits: dict) -> str | dict | None:
    """The refusal of a malformed ``infer``, or ``None``: in the order of model.md §5."""
    if not isinstance(req.get("system", ""), str):
        return "bad_request"
    msgs = req.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return "bad_request"
    if not isinstance(req.get("tools", []), list):
        return "bad_request"
    if "wait_s" in req:
        w = req["wait_s"]
        if not is_int(w) or w < 1 or (retry_s is not None and w > retry_s):
            return "bad_request"
    if "stream" in req and not (isinstance(req["stream"], dict) and isinstance(req["stream"].get("ref"), str)):
        return "bad_request"
    accepted = list(limits.get("input_parts", []))
    for m in msgs:
        why = message_error(m, accepted)
        if why:
            return why
    for t in req.get("tools", []):
        if not isinstance(t, dict) or not isinstance(t.get("name"), str) or not t["name"]:
            return "bad_tool"
        if "description" in t and not isinstance(t["description"], str):
            return "bad_tool"
        if "input_schema" in t and not isinstance(t["input_schema"], dict):
            return "bad_tool"
    if req.get("tools") and not limits.get("tools", True):
        return {"why": "unsupported", "what": "tools"}
    return None


# ---- the budget -------------------------------------------------------------------------------------------------


def dec(v: Any) -> Decimal | None:
    try:
        d = Decimal(v) if isinstance(v, str) else None
    except InvalidOperation:
        return None
    return d if d is not None and d.is_finite() and d >= 0 else None


def budget_ok(b: Any) -> bool:
    if b is None:
        return True
    if not isinstance(b, dict) or not b or not set(b) <= {"tokens", "priced", "price"}:
        return False
    if "tokens" in b and not (is_int(b["tokens"]) and b["tokens"] >= 0):
        return False
    if "priced" in b:
        p = b.get("price")
        if dec(b["priced"]) is None or not isinstance(p, dict) or set(p) != {"input", "output"} \
                or dec(p["input"]) is None or dec(p["output"]) is None:
            return False
    elif "price" in b:
        return False
    return "tokens" in b or "priced" in b


def reached(budget: dict | None, spent: dict) -> bool:
    if budget is None:
        return False
    if "tokens" in budget and spent["tokens"] >= budget["tokens"]:
        return True
    return "priced" in budget and Decimal(spent["priced"]) >= Decimal(budget["priced"])


def spend(budget: dict | None, spent: dict, usage: Any) -> dict:
    """``spent`` grown by one recorded answer's ``usage``."""
    if not isinstance(usage, dict):
        return spent
    i, o = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
    priced = Decimal(spent["priced"])
    if budget is not None and "price" in budget:
        priced += (Decimal(i) * Decimal(budget["price"]["input"]) + Decimal(o) * Decimal(budget["price"]["output"])) \
            / Decimal(1_000_000)
    return {"tokens": spent["tokens"] + i + o, "priced": str(priced.normalize()) if priced else "0"}


# ---- settlement (tool.md §4.2) ----------------------------------------------------------------------------------

DISPOSITIONS = ("happened", "not_happened", "superseded")


def resolution_ok(r: Any, call_id: str) -> bool:
    if not isinstance(r, dict) or not isinstance(r.get("resolution_id"), str) or not r["resolution_id"]:
        return False
    if r.get("disposition") not in DISPOSITIONS or r.get("call_id") != call_id:
        return False
    if not isinstance(r.get("by"), str) or not is_int(r.get("at")) or not isinstance(r.get("basis"), str):
        return False
    if r.get("retry") not in ("none", "new_call_allowed"):
        return False
    for f in ("evidence", "note"):
        if f in r and not (isinstance(r[f], str) and len(r[f]) <= 1024):
            return False
    return len(codec.encode(r)) <= 16 * 1024
