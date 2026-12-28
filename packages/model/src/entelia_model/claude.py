"""The Claude backend: the inference contract (``protocol``) as a Messages request, the response
back as a result. It adds nothing of its own to the request — the system text and the tools are the
caller's. The credential is the connection's secret, or the SDK's own (``ANTHROPIC_API_KEY`` or an
``ant auth login`` profile in the Worker's environment) only when the service is configured
``ambient: true``; with neither, the target is unresolvable. Never in a state, a message or the
journal (security.md §2). Configuration: ``claude_effort``
(default ``medium``). The provider's server-side fallback is asked for only when the executor's creator allowed it
(``fallback`` in the request); the answer names the model that answered (``model``).

Thinking and redacted-thinking blocks come back as opaque parts (``{"type": "opaque", "data": {"anthropic": block}}``)
and are sent back as they came from a later request's assistant ``parts``; an opaque part of another driver is left out
and counted (``opaque_dropped``); any other block the response has is named in ``omitted`` (model.md §4.1)."""

from __future__ import annotations

from typing import Any

from entelia_std import decimals

from .protocol import assistant_parts, foreign, other_part, result, user_texts
from .targets import Lost, NotSent, Rejected, Unreadable, rejected

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MARK = "anthropic"                          # what this driver's opaque parts are keyed by
OPAQUE = ("thinking", "redacted_thinking")  # the blocks it keeps as opaque parts, to be sent back unchanged


class ClaudeBackend:
    effect = "read"  # the Messages API, with no tools but the caller's own: a request only answers; it is charged each time

    @staticmethod
    def limits(model: str) -> dict:
        return {"context_tokens": None, "output_tokens": None, "input_parts": ["text"], "tools": True, "streaming": False}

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
                out.append({"role": "user", "content": m["text"]} if "parts" not in m
                           else {"role": "user", "content": [{"type": "text", "text": t} for t in user_texts(m)]})
            elif m["role"] == "assistant":
                blocks = []
                for p in assistant_parts(m):        # in their order; another driver's opaque part is left out
                    if p["type"] == "text" and p["text"]:
                        blocks.append({"type": "text", "text": p["text"]})
                    elif p["type"] == "call":
                        blocks.append({"type": "tool_use", "id": p["id"], "name": p["name"], "input": p["input"]})
                    elif p["type"] == "opaque" and MARK in p["data"]:
                        blocks.append(p["data"][MARK])
                out.append({"role": "assistant", "content": blocks})
            else:
                block = {"type": "tool_result", "tool_use_id": m["id"],
                         "content": m["content"] if isinstance(m["content"], str)
                         else decimals.dumps(m["content"], sort_keys=True), **({"is_error": True} if m.get("error") else {})}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                        and all(b["type"] == "tool_result" for b in out[-1]["content"]):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return out

    def infer(self, model: str, request: dict) -> dict:
        if "temperature" in (request.get("options") or {}):
            raise Rejected("unsupported", what="temperature")  # adaptive thinking takes none: nothing sent
        if (kind := other_part(request)) is not None:
            raise Rejected("unsupported", what=kind)
        tools = [{"name": t["name"], "description": t.get("description", ""),
                  "input_schema": t.get("input_schema", {"type": "object"})} for t in request.get("tools", [])]
        client = self.client()
        import anthropic
        import httpx
        try:
            response = self._create(client, model, request, tools)
        except anthropic.APITimeoutError as e:
            raise Lost(type(e).__name__) from None
        except anthropic.APIConnectionError as e:  # sent, unless the connection was never made
            raise (NotSent if isinstance(e.__cause__, httpx.ConnectError) else Lost)(type(e).__name__) from None
        except anthropic.APIStatusError as e:
            if e.status_code in (408, 529) or e.status_code >= 500:
                raise Lost(f"HTTP {e.status_code}") from None
            raise rejected(e.status_code, str(e.message)[:4096]) from None
        try:
            answer = decimals.loads(response)
            parts, omitted = [], []
            for i, b in enumerate(answer["content"]):
                if b["type"] == "text":
                    parts.append({"type": "text", "text": b["text"]})
                elif b["type"] == "tool_use":
                    if not decimals.is_object(b.get("input")):     # never replaced by {}: the answer cannot be read
                        raise Unreadable(f"a tool_use whose input is not an object: {b['name']!r}")
                    parts.append({"type": "call", "id": b["id"], "name": b["name"], "input": b["input"]})
                elif b["type"] in OPAQUE:
                    parts.append({"type": "opaque", "data": {MARK: b}})
                else:
                    omitted.append({"index": i, "type": str(b["type"])[:64]})
            out = result(stop={"refusal": "refusal", "max_tokens": "max_tokens"}.get(answer.get("stop_reason")),
                         usage=self._usage(answer.get("usage")), parts=parts, omitted=omitted,
                         opaque_dropped=foreign(request, MARK),
                         model=answer.get("model") if isinstance(answer.get("model"), str) else None)
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise Unreadable(f"the response is not an inference result: {e}") from None
        return out

    @staticmethod
    def _usage(u: Any) -> dict | None:
        if not isinstance(u, dict) or type(u.get("input_tokens")) is not int or type(u.get("output_tokens")) is not int:
            return None
        out = {"input_tokens": u["input_tokens"], "output_tokens": u["output_tokens"]}
        for theirs, ours in (("cache_read_input_tokens", "cache_read_tokens"), ("cache_creation_input_tokens", "cache_write_tokens")):
            if type(u.get(theirs)) is int:
                out[ours] = u[theirs]
        return out

    def _create(self, client: Any, model: str, request: dict, tools: list) -> Any:
        """The response's text. The body goes as our own JSON text, and the answer is read from its text:
        the SDK's Python floats would round a number."""
        options = request.get("options") or {}
        fallback = request.get("fallback") is True
        body = {"model": model, "max_tokens": options.get("maxTokens", 16000), "thinking": {"type": "adaptive"},
                "output_config": {"effort": self.effort}, **({"fallbacks": "default"} if fallback else {}),
                **({"system": request["system"]} if request.get("system") else {}),
                **({"tools": tools} if tools else {}), "messages": self.messages(request)}
        headers = {"Content-Type": "application/json", **({"anthropic-beta": FALLBACK_BETA} if fallback else {})}
        return client.post("/v1/messages", content=decimals.dumps(body).encode(), cast_to=str, options={"headers": headers})
