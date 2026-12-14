"""An OpenAI-compatible Chat Completions adapter: the inference contract (``protocol``) as a
``POST {endpoint}/chat/completions``, the answer back as a result. The endpoint and the secret are the
Worker's (``targets.connection``); the model and options are the executor's."""

from __future__ import annotations

import json
import urllib.request
from typing import Any, Callable

from .protocol import result
from .targets import BackendError

STOPS = {"length": "max_tokens", "content_filter": "refusal"}


class ChatCompletions:
    def __init__(self, cfg: dict[str, Any], conn: dict[str, Any]) -> None:
        if not conn.get("endpoint"):
            raise ValueError("an openai-compatible target needs a service or an endpoint")
        self.url = conn["endpoint"].rstrip("/") + "/chat/completions"
        self.secret = conn.get("secret")
        self.timeout = cfg.get("model_timeout_s", 120)

    @staticmethod
    def messages(request: dict) -> list[dict]:
        out = [{"role": "system", "content": request["system"]}] if request.get("system") else []
        for m in request["messages"]:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                calls = [{"id": c["id"], "type": "function",
                          "function": {"name": c["name"], "arguments": json.dumps(c["input"], sort_keys=True)}}
                         for c in m.get("calls", [])]
                out.append({"role": "assistant", "content": m.get("text") or None, **({"tool_calls": calls} if calls else {})})
            else:
                content = m["content"] if isinstance(m["content"], str) else json.dumps(m["content"], sort_keys=True)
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
        text, calls, finish = [], {}, None
        for raw in lines:
            line = raw.decode().strip() if isinstance(raw, bytes) else str(raw).strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            choice = (json.loads(line[5:]).get("choices") or [{}])[0]
            delta = choice.get("delta") or {}
            if isinstance(delta.get("content"), str) and delta["content"]:
                text.append(delta["content"])
                on_delta(delta["content"])
            for c in delta.get("tool_calls") or []:
                acc = calls.setdefault(c.get("index", 0), {"id": None, "function": {"name": "", "arguments": ""}})
                acc["id"] = c.get("id") or acc["id"]
                f = c.get("function") or {}
                acc["function"]["name"] += f.get("name") or ""
                acc["function"]["arguments"] += f.get("arguments") or ""
            finish = choice.get("finish_reason") or finish
        message = {"content": "".join(text), **({"tool_calls": [calls[k] for k in sorted(calls)]} if calls else {})}
        return {"choices": [{"message": message, "finish_reason": finish}]}

    def _infer(self, model: str, request: dict, on_delta: Callable[[str], None] | None) -> dict:
        body: dict[str, Any] = {"model": model, "messages": self.messages(request)}
        tools = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                   "parameters": t.get("input_schema", {"type": "object"})}}
                 for t in request.get("tools", [])]
        if tools:
            body["tools"] = tools
        if "maxTokens" in (request.get("options") or {}):
            body["max_tokens"] = request["options"]["maxTokens"]
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {self.secret}"} if self.secret else {})}
        if on_delta is not None:
            body["stream"] = True
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 — the Worker's own endpoint
            try:
                answer = json.loads(r.read()) if on_delta is None else self._assembled(r, on_delta)
            except ValueError as e:
                raise BackendError(f"the response is not an inference result: {e}") from None
        try:
            choice = answer["choices"][0]
            msg = choice.get("message") or {}
            calls = []
            for c in msg.get("tool_calls") or []:
                args = json.loads(c["function"].get("arguments") or "{}")
                if not isinstance(args, dict) or not isinstance(c.get("id"), str) \
                        or not isinstance(c["function"].get("name"), str):
                    raise ValueError("not a call")
                calls.append({"id": c["id"], "name": c["function"]["name"], "input": args})
            text = msg.get("content") or ""
            if not isinstance(text, str):
                raise ValueError("not a text")
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as e:
            raise BackendError(f"the response is not an inference result: {e}") from None
        return result(text, calls, STOPS.get(choice.get("finish_reason")))
