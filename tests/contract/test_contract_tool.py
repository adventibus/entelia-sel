"""Tool, Part I (docs/spec/executors/tool.md), from outside only: the call contract, the settlement contract, ends and
ending, for any executor that implements a Tool with the roles of contract_impls (``use``, ``manage``).

The quick tier runs each implementation in one process; the last test composes the General Agent with a Tool it
knows nothing of, bound as a session target's ``tools.<name>`` (agent.md I.4.7), and lets its Model call it.
"""

from __future__ import annotations

import time

import pytest

import contract_impls
from contract_forms import call_id, kind, ok, reason, refused, sizes
from contract_harness import Impl, until

IMPLS = contract_impls.of("tool")


@pytest.fixture(params=IMPLS, ids=repr)
def tool(request, quick, tmp_path):
    run = quick(request.param, store=str(tmp_path / "store"), deadline_ms=300)
    return run


def uncertain_call(t, op: str, req: dict, key=None) -> str:
    """A call whose outcome the Tool cannot know: the implementation's own backend fault."""
    if t.impl.faults is None:
        pytest.skip(f"{t.impl.name} offers no backend fault")
    t.impl.faults(t.env, op, "after")
    return call_id(t.ask(t.end("use"), req, key=key))


def resolution(cid: str, disposition: str, rid: str = "r1", **more) -> dict:
    return {"resolution_id": rid, "call_id": cid, "disposition": disposition, "by": "tester", "at": int(time.time() * 1000),
            "basis": more.pop("basis", "statement"), "retry": more.pop("retry", "none"), **more}


# ---- §4.3 describe, §4.1 the call contract, §7 repeats --------------------------------------------------------------


def test_describe_effects_and_revisions(tool):
    d = ok(tool.ask(tool.end("use"), {"op": "describe"}))
    e = d["effects"]
    assert {"class", "repeat_safe", "effect_free", "supersedable", "fences", "reconcile", "unresolved_limit",
            "retain_results"} <= set(e)
    assert e["class"] in ("read", "idempotent", "deduplicated", "nonrepeatable") and e["unresolved_limit"] == 64
    assert set(e["effect_free"]) <= set(e["repeat_safe"]) or e["class"] == "read"
    assert all(isinstance(o["revision"], str) and o["revision"] for o in d["ops"].values())
    assert isinstance(d["timed"], dict) and all(v is None or isinstance(v, int) for v in d["timed"].values())
    sizes(d)                                                                    # C8


def test_a_request_within_request_bytes_is_never_too_large(tool):
    """§4.3, §5 (C8): ``too_large`` is the fixed limit ``describe.sizes`` publishes."""
    use = tool.end("use")
    most = sizes(ok(tool.ask(use, {"op": "describe"})))["request_bytes"]
    assert refused(tool.ask(use, {"op": "put", "name": "big", "value": "v" * (most + 1)}), "too_large")
    assert not refused(tool.ask(use, {"op": "get", "name": "n" * min(200, most // 2)}), "too_large")


def test_outcomes_repeat_conflict_release(tool):
    use = tool.end("use")
    assert kind(tool.ask(use, {"op": "put", "name": "a", "value": "x"}, key="k1")) == "ok"
    assert ok(tool.ask(use, {"op": "get", "name": "a"}))["value"] == "x"
    assert kind(tool.ask(use, {"op": "get", "name": "nothing"})) == "refused"      # nothing changed outside
    again = tool.ask(use, {"op": "put", "name": "a", "value": "x"}, key="k1", nth=2)  # the recorded answer
    assert again == tool.replies(use, "k1")[0]["out"]
    assert refused(tool.ask(use, {"op": "put", "name": "a", "value": "y"}, key="k1", nth=3), "conflict")
    assert refused(tool.ask(use, {"op": "nope"}), "unknown_op")
    assert refused(tool.ask(use, {"op": "put", "name": "a"}), "bad_request")
    tool.send(use, {"p": "release", "below": 50})
    assert refused(tool.ask(use, {"op": "get", "name": "a"}, key=40), "released")


# ---- §4.2, §5, §6 settlement ---------------------------------------------------------------------------------------


def test_uncertain_is_settled_through_the_calling_end(tool):
    use = tool.end("use")
    put = {"op": "put", "name": "u", "value": "1"}
    cid = uncertain_call(tool, "put", put)
    assert [c["call_id"] for c in ok(tool.ask(use, {"op": "unsettled"}))["calls"]] == [cid]
    early = ok(tool.ask(use, {"op": "check_effect", "call_id": cid, "disposition": "not_happened"}))
    assert early["allowed"] is False and early["why"] in ("may_still_complete", "evidence_required", "contradicted")
    stated = ok(tool.ask(use, {"op": "check_effect", "call_id": cid, "disposition": "happened"}))
    assert stated["basis"] == "statement"
    assert ("result" in stated) != (stated.get("kept") is False), stated       # C4: a kept result, or `kept: false`
    assert refused(tool.ask(use, {"op": "check_effect", "call_id": cid, "disposition": "superseded"}), "bad_request")
    assert refused(tool.ask(use, {"op": "check_effect", "call_id": "nobody", "disposition": "happened"}), "unknown_call")
    r = resolution(cid, "happened")
    assert ok(tool.ask(use, {"op": "record_resolution", "call_id": cid, "resolution": r})) == {"recorded": "r1"}
    assert ok(tool.ask(use, {"op": "record_resolution", "call_id": cid, "resolution": r})) == {"recorded": "r1"}
    other = resolution(cid, "happened", rid="r2")
    assert reason(tool.ask(use, {"op": "record_resolution", "call_id": cid, "resolution": other})) == "already_resolved"
    k = tool.call(use, put)                                                     # a new key: a new call
    assert kind(tool.answer(use, k)) == "ok"
    assert ok(tool.ask(use, {"op": "unsettled"}))["calls"] == []


def test_an_uncertain_read_is_settled_on_no_effect(tool):
    """§6, §9 (C2): an effect-free operation of a nonrepeatable Tool may be ``uncertain``; it closes ``not_happened``
    on basis ``no_effect``, and the call asked again under its key gets that decision."""
    use = tool.end("use")
    d = ok(tool.ask(use, {"op": "describe"}))["effects"]
    if d["class"] != "nonrepeatable" or "get" not in d["effect_free"]:
        pytest.skip("no effect-free operation under nonrepeatable")
    get, k = {"op": "get", "name": "r"}, "the-read"
    cid = uncertain_call(tool, "get", get, key=k)
    said = ok(tool.ask(use, {"op": "check_effect", "call_id": cid, "disposition": "not_happened"}))
    assert said["allowed"] is True and said["basis"] == "no_effect", said
    r = resolution(cid, "not_happened", basis="no_effect", retry="new_call_allowed")
    assert ok(tool.ask(use, {"op": "record_resolution", "call_id": cid, "resolution": r})) == {"recorded": "r1"}
    assert reason(tool.ask(use, get, key=k, nth=2)) == "resolved"
    assert ok(tool.ask(use, {"op": "unsettled"}))["calls"] == []


def test_resolved_call_asked_again_under_its_key(tool):
    use = tool.end("use")
    put = {"op": "delete", "name": "gone"}
    k = "the-delete"
    cid = uncertain_call(tool, "delete", put, key=k)
    tool.ask(use, {"op": "record_resolution", "call_id": cid, "resolution": resolution(cid, "happened")})
    assert ok(tool.ask(use, put, key=k, nth=2)) == {"resolved": "happened"}


def test_resolver_carries_only_its_rights_and_calls(tool):
    use = tool.end("use")
    cid = uncertain_call(tool, "put", {"op": "put", "name": "r", "value": "1"})
    ep = ok(tool.ask(use, {"op": "resolver", "calls": [cid], "rights": ["check"]}))["ep"]
    assert refused(tool.ask(use, {"op": "resolver", "calls": [cid], "rights": ["check"]}), "already_given")
    assert ok(tool.ask(ep, {"op": "check_effect", "call_id": cid, "disposition": "happened"}))["allowed"] is True
    assert refused(tool.ask(ep, {"op": "record_resolution", "call_id": cid, "resolution": resolution(cid, "happened")}),
                   "not_permitted")
    assert refused(tool.ask(ep, {"op": "put", "name": "x", "value": "y"}), "not_permitted")
    assert refused(tool.ask(ep, {"op": "resolver", "calls": [cid], "rights": ["check", "settle"]}), "not_permitted")
    assert refused(tool.ask(ep, {"op": "check_effect", "call_id": "other", "disposition": "happened"}), "unknown_call")
    assert [c["call_id"] for c in ok(tool.ask(ep, {"op": "unsettled"}))["calls"]] == [cid]
    tool.ask(use, {"op": "record_resolution", "call_id": cid, "resolution": resolution(cid, "happened")})
    # §2: once every call it names is settled, the resolver goes back by itself: the holder now has both ends
    dual = {"chan": ep["chan"], "sign": "-" if ep["sign"] == "+" else "+"}
    until(lambda: tool.client_state() and any(e.to_json() == dual for e in tool.client.endpoints), 5, "resolver back")


def test_reconcile_when_offered(tool):
    use = tool.end("use")
    if not ok(tool.ask(use, {"op": "describe"}))["effects"]["reconcile"]:
        pytest.skip("no reconcile")
    cid = uncertain_call(tool, "put", {"op": "put", "name": "c", "value": "1"})
    assert ok(tool.ask(use, {"op": "reconcile", "call_id": cid}))["disposition"] == "happened"   # the fault: after
    assert ok(tool.ask(use, {"op": "unsettled"}))["calls"] == []


def test_a_duplicate_cannot_settle_the_original_calls(tool):
    """§3: a duplicate of a calling end is another end. (The quick tier cannot duplicate, so a narrowed end, which the
    Tool made, stands for another end here.)"""
    use = tool.end("use")
    cid = uncertain_call(tool, "put", {"op": "put", "name": "d", "value": "1"})
    other = ok(tool.ask(use, {"op": "narrow", "ops": ["get", "check_effect"]}))["ep"]
    assert refused(tool.ask(other, {"op": "check_effect", "call_id": cid, "disposition": "happened"}), "unknown_call")


# ---- ends: a narrowed end -----------------------------------------------------------------------------------------


def test_narrowed_end_carries_only_what_it_was_given(tool):
    use = tool.end("use")
    tool.ask(use, {"op": "put", "name": "n", "value": "v"})
    ro = ok(tool.ask(use, {"op": "narrow", "ops": ["get", "list"]}))["ep"]
    assert ok(tool.ask(ro, {"op": "get", "name": "n"}))["value"] == "v"
    assert refused(tool.ask(ro, {"op": "put", "name": "n", "value": "w"}), "not_permitted")
    assert refused(tool.ask(ro, {"op": "narrow", "ops": ["put"]}), "not_permitted")
    assert ok(tool.ask(use, {"op": "get", "name": "n"}))["value"] == "v"


# ---- §8 ending -----------------------------------------------------------------------------------------------------


def test_stop_ends_only_from_the_creator_and_after_settlement(tool):
    use = tool.end("use")
    tool.send(use, {"p": "stop"})                                               # read, no effect
    assert kind(tool.ask(use, {"op": "get", "name": "x"})) == "refused"
    cid = uncertain_call(tool, "put", {"op": "put", "name": "s", "value": "1"})
    tool.send(tool.end("manage"), {"p": "stop"})
    out = tool.answered_or_returned(use, tool.call(use, {"op": "put", "name": "t", "value": "2"}))
    assert out is None or refused(out, "ending"), out
    assert tool.executor_alive("notes")                                         # §8: an unsettled call is kept
    tool.ask(use, {"op": "record_resolution", "call_id": cid, "resolution": resolution(cid, "happened")})
    tool.wait_gone("notes")


# ---- composed: the General Agent calls this Tool through a session binding, unchanged -------------------------------


NOTES_TOOLS = [{"name": "notes_put", "description": "Store a note.", "operation": "put", "answer": "result",
                "input_schema": {"type": "object", "properties": {"name": {"type": "string"},
                                                                  "value": {"type": "string"}},
                                 "required": ["name", "value"]}}]


def _agent_with(tool_impl: Impl, model_url: str):
    def build(ends, env):
        made = tool_impl.build(ends, env)                       # the Tool and its roles, unchanged
        agent_model, _ = ends.link("agent", "model")
        agent_notes, _ = ends.link("agent", "notes")
        made["model"] = ("std.model", {"target": {"driver": "openai-compatible", "endpoint": model_url},
                                       "model": "fake", "effect": "read", "retry_s": 2, "max_attempts": 4,
                                       "budget": None, "manage": ends.to("model", "model_manage")})
        made["agent"] = ("std.agent", {"owner": ends.to("agent", "owner"), "bindings": {"model": agent_model},
                                       "tools": {"notes": agent_notes},                        # session-target/v1
                                       "descs": {"notes": {"offer": {"tools": NOTES_TOOLS}}}})
        return made
    return Impl(f"agent+{tool_impl.name}", ["entelia/agent", "entelia/model", "entelia/core"], build,
                lambda env: {"model_endpoints": [model_url], "model_timeout_s": 5})


@pytest.mark.parametrize("tool_impl", IMPLS, ids=repr)
def test_general_agent_calls_the_tool_through_a_session_binding(contract, tool_impl):
    from fakes import inference_fake
    fake = inference_fake.serve()
    try:
        # agent.md I.4.5/I.4.7: the Tool's published describe.offer, registered under its role's name
        fake.script = [{"text": "", "calls": [{"id": "t1", "name": "notes__notes_put",
                                               "input": {"name": "plan", "value": "ship it"}}]},
                       {"text": "stored"}]
        run = contract(_agent_with(tool_impl, fake.url))
        run.start_worker("tool", tool_impl.packages)           # its own Worker: its package names no SEL runtime
        out = ok(run.ask(run.end("owner"), {"op": "task", "text": "Store the plan."}, timeout=120))
        assert out["status"] == "completed" and out["text"] == "stored", out
        assert not out.get("unknown")
        shown = [t["function"]["name"] for t in fake.requests[0].get("tools", [])]
        assert "notes__notes_put" in shown, fake.requests[0]
        tool_turn = fake.requests[1]["messages"]
        assert any(m.get("role") == "tool" and "version" in str(m.get("content")) for m in tool_turn), tool_turn
        # the Tool's own answer, seen from outside: the note is there
        assert ok(run.ask(run.end("use"), {"op": "get", "name": "plan"}))["value"] == "ship it"
    finally:
        fake.stop()
