"""The Claude backend: the inference contract (``protocol``) as a Messages request, the response
back as a result. It adds nothing of its own to the request — the system text and the tools are the
caller's. The credential is the connection's secret, or the SDK's own (``ANTHROPIC_API_KEY`` or an
``ant auth login`` profile in the Worker's environment) only when the service is configured
``ambient: true``; with neither, the target is unresolvable. Never in a state, a message or the
journal (security.md §2). Configuration: ``claude_effort``
(default ``medium``)."""

from __future__ import annotations

from typing import Any

from entelia.errors import Transient
from entelia_std import decimals

from .protocol import result

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeBackend:
    effect = "read"  # the Messages API, with no tools but the caller's own: a request only answers; it is charged each time

    def __init__(self, cfg: dict[str, Any], conn: dict[str, Any] | None = None, client: Any = None) -> None:
        self.effort = cfg.get("claude_effort", "medium")
        self.conn = conn or {}
        self._client = client

    def client(self) -> Any:
        if self._client is None:
            import anthropic
            if not self.conn.get("secret") and not self.conn.get("ambient"):
                from .targets import Unresolvable
                raise Unresolvable("an anthropic target needs a service with a secret, or one configured ambient")
            given = {k: v for k, v in (("api_key", self.conn.get("secret")), ("base_url", self.conn.get("endpoint"))) if v}
            self._client = anthropic.Anthropic(max_retries=0, **given)   # the Tool decides what is sent again, and has it in its ledger
        return self._client

    @staticmethod
    def messages(request: dict) -> list[dict]:
        """Contract messages as Messages turns; consecutive tool results join one user turn."""
        out: list[dict] = []
        for m in request["messages"]:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                blocks = [{"type": "text", "text": m["text"]}] if m.get("text") else []
                blocks += [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["input"]}
                           for c in m.get("calls", [])]
                out.append({"role": "assistant", "content": blocks})
            else:
                block = {"type": "tool_result", "tool_use_id": m["id"],
                         "content": m["content"] if isinstance(m["content"], str)
                         else decimals.dumps(m["content"], sort_keys=True)}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return out

    def infer(self, model: str, request: dict) -> dict:
        tools = [{"name": t["name"], "description": t.get("description", ""),
                  "input_schema": t.get("input_schema", {"type": "object"})} for t in request.get("tools", [])]
        client = self.client()
        import anthropic

        from entelia_std import runtime

        from .targets import BackendError
        if "temperature" in (request.get("options") or {}):
            raise BackendError("a temperature with adaptive thinking: the API takes none")
        try:
            response = self._create(client, model, request, tools)
        except anthropic.APIConnectionError as e:  # timeouts included: tried again (finding #6)
            raise Transient(type(e).__name__) from None
        except anthropic.APIStatusError as e:
            if e.status_code in runtime.TRANSIENT_STATUS:
                raise Transient(f"HTTP {e.status_code}") from None
            raise BackendError(f"HTTP {e.status_code}") from None
        try:
            answer = decimals.loads(response)
            blocks = answer["content"]
            text = "".join(b["text"] for b in blocks if b["type"] == "text")
            calls = [{"id": b["id"], "name": b["name"], "input": b["input"] if decimals.is_object(b.get("input")) else {}}
                     for b in blocks if b["type"] == "tool_use"]
        except (KeyError, TypeError, ValueError) as e:
            raise BackendError(f"the response is not an inference result: {e}") from None
        stop = {"refusal": "refusal", "max_tokens": "max_tokens"}.get(answer.get("stop_reason"))
        return result(text, calls, stop)

    def _create(self, client: Any, model: str, request: dict, tools: list) -> Any:
        """The response's text. The body goes as our own JSON text, and the answer is read from its text:
        the SDK's Python floats would round a number."""
        options = request.get("options") or {}
        body = {"model": model, "max_tokens": options.get("maxTokens", 16000), "thinking": {"type": "adaptive"},
                "output_config": {"effort": self.effort}, "fallbacks": "default",
                **({"system": request["system"]} if request.get("system") else {}),
                **({"tools": tools} if tools else {}), "messages": self.messages(request)}
        return client.post("/v1/messages", content=decimals.dumps(body).encode(), cast_to=str, options={
            "headers": {"Content-Type": "application/json", "anthropic-beta": FALLBACK_BETA}})
