"""Reading answers as README §1–§2 and tool.md §4.1 give them: ``out`` is exactly one of ``{"ok": result}``,
``{"refused": why}``, ``{"uncertain": null | {"call_id": str}}``.

A refusal "is a reason name, then a typed detail" (workspace.md §5), written ``version_conflict {version}`` and
``unsupported: <what>``. Part I gives no wire form for the detail (GAPS.md G1): ``reason`` reads the name from a text
(``"name"`` or ``"name: detail"``) or from a map's ``why`` field, the one form the implementations under test use;
``detail`` is the map without ``why``.
"""

from __future__ import annotations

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
        return why.split(":", 1)[0].strip()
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
