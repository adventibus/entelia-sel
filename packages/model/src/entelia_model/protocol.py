"""The Model's inference contract (SEL16; docs/spec/executors/model.md Part I §4): the same for every backend and
every caller.

Request ``infer``: ``system`` (text), ``messages``, ``tools``, ``stream`` (a hint), ``wait_s`` (a shorter retry bound):

- a message is ``{"role": "user", "text"}`` or ``{"role": "user", "parts": [part…]}``,
  ``{"role": "assistant", "text"?, "calls"?: [call…]}``, ``{"role": "assistant", "parts": [out part…]}`` (an answer's
  own ``parts`` sent back as they came) or ``{"role": "tool", "id", "content", "error"?}`` (the result of the call with
  that id, any JSON value; ``error``: the tool reported a failure);
- a part is ``{"type": "text", "text"}``; ``image`` and ``document`` are named so that they are refused by name
  (``unsupported {what: "image"}``) where the executor's ``limits.input_parts`` does not list them, never dropped;
- a call is ``{"id", "name", "input"}``; a tool is ``{"name", "description"?, "input_schema"?}``;
- an out part is ``{"type": "text", "text"}``, ``{"type": "call", "id", "name", "input"}`` or ``{"type": "opaque",
  "data"}``: a block the backend gave that the caller only sends back (a thinking block and its signature), in the
  driver's own form (``data``, an object keyed by the driver's mark), never read by the caller and never text.

Result: ``{"text", "calls", "stop", "usage", "model", "parts"?, "omitted"?, "opaque_dropped"?}``: ``stop`` one of
``end`` (an answer), ``tool`` (calls to make), ``refusal``, ``max_tokens``; ``usage`` what the backend counted, or
``None``; ``model`` the model that answered as the backend names it, or ``None``; ``parts`` text, calls and opaque
parts in the order the model gave them, from which ``text`` and ``calls`` are made, written only when that order says
more than ``text`` followed by ``calls``, and always with an opaque part (model.md §4.1): an answer never carries its
text twice for nothing, which would halve the largest one that fits; ``omitted`` the output blocks that are neither,
named by index and type, never silently dropped; ``opaque_dropped`` the opaque parts of the request this backend could
not take (another driver's). The Model knows nothing of who asks or what the tools do.

Numbers are carried as ``entelia_std.decimals`` says, in the request and in the result: a backend
writes the one with ``dumps`` and reads the other with ``loads``."""

from __future__ import annotations

from typing import Any

from entelia_std import decimals
from entelia_std import protocol as P

STOPS = ("end", "tool", "refusal", "max_tokens")
PART_TYPES = ("text", "image", "document")      # the part types the contract names; only ``text`` is always taken
USAGE = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def request_error(req: dict, retry_s: int | None, limits: dict) -> str | dict | None:
    """Why an ``infer`` request is refused before anything is recorded or sent (model.md §5, handler M2), else None.
    ``retry_s`` and ``limits`` are the executor's, fixed at its creation; with retrying off (``retry_s`` null) no
    ``wait_s`` is in range."""
    msgs, tools, wait = req.get("messages"), req.get("tools", []), req.get("wait_s")
    if not isinstance(req.get("system", ""), str) or not isinstance(msgs, list) or not msgs or not isinstance(tools, list) \
            or "wait_s" in req and (retry_s is None or type(wait) is not int or not 1 <= wait <= retry_s):
        return "bad_request"
    parts = input_parts(limits)
    for m in msgs:
        why = message_error(m, parts)
        if why is not None:
            return why
    if not all(isinstance(t, dict) and isinstance(t.get("name"), str) for t in tools):
        return "bad_tool"
    if tools and limits.get("tools", True) is False:
        return P.why("unsupported", what="tools")
    return None


def message_error(m: Any, parts: list[str]) -> str | dict | None:
    role = m.get("role") if isinstance(m, dict) else None
    if role == "user":
        if isinstance(m.get("text"), str) and "parts" not in m:
            return None
        given = m.get("parts")
        if "text" in m or not isinstance(given, list) or not given:
            return "bad_message"
        for p in given:
            kind = p.get("type") if isinstance(p, dict) else None
            if kind == "text" and isinstance(p.get("text"), str):
                continue
            if kind in PART_TYPES and kind != "text":
                if kind not in parts:
                    return P.why("unsupported", what=kind)
                continue
            return "bad_message"
        return None
    if role == "assistant":
        if "parts" in m:
            given = m["parts"]
            ok = "text" not in m and "calls" not in m and isinstance(given, list) and all(is_out_part(p) for p in given)
            return None if ok else "bad_message"
        calls = m.get("calls", [])
        if isinstance(m.get("text", ""), str) and isinstance(calls, list) and all(is_call(c) for c in calls):
            return None
        return "bad_message"
    if role == "tool" and isinstance(m.get("id"), str) and "content" in m and isinstance(m.get("error", False), bool):
        return None
    return "bad_message"


def input_parts(limits: dict) -> list[str]:
    return sorted({"text", *(limits.get("input_parts") or [])})


def user_texts(m: dict) -> list[str]:
    """The texts of a user message, in order: its ``text``, or its text parts (a backend refuses any other part
    before it sends)."""
    if "parts" not in m:
        return [m["text"]]
    return [p["text"] for p in m["parts"] if p["type"] == "text"]


def other_part(request: dict) -> str | None:
    """The first part type other than text in ``request``: what a backend that takes text only refuses by name."""
    for m in request["messages"]:
        for p in m.get("parts", []) if m["role"] == "user" else []:
            if p["type"] != "text":
                return p["type"]
    return None


def is_call(c: Any) -> bool:
    return isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str) \
        and decimals.is_object(c.get("input"))


def is_out_part(p: Any) -> bool:
    """One part of an answer (model.md §4.1): text, a call, or an opaque block of a driver."""
    kind = p.get("type") if isinstance(p, dict) else None
    return kind == "text" and set(p) == {"type", "text"} and isinstance(p["text"], str) \
        or kind == "call" and set(p) == {"type", "id", "name", "input"} and is_call(p) \
        or kind == "opaque" and set(p) == {"type", "data"} and decimals.is_object(p["data"])


def assistant_parts(m: dict) -> list[dict]:
    """An assistant message's parts in order: its own ``parts``, else its text followed by its calls."""
    return m["parts"] if "parts" in m else plain(m.get("text") or "", m.get("calls", []))


def foreign(request: dict, mark: str) -> int:
    """The opaque parts of ``request`` that a driver whose mark is ``mark`` did not make: it leaves them out."""
    return sum(p["type"] == "opaque" and mark not in p["data"]
               for m in request["messages"] if m["role"] == "assistant" for p in assistant_parts(m))


def result(text: str = "", calls: list[dict] | None = None, stop: str | None = None, usage: dict | None = None,
           model: str | None = None, parts: list[dict] | None = None, omitted: list[dict] | None = None,
           opaque_dropped: int = 0) -> dict:
    """A result of the contract. Given ``parts``, ``text`` and ``calls`` are made from them; else the parts are the text
    followed by the calls. ``parts`` is written only when it is not that plain order (model.md §4.1); ``omitted`` and
    ``opaque_dropped`` only when there is something to say."""
    if parts is None:
        parts = plain(text, calls or [])
    text = "".join(p["text"] for p in parts if p["type"] == "text")
    calls = [{k: p[k] for k in ("id", "name", "input")} for p in parts if p["type"] == "call"]
    return {"text": text, "calls": calls, "stop": stop or ("tool" if calls else "end"), "usage": usage, "model": model,
            **({} if parts == plain(text, calls) else {"parts": parts}), **({"omitted": omitted} if omitted else {}),
            **({"opaque_dropped": opaque_dropped} if opaque_dropped else {})}


def plain(text: str, calls: list[dict]) -> list[dict]:
    """The parts of an answer that is its text, then its calls: what an absent ``parts`` means."""
    return ([{"type": "text", "text": text}] if text else []) + [{"type": "call", **c} for c in calls]


def readable(out: Any) -> dict:
    """``out`` as a result of the contract, or ``ValueError``: what a backend answered that cannot be read as one is
    never repaired (``unreadable``)."""
    if not isinstance(out, dict) or out.get("stop") not in STOPS:
        raise ValueError("no stop of the contract")
    usage, model, parts = out.get("usage"), out.get("model"), out.get("parts")
    if usage is not None and not (isinstance(usage, dict) and set(usage) <= set(USAGE)
                                  and {"input_tokens", "output_tokens"} <= set(usage)
                                  and all(type(v) is int and v >= 0 for v in usage.values())):
        raise ValueError("usage")
    if model is not None and not isinstance(model, str):
        raise ValueError("model")
    omitted, dropped = out.get("omitted") or [], out.get("opaque_dropped", 0)
    if not isinstance(omitted, list) or not all(isinstance(o, dict) and set(o) == {"index", "type"} and type(o["index"]) is int
                                                and o["index"] >= 0 and isinstance(o["type"], str) for o in omitted):
        raise ValueError("omitted")
    if type(dropped) is not int or dropped < 0:
        raise ValueError("opaque_dropped")
    if parts is None:
        text, calls = out.get("text", ""), out.get("calls", [])
        if not isinstance(text, str) or not isinstance(calls, list) or not all(is_call(c) for c in calls):
            raise ValueError("text or calls")
        return result(text, calls, out["stop"], usage, model, omitted=omitted, opaque_dropped=dropped)
    if not isinstance(parts, list) or not all(is_out_part(p) for p in parts):
        raise ValueError("parts")
    return result(stop=out["stop"], usage=usage, model=model, parts=parts, omitted=omitted, opaque_dropped=dropped)
