"""An OpenAI-compatible Chat Completions adapter: the inference contract (``protocol``) as a
``POST {endpoint}/chat/completions``, the answer back as a result. The endpoint and the secret are the
Worker's (``targets.connection``); the model and options are the executor's."""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from .protocol import result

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
        body: dict[str, Any] = {"model": model, "messages": self.messages(request)}
        tools = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                   "parameters": t.get("input_schema", {"type": "object"})}}
                 for t in request.get("tools", [])]
        if tools:
            body["tools"] = tools
        if "maxTokens" in (request.get("options") or {}):
            body["max_tokens"] = request["options"]["maxTokens"]
        headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {self.secret}"} if self.secret else {})}
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 — the Worker's own endpoint
            answer = json.loads(r.read())
        choice = answer["choices"][0]
        msg = choice.get("message") or {}
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except ValueError:
                args = {}
            calls.append({"id": c["id"], "name": c["function"]["name"], "input": args if isinstance(args, dict) else {}})
        return result(msg.get("content") or "", calls, STOPS.get(choice.get("finish_reason")))
