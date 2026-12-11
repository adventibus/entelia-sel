"""The Claude model adapter (SEL16): the transcript becomes a Messages request, a ``use`` call the
next action, plain text the final answer, a refusal a final text. A fake client stands in for the
API (no credential, nothing billed)."""

from types import SimpleNamespace as NS

import pytest
from entelia_model import backends


class Fake:
    def __init__(self, response):
        self.response, self.requests = response, []
        self.beta = NS(messages=NS(create=self.create))

    def create(self, **request):
        self.requests.append(request)
        return self.response


@pytest.fixture
def fake(monkeypatch):
    def install(response):
        client = Fake(response)
        monkeypatch.setattr(backends, "_claude_client", client)
        return client
    return install


TRANSCRIPT = [
    {"role": "user", "text": "summarize /notes.txt"},
    {"role": "tool", "tool": "model", "op": "lookup", "out": {"ok": {}}},
    {"role": "tool", "tool": "workspace", "op": "read", "req": {"op": "read", "path": "/notes.txt"},
     "out": {"ok": {"text": "a\nb\n"}}},
]


def test_request_and_tool_action(fake):
    c = fake(NS(stop_reason="tool_use", content=[
        NS(type="thinking", thinking=""),
        NS(type="tool_use", name="use", input={"tool": "sandbox", "op": "run", "input": {"argv": ["wc", "-l"]}})]))
    assert backends.claude_model(TRANSCRIPT) == {"action": "tool", "tool": "sandbox", "op": "run",
                                                 "input": {"argv": ["wc", "-l"]}}
    r = c.requests[0]
    assert r["model"] == "claude-opus-5-5" and r["thinking"] == {"type": "adaptive"}
    assert r["messages"] == [
        {"role": "user", "content": "summarize /notes.txt"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "s1", "name": "use",
                                           "input": {"tool": "workspace", "op": "read", "input": {"path": "/notes.txt"}}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "s1",
                                      "content": '{"ok": {"text": "a\\nb\\n"}}'}]},
    ]
    assert "api_key" not in r  # the credential is the client's, never in the request


def test_final_refusal_and_invalid(fake):
    fake(NS(stop_reason="end_turn", content=[NS(type="text", text="2 lines")]))
    assert backends.claude_model(TRANSCRIPT[:1]) == {"action": "final", "text": "2 lines"}
    fake(NS(stop_reason="refusal", content=[]))
    assert backends.claude_model(TRANSCRIPT[:1])["text"] == "the model declined the task"
    fake(NS(stop_reason="tool_use", content=[NS(type="tool_use", name="use", input={"op": 3})]))
    assert backends.claude_model(TRANSCRIPT[:1])["text"] == "the model gave an invalid call"
