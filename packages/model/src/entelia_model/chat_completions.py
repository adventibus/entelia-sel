"""An OpenAI-compatible Chat Completions adapter: the inference contract (``protocol``) as a
``POST {endpoint}/chat/completions``, the answer back as a result. The endpoint and the secret are the
Worker's (``targets.connection``); the model and options are the executor's.

Carried without loss (model.md §4.1): user parts go as a content array, one text part each; an assistant message's
texts and calls keep their order, and one whose text follows a call (an order this protocol cannot say) is refused by
name with nothing sent; a tool result with ``error`` goes as ``{"error": true, "content": …}``, for the protocol has no
flag of its own; this driver makes no opaque part and leaves out (and counts) any it is sent."""

from __future__ import annotations

import http.client
import socket
import urllib.error
import urllib.request
from typing import Any, Callable

from entelia_std import decimals

from .protocol import assistant_parts, foreign, other_part, result, user_texts
from .targets import Lost, NotSent, Rejected, Unreadable, rejected

# what reading an answer of another shape raises, or one that is no JSON or nested without end
UNREADABLE = (KeyError, IndexError, TypeError, AttributeError, ValueError)
STOPS = {"length": "max_tokens", "content_filter": "refusal"}
MARK = "openai-compatible"      # the mark of an opaque part this driver would make (it makes none)


def _arguments(text: str) -> Any:
    """A call's arguments. gpt-oss sometimes closes the object once too often (``{…}}``): a
    complete object followed only by closing brackets is that object. Anything else that is not
    one JSON text raises ValueError (not an inference result)."""
    try:
        return decimals.loads(text or "{}")
    except ValueError:
        obj, i = decimals.decoder.raw_decode(text.strip())
        if text.strip()[i:].strip(" \n\t}]"):
            raise
        return obj


def _name(name: Any) -> Any:
    """A tool name. gpt-oss sometimes leaks a format token into it (``docs__text<|channel|>commentary``);
    no tool name contains ``<|``, so the name is what precedes it."""
    return name.split("<|", 1)[0] if isinstance(name, str) else name


def _once(arguments: str) -> str:
    """A call's streamed arguments as one JSON text. Some providers send the complete arguments
    again in a later chunk; the same object twice is that object. Different objects at one index
    are not one call: left as they are, they are refused as not an inference result."""
    dec, objs, i = decimals.decoder, [], 0
    text = arguments.strip()
    try:
        while i < len(text):
            obj, i = dec.raw_decode(text, i)
            objs.append(obj)
            while i < len(text) and text[i].isspace():
                i += 1
    except ValueError:
        return arguments
    return decimals.dumps(objs[0]) if len(objs) > 1 and all(o == objs[0] for o in objs) else arguments


def _usage(u: Any) -> dict | None:
    """What the service counted, in the contract's names; None if it said nothing usable."""
    if not isinstance(u, dict) or type(u.get("prompt_tokens")) is not int or type(u.get("completion_tokens")) is not int:
        return None
    out = {"input_tokens": u["prompt_tokens"], "output_tokens": u["completion_tokens"]}
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") if isinstance(u.get("prompt_tokens_details"), dict) else None
    return {**out, "cache_read_tokens": cached} if type(cached) is int else out


def _connected(e: BaseException) -> bool:
    """Whether the request may have reached the service: not for a refused connection or a name that does not resolve."""
    reason = getattr(e, "reason", e)
    return not isinstance(reason, (ConnectionRefusedError, socket.gaierror))


class ChatCompletions:
    effect = "read"  # the protocol's completions only answer; a service that acts by itself is declared by its operator (``model_services.<name>.effect``)

    @staticmethod
    def limits(model: str) -> dict:
        return {"context_tokens": None, "output_tokens": None, "input_parts": ["text"], "tools": True, "streaming": True}

    def __init__(self, cfg: dict[str, Any], conn: dict[str, Any]) -> None:
        if not conn.get("endpoint"):
            raise ValueError("an openai-compatible target needs a service or an endpoint")
        self.url = conn["endpoint"].rstrip("/") + "/chat/completions"
        self.secret = conn.get("secret")
        self.timeout = cfg.get("model_timeout_s", 120)

    @staticmethod
    def messages(request: dict) -> list[dict]:
        """Contract messages as Chat Completions messages; ``Rejected("unsupported", what=…)`` for one it cannot carry."""
        out = [{"role": "system", "content": request["system"]}] if request.get("system") else []
        for m in request["messages"]:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]} if "parts" not in m
                           else {"role": "user", "content": [{"type": "text", "text": t} for t in user_texts(m)]})
            elif m["role"] == "assistant":
                parts = [p for p in assistant_parts(m) if p["type"] != "opaque"]
                called = False
                for p in parts:
                    if p["type"] == "text" and p["text"] and called:
                        raise Rejected("unsupported", what="text after a call")      # nothing sent
                    called = called or p["type"] == "call"
                texts = [p["text"] for p in parts if p["type"] == "text" and p["text"]]
                calls = [{"id": p["id"], "type": "function",
                          "function": {"name": p["name"], "arguments": decimals.dumps(p["input"], sort_keys=True)}}
                         for p in parts if p["type"] == "call"]
                content = None if not texts else texts[0] if len(texts) == 1 else [{"type": "text", "text": t} for t in texts]
                out.append({"role": "assistant", "content": content, **({"tool_calls": calls} if calls else {})})
            else:
                content = m["content"] if isinstance(m["content"], str) else decimals.dumps(m["content"], sort_keys=True)
                if m.get("error"):
                    content = decimals.dumps({"error": True, "content": m["content"]}, sort_keys=True)
                out.append({"role": "tool", "tool_call_id": m["id"], "content": content})
        return out

    def infer(self, model: str, request: dict) -> dict:
        return self._infer(model, request, None)

    def infer_stream(self, model: str, request: dict, on_delta: Callable[[str], None]) -> dict:
        """The same inference with ``stream: true``: text deltas given to ``on_delta`` as they come;
        the chunks reassembled into the one answer (tool call fragments joined by index)."""
        return self._infer(model, request, on_delta)

    @staticmethod
    def _assembled(lines: Any, on_delta: Callable[[str], None]) -> dict:
        calls: dict[int, list[dict[str, Any]]] = {}  # tool call fragments by their index in the stream
        text, refused, finish, done, usage, model = [], [], None, False, None, None
        for raw in lines:
            line = raw.decode().strip() if isinstance(raw, bytes) else str(raw).strip()
            done = done or line == "data: [DONE]"
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            chunk = decimals.loads(line[5:], constants=True)
            if isinstance(chunk.get("error"), dict):  # an error sent in the stream (after a 200)
                raise Unreadable(f"the backend failed in the stream: {str(chunk['error'].get('message'))[:300]}")
            usage = chunk.get("usage") or usage
            model = chunk.get("model") or model
            choice = (chunk.get("choices") or [{}])[0]
            delta = choice.get("delta") or {}
            if isinstance(delta.get("content"), str) and delta["content"]:
                text.append(delta["content"])
                on_delta(delta["content"])
            if isinstance(delta.get("refusal"), str):
                refused.append(delta["refusal"])
            for c in delta.get("tool_calls") or []:
                at = calls.setdefault(c.get("index", 0), [])
                if not at or (c.get("id") and at[-1]["id"] and c["id"] != at[-1]["id"]):
                    at.append({"id": None, "function": {"name": "", "arguments": ""}})  # a new call: a new id at this index
                acc = at[-1]
                acc["id"] = c.get("id") or acc["id"]
                f = c.get("function") or {}
                acc["function"]["name"] += f.get("name") or ""
                acc["function"]["arguments"] += f.get("arguments") or ""
            finish = choice.get("finish_reason") or finish
        if finish is None and not done:
            raise Lost("the stream ended before the answer did")
        for at in calls.values():
            for acc in at:
                acc["function"]["arguments"] = _once(acc["function"]["arguments"])
        message = {"content": "".join(text), **({"refusal": "".join(refused)} if refused else {}),
                   **({"tool_calls": [c for k in sorted(calls) for c in calls[k]]} if calls else {})}
        return {"choices": [{"message": message, "finish_reason": finish}], "usage": usage, "model": model}

    def _infer(self, model: str, request: dict, on_delta: Callable[[str], None] | None) -> dict:
        if (kind := other_part(request)) is not None:
            raise Rejected("unsupported", what=kind)  # nothing sent
        body: dict[str, Any] = {"model": model, "messages": self.messages(request)}
        tools = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                   "parameters": t.get("input_schema", {"type": "object"})}}
                 for t in request.get("tools", [])]
        if tools:
            body["tools"] = tools
        if "maxTokens" in (request.get("options") or {}):
            body["max_tokens"] = request["options"]["maxTokens"]
        if "temperature" in (request.get("options") or {}):
            body["temperature"] = request["options"]["temperature"]
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {self.secret}"} if self.secret else {})}
        if on_delta is not None:
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}
        req = urllib.request.Request(self.url, data=decimals.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 — the Worker's own endpoint
                try:
                    answer = decimals.loads(r.read(), constants=True) if on_delta is None else self._assembled(r, on_delta)
                except UNREADABLE as e:
                    raise Unreadable(f"the response is not an inference result: {e}") from None
        except urllib.error.HTTPError as e:  # an answer, with an error status (at most 4 KiB of its body is read)
            if e.code in (408, 500, 502, 503, 504, 529) or e.code >= 500:
                raise Lost(f"HTTP {e.code}") from None
            if e.code == 425:
                raise NotSent("HTTP 425: not processed") from None
            try:
                said = e.read(4096).decode(errors="replace")
            except Exception:  # noqa: BLE001 — the body only refines the kind
                said = ""
            raise rejected(e.code, said) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:  # timeouts included
            what = f"{type(e).__name__}: {getattr(e, 'reason', '')}"[:200]
            raise (Lost(what) if _connected(e) else NotSent(what)) from None
        try:
            choice = answer["choices"][0]
            msg = choice.get("message") or {}
            parts: list[dict] = []
            text = msg.get("content") or ""
            refusal = msg.get("refusal")
            if not isinstance(text, str) or not (refusal is None or isinstance(refusal, str)):
                raise ValueError("not a text")
            parts += [{"type": "text", "text": t} for t in (text, refusal) if t]
            for c in msg.get("tool_calls") or []:
                args = _arguments(c["function"].get("arguments") or "{}")
                name = _name(c["function"].get("name"))
                if not decimals.is_object(args) or not isinstance(c.get("id"), str) or not isinstance(name, str):
                    raise ValueError("not a call")
                parts.append({"type": "call", "id": c["id"], "name": name, "input": args})
            said = answer.get("model")
        except UNREADABLE as e:
            raise Unreadable(f"the response is not an inference result: {e}") from None
        stop = "refusal" if refusal else STOPS.get(choice.get("finish_reason"))
        return result(stop=stop, usage=_usage(answer.get("usage")), model=said if isinstance(said, str) else None, parts=parts,
                      opaque_dropped=foreign(request, MARK))
