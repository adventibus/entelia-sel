"""The Model/Agent split (SEL16, SEL13): the Agent's harness builds a neutral inference request and
reads the result; the Claude backend only converts it to and from a Messages request. A fake client
stands in for the API (no credential, nothing billed)."""

import json

from entelia_agent import AgentState, harness
from entelia_model.claude import ClaudeBackend


class Fake:
    def __init__(self, response):
        self.response, self.requests = response, []

    def post(self, path, content, cast_to, options):
        self.requests.append(json.loads(content))
        return json.dumps(self.response)


OPS = {"read": {"description": "Read a file.", "input_schema": {"type": "object"}}}
STATE = AgentState(descs={"workspace": {"kind": "workspace", "operations": OPS}}, events=[
    {"seq": 0, "kind": "user", "text": "summarize /notes.txt", "arch": "none"},
    {"seq": 1, "kind": "assistant", "text": "", "calls": [{"id": "c1_0", "name": "workspace__read",
                                                         "input": {"path": "/notes.txt"}}], "arch": "none"},
    {"seq": 2, "kind": "result", "cid": "c1_0", "content": {"ok": {"text": "a\nb\n"}}, "arch": "none"},
])


def test_the_harness_request_is_neutral_and_its_own():
    r = harness.request(STATE)
    assert r["system"] == harness.SYSTEM
    assert r["tools"] == [{"name": "workspace__read", "description": "Read a file.", "input_schema": {"type": "object"}}]
    assert r["messages"] == [
        {"role": "user", "text": "summarize /notes.txt"},
        {"role": "assistant", "text": "", "calls": [{"id": "c1_0", "name": "workspace__read", "input": {"path": "/notes.txt"}}]},
        {"role": "tool", "id": "c1_0", "content": {"ok": {"text": "a\nb\n"}}},
    ]


def test_the_backend_converts_only():
    fake = Fake({"stop_reason": "tool_use", "content": [
        {"type": "thinking", "thinking": ""},
        {"type": "tool_use", "id": "toolu_2", "name": "sandbox__run", "input": {"argv": ["wc"]}}]})
    out = ClaudeBackend({}, client=fake).infer("claude-opus-5-5", {k: v for k, v in harness.request(STATE).items()
                                                                  if k != "op"})
    assert out == {"text": "", "calls": [{"id": "toolu_2", "name": "sandbox__run", "input": {"argv": ["wc"]}}],
                   "stop": "tool"}
    r = fake.requests[0]
    assert r["model"] == "claude-opus-5-5" and r["thinking"] == {"type": "adaptive"}
    assert r["system"] == harness.SYSTEM and r["tools"][0]["name"] == "workspace__read"
    assert r["messages"][0] == {"role": "user", "content": "summarize /notes.txt"}
    assert r["messages"][1]["content"][-1] == {"type": "tool_use", "id": "c1_0", "name": "workspace__read",
                                               "input": {"path": "/notes.txt"}}
    assert r["messages"][2] == {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1_0",
                                                            "content": '{"ok": {"text": "a\\nb\\n"}}'}]}
    assert "api_key" not in r  # the credential is the client's, never in the request


def test_the_harness_reads_answers():
    ok = lambda **r: {"ok": {"text": "", "calls": [], "stop": "end", **r}}  # noqa: E731
    assert harness.answer(ok(text="2 lines")) == {"end": "2 lines"}
    assert harness.answer(ok(stop="refusal")) == {"end": "the model declined"}
    assert harness.answer(ok(text="")) == harness.answer(ok(text=" \n")) == {"end": "the model gave no answer"}
    assert harness.answer(ok(calls=[{"id": "x", "name": "a", "input": 3}], stop="tool")) == {"end": "the model gave an invalid call"}
    assert harness.answer({"refused": "bad_request"}) == {"end": "the model failed: refused (bad_request)"}
    call = {"id": "x", "name": "ui__ask", "input": {}}
    assert harness.answer(ok(calls=[call], stop="tool")) == {"calls": [call], "text": ""}
