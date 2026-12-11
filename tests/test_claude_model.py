"""The Model/Agent split (SEL16, SEL13): the Agent's harness builds a neutral inference request and
reads the result; the Claude backend only converts it to and from a Messages request. A fake client
stands in for the API (no credential, nothing billed)."""

from types import SimpleNamespace as NS

from entelia_agent import harness
from entelia_model.claude import ClaudeBackend


class Fake:
    def __init__(self, response):
        self.response, self.requests = response, []
        self.beta = NS(messages=NS(create=self.create))

    def create(self, **request):
        self.requests.append(request)
        return self.response


TRANSCRIPT = [
    {"role": "user", "text": "summarize /notes.txt"},
    {"role": "tool", "tool": "model", "op": "lookup", "out": {"ok": {}}},
    {"role": "tool", "tool": "workspace", "op": "read", "req": {"op": "read", "path": "/notes.txt"},
     "out": {"ok": {"text": "a\nb\n"}}, "id": "toolu_1"},
]


def test_the_harness_request_is_neutral_and_its_own():
    r = harness.request(TRANSCRIPT)
    assert r["system"] == harness.SYSTEM and r["tools"] == [harness.USE]
    assert r["messages"] == [
        {"role": "user", "text": "summarize /notes.txt"},  # the lookup is the harness's own step
        {"role": "assistant", "calls": [{"id": "toolu_1", "name": "use",
                                         "input": {"tool": "workspace", "op": "read", "input": {"path": "/notes.txt"}}}]},
        {"role": "tool", "id": "toolu_1", "content": {"ok": {"text": "a\nb\n"}}},
    ]


def test_the_backend_converts_only():
    fake = Fake(NS(stop_reason="tool_use", content=[
        NS(type="thinking", thinking=""),
        NS(type="tool_use", id="toolu_2", name="use", input={"tool": "sandbox", "op": "run", "input": {"argv": ["wc"]}})]))
    out = ClaudeBackend({}, client=fake).infer("claude-opus-5-5", {k: v for k, v in harness.request(TRANSCRIPT).items()
                                                                  if k != "op"})
    assert out == {"text": "", "calls": [{"id": "toolu_2", "name": "use",
                                          "input": {"tool": "sandbox", "op": "run", "input": {"argv": ["wc"]}}}],
                   "stop": "tool"}
    r = fake.requests[0]
    assert r["model"] == "claude-opus-5-5" and r["thinking"] == {"type": "adaptive"}
    assert r["system"] == harness.SYSTEM and r["tools"][0]["name"] == "use"
    assert r["messages"] == [
        {"role": "user", "content": "summarize /notes.txt"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "use",
                                           "input": {"tool": "workspace", "op": "read", "input": {"path": "/notes.txt"}}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1",
                                      "content": '{"ok": {"text": "a\\nb\\n"}}'}]},
    ]
    assert "api_key" not in r  # the credential is the client's, never in the request


def test_the_harness_reads_answers():
    ok = lambda **r: {"ok": {"text": "", "calls": [], "stop": "end", **r}}  # noqa: E731
    assert harness.action(ok(text="2 lines")) == {"action": "final", "text": "2 lines"}
    assert harness.action(ok(stop="refusal"))["text"] == "the model declined the task"
    assert harness.action(ok(calls=[{"id": "x", "name": "use", "input": {"op": 3}}], stop="tool"))["text"] \
        == "the model gave an invalid call"
    assert harness.action({"refused": "bad_request"})["text"] == "the model failed"
    assert harness.action(ok(calls=[{"id": "x", "name": "use", "input": {"tool": "ui", "op": "ask", "input": {}}}],
                             stop="tool")) == {"action": "tool", "tool": "ui", "op": "ask", "input": {}, "id": "x"}
