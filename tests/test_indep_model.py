"""The independent Model (independent/model, ``indep.model``), quick tier: its Chat Completions mapping, and the
executor in one process (the SDK's ``System``) against the contract tests' fake server, a Worker lost at the commit
that counts an attempt included. Its contract is checked from outside by tests/contract (composed tier)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from entelia import codec
from entelia.testing.system import Crash, System

from indep_model import Model, ModelState, Wait, chat

sys.path.insert(0, str(Path(__file__).resolve().parent / "contract"))
from fakes import inference_fake  # noqa: E402

MSG = [{"role": "user", "text": "hi"}]


# ---- the mapping ----------------------------------------------------------------------------------------------


def test_assistant_parts_reach_the_backend_in_order():
    req = {"messages": [*MSG, {"role": "assistant", "parts": [
        {"type": "text", "text": "a"}, {"type": "call", "id": "c1", "name": "f", "input": {"x": 1}},
        {"type": "text", "text": "b"}]}, {"role": "tool", "id": "c1", "content": {"r": 2}, "error": True}]}
    body, dropped = chat.body("m", {}, req)
    roles = [(m["role"], m.get("content"), [c["id"] for c in m.get("tool_calls", [])]) for m in body["messages"]]
    assert roles[1:3] == [("assistant", "a", ["c1"]), ("assistant", "b", [])] and dropped == 0
    assert json.loads(body["messages"][3]["content"]) == {"error": True, "content": {"r": 2}}


def test_opaque_parts_come_back_and_a_foreign_one_is_dropped_and_counted():
    out = chat.result({"model": "m", "choices": [{"finish_reason": "stop", "message": {
        "content": "hi", "reasoning_details": [{"type": "reasoning.text", "text": "think"}]}}]})
    assert out["text"] == "hi" and [p["type"] for p in out["parts"]] == ["opaque", "text"]
    req = {"messages": [*MSG, {"role": "assistant", "parts": [*out["parts"], {"type": "opaque", "data": {"x": 1}}]}]}
    body, dropped = chat.body("m", {}, req)
    assert body["messages"][1]["reasoning_details"] == [{"type": "reasoning.text", "text": "think"}] and dropped == 1


def test_a_non_object_tool_input_is_unreadable_and_a_refusal_is_stop_refusal():
    with pytest.raises(chat.Unreadable):
        chat.result({"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "c", "type": "function", "function": {"name": "f", "arguments": "[1]"}}]}}]})
    out = chat.result({"choices": [{"finish_reason": "stop", "message": {"content": None, "refusal": "no"}}]})
    assert out["stop"] == "refusal" and out["calls"] == []


# ---- the executor in one process ------------------------------------------------------------------------------


class _Raw:
    def __init__(self, v):
        self.v = v

    @classmethod
    def from_bytes(cls, m):
        return cls(codec.decode(m))


@pytest.fixture
def fake():
    f = inference_fake.serve()
    yield f
    f.stop()


def system(fake, **fields):
    s = System([Model, Wait])
    use, use_m = s.channel()
    manage, manage_m = s.channel()
    client = s.outside("client", [use, manage])
    s.add("model", Model, ModelState(target={"endpoint": fake.url}, model="fake", manage=manage_m,
                                     **{"retry_s": None, **fields}), [use_m, manage_m])
    return s, client, use, manage


def ask(s, client, end, req, key):
    client.send(end, codec.encode({"p": "call", "key": key, "req": req}))
    s.run()
    return [x.v["out"] for x in client.read(_Raw, end) if x.v.get("p") == "reply" and x.v["key"] == key]


def test_infer_describe_and_a_repeat(fake):
    s, client, use, manage = system(fake)
    [d] = ask(s, client, manage, {"op": "describe"}, 1)
    assert d["ok"]["model"] == "fake" and d["ok"]["effects"]["class"] == "read"
    [out] = ask(s, client, use, {"op": "infer", "messages": MSG}, 2)
    assert out["ok"]["text"] == "hello" and out["ok"]["usage"] == {"input_tokens": 7, "output_tokens": 3}
    assert ask(s, client, use, {"op": "infer", "messages": MSG}, 2) == [out] and len(fake.requests) == 1
    assert ask(s, client, use, {"op": "infer", "messages": []}, 3) == [{"refused": "bad_request"}]
    assert s.state("model").spent["tokens"] == 10


def test_a_nonrepeatable_attempt_lost_with_its_worker_is_uncertain_and_never_sent():
    """The attempt is counted in a commit before the backend call; a Worker lost right after it leaves an attempt
    that may have landed: a nonrepeatable call is then ``uncertain`` and is not sent again."""
    f = inference_fake.serve()
    try:
        s, client, use, _ = system(f, effect="nonrepeatable")
        client.send(use, codec.encode({"p": "call", "key": 1, "req": {"op": "infer", "messages": MSG}}))
        s.crash_at = len(s.journal) + 1
        with pytest.raises(Crash):
            s.run()
        assert f.requests == []
        s.run()
        [reply] = [x.v for x in client.read(_Raw, use)]
        assert reply["out"] == {"uncertain": {"call_id": "m1"}} and f.requests == []
    finally:
        f.stop()


def test_a_read_attempt_lost_with_its_worker_counts(fake):
    s, client, use, _ = system(fake)
    client.send(use, codec.encode({"p": "call", "key": 1, "req": {"op": "infer", "messages": MSG}}))
    s.crash_at = len(s.journal) + 1
    with pytest.raises(Crash):
        s.run()
    s.run()
    [reply] = [x.v for x in client.read(_Raw, use)]
    assert reply["out"] == {"refused": "unavailable"} and fake.requests == []      # retrying off: the lost attempt was the one


def test_stop_only_through_the_management_end_then_every_end_back(fake):
    s, client, use, manage = system(fake)
    client.send(use, codec.encode({"p": "stop"}))
    s.run()
    assert "model" in s.executors and not s.state("model").stopping
    client.send(manage, codec.encode({"p": "stop"}))
    s.run()
    assert "model" not in s.executors and {use.dual, manage.dual} <= client.endpoints

