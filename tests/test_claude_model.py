"""The Model/Agent split (SEL16, SEL13): the Agent's harness builds a neutral inference request and
reads the result; the Claude backend only converts it to and from a Messages request. A fake client
stands in for the API (no credential, nothing billed)."""

import json

from entelia.wire import Endpoint, Init
from entelia_agent import AgentState, flows, harness
from entelia_model.claude import ClaudeBackend


class Fake:
    def __init__(self, response):
        self.response, self.requests = response, []

    def post(self, path, content, cast_to, options):
        self.requests.append(json.loads(content))
        return json.dumps(self.response)


READ = {"name": "read", "description": "Read a file.", "operation": "read", "input_schema": {"type": "object"}}


def state() -> AgentState:
    """An Agent with a Workspace binding whose offer gives ``workspace__read``, and one round of the conversation."""
    s = AgentState(events=[
        {"seq": 0, "kind": "user", "text": "summarize /notes.txt", "arch": "none"},
        {"seq": 1, "kind": "assistant", "text": "", "calls": [{"id": "c1_0", "name": "workspace__read",
                                                             "input": {"path": "/notes.txt"}}], "arch": "none"},
        {"seq": 2, "kind": "result", "cid": "c1_0", "content": {"ok": {"text": "a\nb\n"}}, "arch": "none"},
    ])
    bid = flows.bind(s, "workspace", Endpoint(Init(1), "+"))
    flows.register(s, bid, "workspace", [READ], "offer")
    return s


def request() -> dict:
    req, _report, why = harness.build_input(state())
    assert why is None
    return req


def test_the_harness_request_is_neutral_and_its_own():
    r = request()
    assert r["op"] == "infer" and r["system"] == harness.SYSTEM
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
    out = ClaudeBackend({}, client=fake).infer("claude-opus-5-5", {k: v for k, v in request().items() if k != "op"})
    call = {"id": "toolu_2", "name": "sandbox__run", "input": {"argv": ["wc"]}}
    thinking = {"type": "opaque", "data": {"anthropic": {"type": "thinking", "thinking": ""}}}    # model.md change 4
    assert out == {"text": "", "calls": [call], "stop": "tool", "usage": None, "model": None,
                   "parts": [thinking, {"type": "call", **call}]}
    r = fake.requests[0]
    assert "fallbacks" not in r  # the provider's fallback only where the executor's creator allowed it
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
    assert harness.answer(ok(text="2 lines")) == {"end": "2 lines", "final": True}
    assert harness.answer(ok(stop="refusal")) == {"end": "the model declined", "status": "failed", "reason": "refusal"}
    assert harness.answer(ok(text="")) == harness.answer(ok(text=" \n")) == {"end": "the model gave no answer", "final": True}
    assert harness.answer(ok(calls=[{"id": "x", "name": "a", "input": 3}], stop="tool")) == \
        {"end": "the model gave an invalid call", "status": "failed", "reason": "bad_call"}
    assert harness.answer({"refused": "bad_request"}) == \
        {"end": "the model failed: refused (bad_request)", "status": "failed", "reason": "refused"}
    call = {"id": "x", "name": "ui__ask", "input": {}}
    assert harness.answer(ok(calls=[call], stop="tool")) == {"calls": [call], "text": ""}


def test_the_backend_names_the_model_and_usage_and_asks_for_a_fallback_only_when_allowed():
    """model.md §4.1, decision F2: ``model`` and ``usage`` in the answer; ``parts`` in the model's order."""
    fake = Fake({"stop_reason": "end_turn", "model": "claude-fallback", "usage": {
        "input_tokens": 7, "output_tokens": 3, "cache_read_input_tokens": 2},
        "content": [{"type": "text", "text": "a"}, {"type": "tool_use", "id": "t1", "name": "x", "input": {}},
                    {"type": "text", "text": "b"}]})
    req = {"system": "", "messages": [{"role": "user", "parts": [{"type": "text", "text": "hi"}]},
                                      {"role": "tool", "id": "t0", "content": "no", "error": True}],
           "tools": [], "fallback": True}
    out = ClaudeBackend({}, client=fake).infer("m", req)
    assert out["model"] == "claude-fallback" and out["usage"] == {"input_tokens": 7, "output_tokens": 3, "cache_read_tokens": 2}
    assert [p["type"] for p in out["parts"]] == ["text", "call", "text"] and out["text"] == "ab" and out["stop"] == "tool"
    r = fake.requests[0]
    assert r["fallbacks"] == "default"
    assert r["messages"][0] == {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    assert r["messages"][1]["content"][0]["is_error"] is True  # a tool result never joins a user's own text
