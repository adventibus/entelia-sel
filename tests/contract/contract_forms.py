"""Reading answers as README §1–§2 and tool.md §4.1 give them: ``out`` is exactly one of ``{"ok": result}``,
``{"refused": why}``, ``{"uncertain": null | {"call_id": str}}``.

A refusal (README §1) is the reason's name alone as a string when it has no detail, else ``{"why": name, ...detail}``
(GAPS.md G1, resolved). ``reason`` reads the name and refuses any other form (free text after a name included);
``detail`` is the map without ``why``.
"""

from __future__ import annotations

import re
from typing import Any


def kind(out: dict) -> str:
    assert isinstance(out, dict) and len(out) == 1 and next(iter(out)) in ("ok", "refused", "uncertain"), \
        f"exactly one of ok, refused, uncertain: {out!r}"
    return next(iter(out))


def ok(out: dict) -> Any:
    assert kind(out) == "ok", out
    return out["ok"]


def reason(out: dict) -> str:
    assert kind(out) == "refused", f"refused: {out!r}"
    why = out["refused"]
    if isinstance(why, str):
        assert re.fullmatch(r"[a-z][a-z0-9_]*", why), f"a reason name alone, no text after it: {why!r}"
        return why
    assert isinstance(why, dict) and isinstance(why.get("why"), str), f"a reason name: {why!r}"
    return why["why"]


def detail(out: dict) -> dict:
    why = out["refused"]
    return {k: v for k, v in why.items() if k != "why"} if isinstance(why, dict) else {}


def refused(out: dict, *names: str) -> bool:
    return kind(out) == "refused" and reason(out) in names


def call_id(out: dict) -> str:
    """The ``call_id`` of an ``uncertain {call_id}``."""
    assert kind(out) == "uncertain", out
    u = out["uncertain"]
    assert isinstance(u, dict) and isinstance(u.get("call_id"), str) and u["call_id"], f"uncertain {{call_id}}: {out!r}"
    return u["call_id"]


def sizes(described: dict) -> dict:
    """tool.md §4.3 [v0.1] (owner's decision C8): ``describe.sizes`` publishes the request and result size limits."""
    s = described.get("sizes")
    assert isinstance(s, dict) and set(s) == {"request_bytes", "result_bytes"}, f"describe.sizes: {s!r}"
    assert all(type(v) is int and v > 0 for v in s.values()), s
    return s


def ends_of(value: Any) -> list[dict]:
    """Every endpoint reference ``{chan, sign}`` named in a value."""
    found: list[dict] = []
    if isinstance(value, dict):
        if set(value) == {"chan", "sign"}:
            return [value]
        for v in value.values():
            found += ends_of(v)
    elif isinstance(value, list):
        for v in value:
            found += ends_of(v)
    return found
