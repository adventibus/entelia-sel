"""The Model's inference contract (SEL16): the same for every backend and every caller.

Request ``infer``: ``system`` (text), ``messages``, ``tools``:

- a message is ``{"role": "user", "text"}``, ``{"role": "assistant", "text"?, "calls": [call…]}``
  or ``{"role": "tool", "id", "content"}`` (the result of the call with that id, any JSON value);
- a call is ``{"id", "name", "input"}``; a tool is ``{"name", "description", "input_schema"}``.

Result: ``{"text", "calls": [call…], "stop"}`` with ``stop`` one of ``end`` (an answer),
``tool`` (calls to make), ``refusal``, ``max_tokens``. The Model knows nothing of who asks or what
the tools do: what a call means is the caller's.

Numbers are carried as ``entelia_std.decimals`` says, in the request and in the result: a backend
writes the one with ``dumps`` and reads the other with ``loads``."""

from __future__ import annotations

from typing import Any

from entelia_std import decimals

STOPS = ("end", "tool", "refusal", "max_tokens")


def request_error(req: dict) -> str | None:
    msgs, tools = req.get("messages"), req.get("tools", [])
    if not isinstance(req.get("system", ""), str) or not isinstance(msgs, list) or not msgs \
            or not isinstance(tools, list):
        return "bad_request"
    for m in msgs:
        role = m.get("role") if isinstance(m, dict) else None
        if role == "user" and isinstance(m.get("text"), str):
            continue
        if role == "assistant" and isinstance(m.get("calls", []), list) \
                and all(is_call(c) for c in m.get("calls", [])):
            continue
        if role == "tool" and isinstance(m.get("id"), str) and "content" in m:
            continue
        return "bad_message"
    if not all(isinstance(t, dict) and isinstance(t.get("name"), str) for t in tools):
        return "bad_tool"
    return None


def is_call(c: Any) -> bool:
    return isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str) \
        and decimals.is_object(c.get("input"))


def result(text: str = "", calls: list[dict] | None = None, stop: str | None = None) -> dict:
    calls = list(calls or [])
    return {"text": text, "calls": calls, "stop": stop or ("tool" if calls else "end")}
