"""Model, Part I (docs/spec/executors/model.md; tool.md for settlement), from outside only.

Roles (contract_impls): ``use`` a calling end, ``manage`` the management end. The backend is a fake
OpenAI-compatible server the test scripts (``fakes/inference_fake.py``).
"""

from __future__ import annotations

import json
import time

import pytest

import contract_impls
from contract_forms import call_id, kind, ok, reason, refused, sizes
from fakes import inference_fake

IMPLS = contract_impls.of("model")
MSG = [{"role": "user", "text": "hi"}]


def _maker(impl, start):
    fake = inference_fake.serve()

    def go(script=None, **env):
        if script is not None:
            fake.script = script
        run = start(impl, model_url=fake.url, **env)
        run.fake = fake
        return run

    return go, fake


@pytest.fixture(params=IMPLS, ids=repr)
def make(request, system):
    go, fake = _maker(request.param, system)
    yield go
    fake.stop()


@pytest.fixture(params=IMPLS, ids=repr)
def make_composed(request, contract):
    """On a real Engine: a call in flight on a Worker while the client goes on (one process cannot show it)."""
    go, fake = _maker(request.param, contract)
    yield go
    fake.stop()


def infer(**kw) -> dict:
    return {"op": "infer", "messages": MSG, **kw}


# ---- §4 ok shapes ----------------------------------------------------------------------------------------------


def test_describe_shape(make):
    m = make()
    d = ok(m.ask(m.end("use"), {"op": "describe"}))
    assert {"model", "context_tokens", "output_tokens", "input_parts", "tools", "streaming", "options", "retry_s",
            "max_attempts", "budget", "spent", "fallback", "effects", "ops", "timed"} <= set(d), sorted(d)
    assert d["model"] == "fake" and "text" in d["input_parts"]
    assert d["retry_s"] == 2 and d["max_attempts"] == 16 and d["budget"] is None and d["fallback"] is False
    e = d["effects"]
    assert e["class"] == "read" and e["repeat_safe"] == ["infer"] and e["supersedable"] == [] and e["reconcile"] is False
    assert isinstance(d["ops"]["infer"]["revision"], str)
    assert {"retry_s", "adopt_ms"} <= set(d["timed"])
    sizes(d)                                                                     # tool.md §4.3 (C8)
    said = json.dumps(d)
    assert "127.0.0.1" not in said and "openai" not in said        # §1: no provider detail
    assert ok(m.ask(m.end("manage"), {"op": "describe"}))["model"] == "fake"   # describe through the management end


def test_infer_ok_shape(make):
    m = make([{"text": "hello there", "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}])
    out = ok(m.ask(m.end("use"), infer(system="be brief")))
    assert out["text"] == "hello there" and out["calls"] == [] and out["stop"] == "end"
    assert out["usage"]["input_tokens"] == 5 and out["usage"]["output_tokens"] == 2
    assert out["model"] == "fake"
    assert len(m.fake.requests) == 1
    assert "be brief" in json.dumps(m.fake.requests[0]) and "hi" in json.dumps(m.fake.requests[0])   # sent as given
    assert ok(m.ask(m.end("use"), {"op": "describe"}))["spent"]["tokens"] == 7     # §4.2: counted from answers


def test_tool_calls_and_tool_results(make):
    m = make([{"text": "", "calls": [{"id": "c1", "name": "lookup", "input": {"q": "x"}}]}, {"text": "done"}])
    tools = [{"name": "lookup", "description": "Looks up.", "input_schema": {"type": "object"}}]
    out = ok(m.ask(m.end("use"), infer(tools=tools)))
    assert out["calls"] == [{"id": "c1", "name": "lookup", "input": {"q": "x"}}] and out["stop"] == "tool"
    msgs = [*MSG, {"role": "assistant", "calls": out["calls"]},
            {"role": "tool", "id": "c1", "content": {"found": "nothing"}, "error": True}]
    assert ok(m.ask(m.end("use"), {"op": "infer", "messages": msgs, "tools": tools}))["text"] == "done"
    last = json.dumps(m.fake.requests[-1])
    assert "nothing" in last and "error" in last                               # §4.1: a tool result's error reaches it


# ---- §5 refusals -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("req,why", [
    ({"op": "infer", "messages": []}, "bad_request"),
    ({"op": "infer", "messages": "hi"}, "bad_request"),
    ({"op": "infer", "messages": MSG, "system": 3}, "bad_request"),
    ({"op": "infer", "messages": MSG, "tools": {}}, "bad_request"),
    ({"op": "infer", "messages": MSG, "wait_s": 0}, "bad_request"),
    ({"op": "infer", "messages": MSG, "wait_s": 99}, "bad_request"),             # beyond retry_s
    ({"op": "infer", "messages": [{"role": "bot", "text": "x"}]}, "bad_message"),
    ({"op": "infer", "messages": MSG, "tools": [{"description": "no name"}]}, "bad_tool"),
    ({"op": "infer", "messages": [{"role": "user", "parts": [{"type": "image", "data": "AAAA"}]}]}, "unsupported"),
    ({"op": "summon"}, "unknown_op"),
])
def test_request_refusals_send_nothing(make, req, why):
    m = make()
    out = m.ask(m.end("use"), req)
    assert reason(out) == why, out
    if why == "unsupported":
        assert "image" in json.dumps(out)                                         # refused by name, never dropped
    assert m.fake.requests == []


@pytest.mark.parametrize("answer,why", [
    ({"status": 400, "message": "This model's maximum context length is 8 tokens"}, "too_long"),
    ({"status": 401}, "unauthorized"),
    ({"status": 404}, "unknown_model"),
    ({"status": 418}, "rejected"),
])
def test_backend_rejections(make, answer, why):
    m = make([answer])
    out = m.ask(m.end("use"), infer())
    assert reason(out) == why, out
    if why == "rejected":
        assert "418" in json.dumps(out)                                           # `rejected: <status>`


def test_rate_limited_past_the_retry_bound(make):
    m = make([{"status": 429}], retry_s=2)
    out = m.ask(m.end("use"), infer(), timeout=150)
    assert reason(out) == "rate_limited", out
    assert len(m.fake.requests) >= 1


def test_read_class_unavailable_never_uncertain(make):
    m = make([{"status": 503}], retry_s=2)
    out = m.ask(m.end("use"), infer(), timeout=150)
    assert reason(out) == "unavailable", out


def test_max_attempts_bounds_the_attempts(make):
    m = make([{"status": 500}], retry_s=600, max_attempts=2)
    out = m.ask(m.end("use"), infer(), timeout=300)
    assert reason(out) == "unavailable", out                                    # §6: at the bound, a passed retry bound
    assert len(m.fake.requests) == 2


def test_budget_exhausted_sends_nothing(make):
    m = make([{"text": "a", "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}}],
             budget={"tokens": 5})
    ok(m.ask(m.end("use"), infer()))
    out = m.ask(m.end("use"), infer(system="again"))
    assert reason(out) == "budget_exhausted", out
    assert len(m.fake.requests) == 1
    d = ok(m.ask(m.end("use"), {"op": "describe"}))
    assert d["budget"] == {"tokens": 5} and d["spent"]["tokens"] == 10


def test_management_end_only_describes(make):
    m = make()
    assert reason(m.ask(m.end("manage"), infer())) == "not_permitted"
    assert reason(m.ask(m.end("manage"), {"op": "unsettled"})) == "not_permitted"
    assert m.fake.requests == []


# ---- §7 repeats ----------------------------------------------------------------------------------------------------


def test_repeat_and_conflict(make):
    m = make([{"text": "first"}, {"text": "second"}])
    use = m.end("use")
    first = m.ask(use, infer(), key=5)
    m.call(use, infer(), key=5)
    assert m.answer(use, 5, nth=2) == first and len(m.fake.requests) == 1     # nothing sent again
    assert reason(m.ask(use, infer(system="other"), key=5, nth=3)) == "conflict"


# ---- uncertain and settlement (§5, §6; tool.md §4.2) ---------------------------------------------------------------


def test_read_model_has_no_settlement(make):
    m = make()
    use = m.end("use")
    assert reason(m.ask(use, {"op": "check_effect", "call_id": "x", "disposition": "happened"})) == "unknown_call"
    assert reason(m.ask(use, {"op": "reconcile", "call_id": "x"})) == "unknown_op"


def test_uncertain_after_a_loss_in_a_non_read_class(make):
    m = make([{"status": 500}], model_effect="nonrepeatable", retry_s=2)
    use = m.end("use")
    assert ok(m.ask(use, {"op": "describe"}))["effects"]["repeat_safe"] == []
    out = m.ask(use, infer(), key=11, timeout=150)
    cid = call_id(out)                                                          # uncertain {call_id}
    assert len(m.fake.requests) == 1                                            # never attempted again after a loss
    listed = ok(m.ask(use, {"op": "unsettled"}))["calls"]
    assert [c["call_id"] for c in listed] == [cid] and listed[0]["op"] == "infer"
    seen = ok(m.ask(use, {"op": "check_effect", "call_id": cid, "disposition": "happened"}))
    assert seen["allowed"] is True and seen["basis"] == "statement"
    no = ok(m.ask(use, {"op": "check_effect", "call_id": cid, "disposition": "not_happened"}))
    assert no["allowed"] is False
    resolution = {"resolution_id": "r-1", "call_id": cid, "disposition": "happened", "by": "contract-test",
                  "at": int(time.time() * 1000), "basis": "statement", "retry": "none"}
    assert ok(m.ask(use, {"op": "record_resolution", "call_id": cid, "resolution": resolution})) == {"recorded": "r-1"}
    m.call(use, infer(), key=11)
    assert m.answer(use, 11, nth=2) == {"ok": {"resolved": "happened"}}        # tool.md §5
    assert ok(m.ask(use, {"op": "unsettled"}))["calls"] == []
    other = dict(resolution, resolution_id="r-2")
    assert reason(m.ask(use, {"op": "record_resolution", "call_id": cid, "resolution": other})) == "already_resolved"
    assert reason(m.ask(m.dup(use), {"op": "check_effect", "call_id": cid, "disposition": "happened"})) == "unknown_call"


# ---- §8 lifecycle: Stop, ending, late answers ----------------------------------------------------------------------


def test_stop_only_through_the_management_end(make):
    m = make([{"text": "x"}])
    use = m.end("use")
    m.send(use, {"p": "stop"})                                                  # read, no effect
    assert kind(m.ask(use, infer())) == "ok"
    m.send(m.end("manage"), {"p": "stop"})
    out = m.answered_or_returned(use, m.call(use, infer(system="after")))
    assert out is None or refused(out, "ending"), out
    m.wait_gone("model")
    assert len(m.fake.requests) == 1


def test_call_in_flight_is_answered_after_stop(make_composed):
    """§8: calls read before `Stop` are answered; a new one is `ending` (or returned once the Model ended)."""
    m = make_composed([{"hang": 2, "then": {"text": "late"}}])
    use = m.end("use")
    k = m.call(use, infer())
    from contract_harness import until
    until(lambda: m.fake.requests, 30, "the request reached the backend")
    m.send(m.end("manage"), {"p": "stop"})
    assert ok(m.answer(use, k))["text"] == "late"
    out = m.answered_or_returned(use, m.call(use, infer(system="new")))
    assert out is None or refused(out, "ending"), out
    m.wait_gone("model")
