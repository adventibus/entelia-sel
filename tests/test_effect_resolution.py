"""Resolving an uncertain effect (external-effects.md X4, C-a, C-c) on the programs alone: the
Agent's decision and its outbox, against a scripted Tool; the Tool's side, against a real ledger."""

from __future__ import annotations

import json

import pytest
from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_agent import harness
from entelia_model.protocol import result
from entelia_std import effects
from entelia_std import protocol as P
from entelia_std.effects import Ledger

from test_agent import make, service

REQ = {"op": "resolve", "call_id": "call-1", "disposition": "not_happened", "by": "alice", "under": "principal",
       "evidence": "no such file"}


def rm_until_done(req: dict) -> dict:
    """Calls ``rm x`` whenever the user says ``rm``; answers once it has a result."""
    if req["messages"][-1]["role"] == "tool":
        return result("seen")
    return result(calls=[{"id": "x", "name": "sandbox__run", "input": {"argv": ["rm", "x"]}}]) \
        if req["messages"][-1].get("text") == "rm" else result("ok")


class Tool:
    """The Sandbox as scripted: each command uncertain, ``check`` as set, every resolution kept."""

    def __init__(self) -> None:
        self.runs, self.told, self.check = 0, [], {"allowed": True, "basis": "process_gone"}

    def __call__(self, req: dict):
        if req["op"] == "run":
            self.runs += 1
            return P.uncertain(f"call-{self.runs}")
        if req["op"] == "check_effect":
            return P.ok({**self.check, "at": 1})
        self.told.append(req["resolution"])
        return P.ok({"recorded": req["resolution"]["resolution_id"]})


@pytest.fixture
def unsure():
    """An Agent with one uncertain call, ``call-1``, and its Tool."""
    tool, sim = Tool(), make(rm_until_done)
    sim.answer["sandbox"] = service(tool)
    sim.settle()
    say(sim, 1, "rm")
    assert sim.replies[-1]["out"]["ok"]["uncertain"] == [{"tool": "sandbox", "req": {"argv": ["rm", "x"], "op": "run"},
                                                          "call_id": "call-1"}]
    return sim, tool


def say(sim, key, text: str) -> None:
    sim.user(key, {"op": "message", "text": text})
    sim.settle()


def ask(sim, key, **other) -> dict:
    sim.user(key, {**REQ, **other})
    sim.settle()
    return next(r["out"] for r in reversed(sim.replies) if r["key"] == key)


def test_the_agents_commit_decides_then_the_ledger_is_told_then_a_new_call_may_be_made(unsure):
    sim, tool = unsure
    say(sim, 2, "rm")
    assert tool.runs == 1  # blocked
    out = ask(sim, 3)
    r = out["ok"]["resolution"]
    assert r["disposition"] == "not_happened" and r["by"] == "alice" and r["under"] == "principal" \
        and r["basis"] == "process_gone" and r["retry"] == "new_call_allowed" and r["evidence"] == "no such file"
    assert tool.told == [r] and sim.s.uncertain == [] and tool.runs == 1  # nothing repeated by itself
    say(sim, 4, "rm")
    assert tool.runs == 2 and [u["call_id"] for u in sim.s.uncertain] == ["call-2"]  # a new call, a new id
    [note] = [e["text"] for e in sim.s.events if e.get("resolves") == "call-1"]
    assert "Statement by alice" in note and "did not happen" in note


def test_until_the_ledger_acknowledges_the_call_stays_blocked(unsure):
    """C-c: the decision is committed and answered; the Tool does not answer the outbox yet."""
    sim, tool = unsure
    kept = tool.__call__
    sim.answer["sandbox"] = lambda req, force=False: kept(req) if force or req["op"] != "record_resolution" else None
    assert "ok" in ask(sim, 3)
    say(sim, 4, "rm")
    assert tool.runs == 1 and sim.s.resolutions[0]["st"] == "recording" and tool.told == []
    sim.release()
    sim.settle()
    assert len(tool.told) == 1 and sim.s.uncertain == [] and sim.s.resolutions[0]["st"] == "acked"


@pytest.mark.parametrize("second", ["not_happened", "happened"])
def test_ef07_one_resolution_per_call(unsure, second):
    """EF-07: the same again and the opposite are refused; the first stands."""
    sim, tool = unsure
    assert "ok" in ask(sim, 3)
    assert ask(sim, 4, disposition=second) == P.refused("already_resolved")
    assert len(tool.told) == 1 and sim.s.resolutions[0]["resolution"]["disposition"] == "not_happened"


def test_a_refused_resolution_changes_nothing(unsure):
    """C-a: what the Tool does not allow is refused with its reason; the effect stays uncertain and
    may be asked again. A malformed one, or one for another call, asks no Tool."""
    sim, tool = unsure
    tool.check = {"allowed": False, "why": "may_still_complete"}
    assert ask(sim, 3) == P.refused("may_still_complete")
    assert [u["call_id"] for u in sim.s.uncertain] == ["call-1"] and sim.s.resolutions == [] and tool.told == []
    say(sim, 4, "rm")
    assert tool.runs == 1
    asked = len(sim.sent)
    assert ask(sim, 5, call_id="call-9") == P.refused("unknown_effect")
    assert ask(sim, 6, disposition="maybe") == P.refused("bad_request")
    assert ask(sim, 7, evidence="x" * 1025) == P.refused("bad_request")
    assert len(sim.sent) == asked
    tool.check = {"allowed": True, "basis": "deadline"}
    assert "ok" in ask(sim, 8)


def test_a_resolution_of_a_history_a_restore_removed_stands(unsure):
    """The ledger has a resolution this Agent's state does not: it is adopted, and the request is
    refused ``already_resolved``."""
    sim, tool = unsure
    earlier = {"resolution_id": "r0", "disposition": "happened", "by": "alice"}
    tool.check = {"allowed": False, "why": "already_resolved", "resolution": earlier}
    assert ask(sim, 3) == P.refused("already_resolved")
    assert sim.s.uncertain == [] and sim.s.resolutions[0]["resolution"] == earlier and tool.told == []


def test_happened_is_a_statement_never_the_tools_answer(unsure):
    sim, tool = unsure
    tool.check = {"allowed": True, "basis": "statement", "result": {"ok": {"stdout": "gone"}}}
    before = [e for e in sim.s.events if e["kind"] == "result"]
    assert "ok" in ask(sim, 3, disposition="happened", note="seen in the log")
    assert [e for e in sim.s.events if e["kind"] == "result"] == before  # the call's own result is unchanged
    [note] = [e for e in sim.s.events if e.get("resolves")]
    assert note["kind"] == "user" and "it happened" in note["text"] and "gone" in note["text"] and "seen in the log" in note["text"]
    assert before[-1]["content"] == {"uncertain": harness.UNCERTAIN_NOTE}


def test_the_models_note_has_plain_numbers(unsure):
    sim, tool = unsure
    sim.s.uncertain[0]["req"] = {"op": "run", "factor": {"$number": "0.50"}}
    tool.check = {"allowed": True, "basis": "statement", "result": {"ok": {"scaled": {"$number": "1e400"}}}}
    assert "ok" in ask(sim, 3, disposition="happened")
    [note] = [e["text"] for e in sim.s.events if e.get("resolves")]
    assert '"factor": 0.50' in note and '{"ok": {"scaled": 1e400}}' in note and "$number" not in note


def test_the_agents_worker_lost_after_every_commit(unsure):
    """Every commit built twice, and the Agent known only from its committed data after each: one
    resolution, told with one ``resolution_id``."""
    sim, tool = unsure
    sim.recover = sim.twice = True
    assert "ok" in ask(sim, 3)
    assert len({r["resolution_id"] for r in tool.told}) == 1 and sim.s.uncertain == []


def test_an_agent_closes_only_once_its_resolutions_are_told(unsure):
    sim, tool = unsure
    kept = tool.__call__
    sim.answer["sandbox"] = lambda req, force=False: kept(req) if force or req["op"] != "record_resolution" else None
    assert "ok" in ask(sim, 3)
    sim.user(4, {"op": "close"})
    sim.settle()
    assert not any(r["key"] == 4 for r in sim.replies)
    sim.release()
    sim.settle()
    assert any(r["key"] == 4 for r in sim.replies)


# ---- the Tool's side --------------------------------------------------------------------------------------


A, B, WS = (Endpoint(Init(i), "+") for i in range(3))


def test_only_the_end_that_made_a_call_checks_or_resolves_it(effect_ledger, monkeypatch):
    """The Tool's operations, against the ledger: a resolution is recorded once per ``resolution_id``;
    another end of the same Tool gets ``unknown_call``; while the ledger is fenced, no answer."""
    from entelia_sandbox import Sandbox, SandboxState
    from entelia_std import effects_admin, runtime

    ledger = Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"])
    sb = Sandbox()
    monkeypatch.setattr(Sandbox, "gone", lambda self, s, row: True)
    s = SandboxState(ws=WS, runtime={"id": "sbx-1", "status": "bound"},
                     work=[{"via": A.to_json(), "key": 1, "req": {"op": "run", "argv": ["true"]}, "status": "ready", "attached": {}}])

    def step(s, x=5, **calls):
        chans = {{"a": A, "b": B}[n]: P.Call(*c).payload() for n, c in calls.items()}
        c = translate(sb, View(sb.typed_state(s), {e: chans.get(e, Payload([])) for e in (A, B, WS)}), x=x, n=1, trace=True)
        outs = [P.Reply.from_bytes(m).out for st in c.steps if type(st).__name__ == "Write" for m, _ in st.value.items()]
        return c.states[-1], outs

    s, _ = step(s)  # the intent
    s, [told] = step(s)  # read without its right (no activation here): uncertain, never started
    call_id = P.uncertain_call(told)
    row = ledger.row(call_id)
    assert row["never_started"] and row["results"][-1][0] == "uncertain"
    def asked(s, **call):
        s, outs = step(s, **call)  # its intent first (T2), with no answer yet
        assert outs == [] and s.record[-1]["st"] == "intent" and s.record[-1]["x"] is None
        return step(s)

    check = {"op": "check_effect", "call_id": call_id, "disposition": "not_happened", "evidence": None}
    s, [out] = asked(s, b=(1, check))
    assert out == P.refused("unknown_call")
    s, [out] = asked(s, a=(2, check))
    assert out["ok"].pop("at") and out == P.ok({"allowed": True, "basis": "never_started"})
    kept = {"resolution_id": "r1", "disposition": "not_happened", "by": "alice"}
    record = {"op": "record_resolution", "call_id": call_id, "resolution": kept}
    s, [out] = asked(s, b=(2, record))
    assert out == P.refused("unknown_call") and ledger.row(call_id)["resolution"] is None
    effects_admin.fence(ledger, "op", "test")
    with pytest.raises(effects.Unusable):
        asked(s, a=(3, record))
    effects_admin.unfence(ledger, "op")
    lost = s
    for before in (s, lost):  # delivered, and delivered again by a Worker that lost the first commit
        s, [out] = asked(before, a=(3, record))
        assert out == P.ok({"recorded": "r1"})
    s, [out] = asked(s, a=(4, {**record, "resolution": {**kept, "resolution_id": "r2", "disposition": "happened"}}))
    assert out == P.refused("already_resolved") and ledger.row(call_id)["resolution"] == kept
    db = effects.connect(effect_ledger["effect_ledger"])
    assert [k for (k,) in db.execute("SELECT kind FROM log WHERE call_id = ?", (call_id,))].count("resolved") == 1
    assert json.loads(json.dumps(kept)) == kept and runtime.config()["effect_ledger"]
