"""A client of one OpenAI-compatible Chat Completions endpoint, written for this executor only.

``infer(target, model, options, request)`` sends one inference and returns the contract's ``ok`` result
(model.md §4.1), or raises one of the three backend failures of README §3:

- ``NotSent``: nothing reached the endpoint (no connection);
- ``Rejected(kind)``: the endpoint answered that it did nothing (``too_long``, ``unauthorized``, ``unknown_model``,
  ``rejected {status}``) or ``Passing("rate_limited")`` (a 429, retried by the executor);
- ``Lost``: sent, then a timeout, a lost connection, 408 or 5xx;
- ``Unreadable``: status 200 with an answer that cannot be read.

The credential is read from the Worker's environment, named by ``target.key_env``; it never enters the state.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
from typing import Any
from urllib.parse import urlsplit

DRIVER = "indep-chat"   # marks the opaque parts this client made, so it sends back only its own


class NotSent(Exception):
    pass


class Rejected(Exception):
    def __init__(self, kind: str | dict) -> None:
        super().__init__(str(kind))
        self.kind = kind            # README §1: the name, or {"why": name, ...detail}


class RateLimited(Exception):
    pass


class Lost(Exception):
    pass


class Unreadable(Exception):
    pass


# ---- the request ------------------------------------------------------------------------------------------------


def _content(content: Any) -> str:
    return content if isinstance(content, str) else json.dumps(content, sort_keys=True)


def _assistant(m: dict, dropped: list[int]) -> list[dict]:
    """One contract assistant message as Chat Completions messages, its order kept: a text after a call starts a new
    message, so that what the model said stays in the order it said it."""
    if "parts" in m:
        parts = m["parts"]
    else:
        parts = ([{"type": "text", "text": m["text"]}] if m.get("text") else []) + \
                [{"type": "call", **c} for c in m.get("calls", [])]
    out: list[dict] = []
    cur: dict = {"texts": [], "calls": [], "reasoning": []}
    for p in parts:
        if p["type"] == "text":
            if cur["calls"]:
                out.append(cur)
                cur = {"texts": [], "calls": [], "reasoning": []}
            cur["texts"].append(p["text"])
        elif p["type"] == "call":
            cur["calls"].append(p)
        else:   # opaque
            data = p.get("data")
            if isinstance(data, dict) and data.get("driver") == DRIVER and isinstance(data.get("reasoning_details"), list):
                cur["reasoning"] += data["reasoning_details"]
            else:
                dropped[0] += 1
    out.append(cur)
    made = []
    for seg in out:
        msg: dict = {"role": "assistant", "content": "".join(seg["texts"]) if seg["texts"] else None}
        if seg["calls"]:
            msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                  "function": {"name": c["name"], "arguments": json.dumps(c["input"], sort_keys=True)}}
                                 for c in seg["calls"]]
        if seg["reasoning"]:
            msg["reasoning_details"] = seg["reasoning"]
        if msg["content"] is None and "tool_calls" not in msg:
            msg["content"] = ""
        made.append(msg)
    return made


def body(model: str, options: dict, request: dict) -> tuple[dict, int]:
    """The Chat Completions body for a checked request, and how many opaque parts it left out."""
    msgs: list[dict] = []
    if request.get("system"):
        msgs.append({"role": "system", "content": request["system"]})
    dropped = [0]
    for m in request["messages"]:
        if m["role"] == "user":
            if "parts" in m:
                msgs.append({"role": "user", "content": [{"type": "text", "text": p["text"]} for p in m["parts"]]})
            else:
                msgs.append({"role": "user", "content": m["text"]})
        elif m["role"] == "assistant":
            msgs += _assistant(m, dropped)
        else:   # tool: an error reaches the backend inside the content it reads
            content = {"error": True, "content": m["content"]} if m.get("error") else m["content"]
            msgs.append({"role": "tool", "tool_call_id": m["id"], "content": _content(content)})
    b: dict = {"model": model, "messages": msgs}
    if request.get("tools"):
        b["tools"] = [{"type": "function", "function": {
            "name": t["name"], **({"description": t["description"]} if "description" in t else {}),
            "parameters": t.get("input_schema", {"type": "object"})}} for t in request["tools"]]
    if "maxTokens" in options:
        b["max_tokens"] = options["maxTokens"]
    if "temperature" in options:
        b["temperature"] = options["temperature"]
    return b, dropped[0]


# ---- the answer -------------------------------------------------------------------------------------------------


STOPS = {"stop": "end", "tool_calls": "tool", "function_call": "tool", "length": "max_tokens",
         "content_filter": "refusal"}


def result(data: Any) -> dict:
    """The contract's result from a status-200 body; ``Unreadable`` if it cannot be read as one."""
    try:
        choice = data["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError):
        raise Unreadable("no choice") from None
    if not isinstance(message, dict):
        raise Unreadable("no message")
    content = message.get("content")
    if isinstance(content, list):   # some servers give content as parts
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    if content is not None and not isinstance(content, str):
        raise Unreadable("content")
    parts: list[dict] = []
    reasoning = message.get("reasoning_details")
    if isinstance(reasoning, list) and reasoning:
        parts.append({"type": "opaque", "data": {"driver": DRIVER, "reasoning_details": reasoning}})
    if content:
        parts.append({"type": "text", "text": content})
    calls = []
    for c in message.get("tool_calls") or []:
        try:
            fn = c["function"]
            args = fn.get("arguments") or "{}"
            value = json.loads(args) if isinstance(args, str) else args
            call = {"id": str(c["id"]), "name": str(fn["name"]), "input": value}
        except (KeyError, TypeError, ValueError):
            raise Unreadable("a tool call") from None
        if not isinstance(value, dict):
            raise Unreadable("a tool call whose input is not an object")
        calls.append(call)
        parts.append({"type": "call", **call})
    refusal = message.get("refusal")
    stop = STOPS.get(choice.get("finish_reason"), "tool" if calls else "end")
    if isinstance(refusal, str) and refusal:
        stop = "refusal"
        if not content:
            parts.append({"type": "text", "text": refusal})
    if stop == "end" and calls:
        stop = "tool"
    u = data.get("usage")
    usage = None
    if isinstance(u, dict) and isinstance(u.get("prompt_tokens"), int) and isinstance(u.get("completion_tokens"), int):
        usage = {"input_tokens": u["prompt_tokens"], "output_tokens": u["completion_tokens"]}
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") if isinstance(
            u.get("prompt_tokens_details"), dict) else None
        if isinstance(cached, int):
            usage["cache_read_tokens"] = cached
    model = data.get("model")
    out = {"text": "".join(p["text"] for p in parts if p["type"] == "text"), "calls": calls, "stop": stop,
           "usage": usage, "model": model if isinstance(model, str) else None}
    if any(p["type"] == "opaque" for p in parts):
        out["parts"] = parts
    return out


def _rejected(status: int, raw: bytes) -> Exception:
    text = raw.decode(errors="replace").lower()
    if status == 429:
        return RateLimited()
    if status == 408 or status >= 500:
        return Lost(f"status {status}")
    if status == 400 and any(w in text for w in ("context length", "context_length", "too long", "maximum context",
                                                  "too many tokens")):
        return Rejected("too_long")
    if status in (401, 403):
        return Rejected("unauthorized")
    if status == 404:
        return Rejected("unknown_model")
    return Rejected({"why": "rejected", "status": status})


# ---- one exchange -----------------------------------------------------------------------------------------------


def infer(target: dict, model: str, options: dict, request: dict) -> dict:
    payload, dropped = body(model, options, request)
    url = urlsplit(target["endpoint"].rstrip("/") + "/chat/completions")
    timeout = target.get("timeout_s", 120)
    conn_cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(url.hostname, url.port, timeout=timeout)
    headers = {"Content-Type": "application/json"}
    key = os.environ.get(target["key_env"], "") if target.get("key_env") else ""
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = json.dumps(payload).encode()
    path = url.path + (f"?{url.query}" if url.query else "")
    try:
        try:
            conn.connect()
        except OSError as e:
            raise NotSent(str(e)) from None
        try:
            conn.request("POST", path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except (OSError, http.client.HTTPException, socket.timeout) as e:
            raise Lost(str(e)) from None
    finally:
        conn.close()
    if resp.status != 200:
        raise _rejected(resp.status, raw)
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise Unreadable("not JSON") from None
    if not isinstance(parsed, dict):
        raise Unreadable("not an object")
    out = result(parsed)
    if dropped:
        out["opaque_dropped"] = dropped
    return out
