"""Resolving an uncertain effect (external-effects.md X4, C-a, C-c) on the programs alone: the
Agent's decision and its outbox, against a scripted Tool; the Tool's side, against a real ledger."""

from __future__ import annotations

import pytest
from entelia_agent import harness
from entelia_model.protocol import result
from entelia_std import effects
from entelia_std import protocol as P
from entelia_std.effects import Ledger

from inprocess import Bench
from test_agent import SB, WS, make, service

REQ = {"op": "resolve", "call_id": "call-1", "disposition": "not_happened", "by": "alice", "under": "principal",
       "evidence": "no such file"}


def rm_until_done(req: dict) -> dict:
    """Calls ``rm x`` whenever the user says ``rm``; answers once it has a result."""
    if req["messages"][-1]["role"] == "tool":
        return result("seen")
    return result(calls=[{"id": "x", "name": "sandbox__run", "input": {"argv": ["rm", "x"]}}]) \
        if req["messages"][-1].get("text") == "rm" else result("ok")


class Tool:
    """The Sandbox as scripted: each command uncertain, ``check`` as set, every resolution kept; a resolver end on
    asking (tool.md §2), served by the same script."""

    def __init__(self) -> None:
        self.runs, self.told, self.check = 0, [], {"allowed": True, "basis": "process_gone"}
        self.sim = None

    def __call__(self, req: dict):
        op = req["op"]
        if op == "run":
            self.runs += 1
            return P.uncertain(f"call-{self.runs}")
        if op == "resolver":
            return P.ok({"ep": P.ref(self.sim.give("sandbox"))})
        if op == "check_effect":
            return P.ok({**self.check, "at": 1})
        if op == "record_resolution":
            self.told.append(req["resolution"])
            return P.ok({"recorded": req["resolution"]["resolution_id"]})
        return self.sim.world.sandbox(req)


@pytest.fixture
def unsure():
    """An Agent with one uncertain call, ``call-1``, and its Tool."""
    tool, sim = Tool(), make(rm_until_done, ends={"workspace": WS, "sandbox": SB})
    tool.sim = sim
    sim.answer["sandbox"] = service(tool)
    say(sim, 1, "rm")
    [u] = sim.out(1)["ok"]["unknown"]
    assert u["call_id"] == "call-1" and u["what"]["op"] == "run" and u["what"]["request"] == {"op": "run", "argv": ["rm", "x"]}
    return sim, tool


def say(sim, key, text: str) -> None:
    sim.call(key, {"op": "message", "text": text})
    sim.settle()


def ask(sim, key, **other) -> dict | None:
    """The answer to a ``resolve`` (agent.md I.4.1: ``ok {resolved}`` once the Tool recorded it), or None yet."""
    sim.call(key, {**REQ, **other})
    sim.settle()
    return sim.out(key)


def test_the_agents_commit_decides_then_the_ledger_is_told_then_a_new_call_may_be_made(unsure):
    sim, tool = unsure
    say(sim, 2, "rm")
    assert tool.runs == 1  # blocked
    assert ask(sim, 3) == P.ok({"resolved": "call-1"})
    [r] = tool.told
    assert r["disposition"] == "not_happened" and r["by"] == "alice" and r["under"] == "principal" \
        and r["basis"] == "process_gone" and r["retry"] == "new_call_allowed" and r["evidence"] == "no such file"
    assert sim.s.unsettled == [] and sim.s.settled == ["call-1"] and tool.runs == 1  # nothing repeated by itself
    say(sim, 4, "rm")
    assert tool.runs == 2 and [u.call_id for u in sim.s.unsettled] == ["call-2"]  # a new call, a new id
    [note] = [e["text"] for e in sim.s.events if e.get("resolves") == "call-1"]
    assert "Statement by alice" in note and "not_happened" in note


def test_until_the_ledger_acknowledges_the_call_stays_blocked(unsure):
    """C-c: the decision is committed; the Tool does not answer the outbox yet, so the call stays blocked and the
    ``resolve`` is answered once it does."""
    sim, tool = unsure
    kept = tool.__call__
    sim.answer["sandbox"] = lambda req, force=False: kept(req) if force or req["op"] != "record_resolution" else None
    assert ask(sim, 3) is None
    say(sim, 4, "rm")
    assert tool.runs == 1 and sim.s.unsettled[0].decision is not None and tool.told == []
    sim.release()
    sim.settle()
    assert len(tool.told) == 1 and sim.s.unsettled == [] and sim.s.settled == ["call-1"]
    assert sim.out(3) == P.ok({"resolved": "call-1"})


@pytest.mark.parametrize("second", ["not_happened", "happened"])
def test_ef07_one_resolution_per_call(unsure, second):
    """EF-07: the same again and the opposite are refused; the first stands."""
    sim, tool = unsure
    assert "ok" in ask(sim, 3)
    assert ask(sim, 4, disposition=second) == P.refused("already_resolved")
    assert [r["disposition"] for r in tool.told] == ["not_happened"]


def test_a_refused_resolution_changes_nothing(unsure):
    """C-a: what the Tool does not allow is refused with its reason; the effect stays uncertain and
    may be asked again. A malformed one, or one for another call, asks no Tool."""
    sim, tool = unsure
    tool.check = {"allowed": False, "why": "may_still_complete"}
    assert ask(sim, 3) == P.refused("may_still_complete")
    [u] = sim.s.unsettled
    assert u.call_id == "call-1" and u.decision is None and u.resolving is None and sim.s.settled == [] and tool.told == []
    say(sim, 4, "rm")
    assert tool.runs == 1
    asked = len(sim.sent)
    assert ask(sim, 5, call_id="call-9") == P.refused("unknown_effect")
    assert ask(sim, 6, disposition="maybe") == P.refused("bad_request")
    assert ask(sim, 7, evidence="x" * 1025) == P.refused("bad_request")
    assert len([x for x in sim.sent[asked:] if x[0] == "sandbox"]) == 0
    tool.check = {"allowed": True, "basis": "deadline"}
    assert "ok" in ask(sim, 8)


def test_a_resolution_of_a_history_a_restore_removed_stands(unsure):
    """The ledger has a resolution this Agent's state does not: it stands, and the request is
    refused ``already_resolved``."""
    sim, tool = unsure
    earlier = {"resolution_id": "r0", "disposition": "happened", "by": "alice"}
    tool.check = {"allowed": False, "why": "already_resolved", "resolution": earlier}
    assert ask(sim, 3) == P.refused("already_resolved")
    assert sim.s.unsettled == [] and sim.s.settled == ["call-1"] and tool.told == []


def test_happened_is_a_statement_never_the_tools_answer(unsure):
    sim, tool = unsure
    tool.check = {"allowed": True, "basis": "statement", "result": {"ok": {"stdout": "gone"}}}
    before = [e for e in sim.s.events if e["kind"] == "result"]
    assert "ok" in ask(sim, 3, disposition="happened", note="seen in the log")
    assert [e for e in sim.s.events if e["kind"] == "result"] == before  # the call's own result is unchanged
    [note] = [e for e in sim.s.events if e.get("resolves")]
    assert note["kind"] == "user" and "Statement by alice" in note["text"] and "happened" in note["text"]
    assert "gone" not in note["text"]  # what the Tool once said is no answer of the call's
    assert before[-1]["content"] == {"uncertain": harness.UNCERTAIN_NOTE}
    assert tool.told[0]["note"] == "seen in the log" and tool.told[0]["basis"] == "statement"


def test_the_agents_worker_lost_after_every_commit(unsure):
    """Every commit built twice, and the Agent known only from its committed data after each: one
    resolution, told with one ``resolution_id``."""
    sim, tool = unsure
    sim.recover = sim.twice = True
    assert "ok" in ask(sim, 3)
    assert len({r["resolution_id"] for r in tool.told}) == 1 and sim.s.unsettled == []


def test_an_agent_closes_only_once_its_resolutions_are_told(unsure):
    sim, tool = unsure
    kept = tool.__call__
    sim.answer["sandbox"] = lambda req, force=False: kept(req) if force or req["op"] != "record_resolution" else None
    assert ask(sim, 3) is None
    sim.call(4, {"op": "close"})
    sim.settle()
    assert sim.out(4) is None
    sim.release()
    sim.settle()
    assert sim.out(3) == P.ok({"resolved": "call-1"}) and sim.out(4) is not None


# ---- the Tool's side --------------------------------------------------------------------------------------


def test_only_the_end_that_made_a_call_checks_or_resolves_it(effect_ledger, monkeypatch):
    """The Tool's operations, against the ledger: a resolution is recorded once per ``resolution_id``;
    another end of the same Tool gets ``unknown_call``; while the ledger is fenced, no answer."""
    from entelia_mcp import Mcp, McpState
    from entelia_std import effects_admin, runtime

    ledger = Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"])
    runtime.configure({**effect_ledger, "mcp_servers": {"tools": {"command": ["true"]}}})
    monkeypatch.setattr(Mcp, "invoke", lambda self, s, job: P.UNCERTAIN)
    monkeypatch.setattr(Mcp, "gone", lambda self, s, row: True)
    b = Bench(Mcp, lambda own: McpState(server="tools", ends="open"))   # every end may call: ``b`` has no call of its own
    [told] = b.ask("a", (1, {"op": "invoke", "operation": "t", "input": {}, "cred": "c"})).values()
    call_id = P.uncertain_call(told)
    check = {"op": "check_effect", "call_id": call_id, "disposition": "not_happened", "evidence": "looked"}
    assert b.ask("b", (1, check)) == {1: P.refused("unknown_call")}
    out = b.ask("a", (2, check))[2]
    # a gone process is a fence, never evidence: what decides is the caller's inspection while it holds (tool.md §5)
    assert out["ok"].pop("at") and out == P.ok({"allowed": True, "basis": "inspected", "fenced": "process_gone"})
    kept = {"resolution_id": "r1", "disposition": "not_happened", "by": "alice", "evidence": "looked"}
    record = {"op": "record_resolution", "call_id": call_id, "resolution": kept}
    assert b.ask("b", (2, record)) == {2: P.refused("unknown_call")} and ledger.row(call_id)["resolution"] is None
    effects_admin.fence(ledger, "op", "test")
    b.send("a", (3, record))
    with pytest.raises(effects.Unusable):
        b.s.run()
    assert b.me.read(P.Reply) == []
    effects_admin.unfence(ledger, "op")
    assert b.ask("a", (4, record)) == {3: P.ok({"recorded": "r1"}), 4: P.ok({"recorded": "r1"})}
    assert ledger.row(call_id)["resolution"]["resolution_id"] == "r1" and (1, "done") in b.kept()
    other = {**record, "resolution": {**kept, "resolution_id": "r2", "disposition": "happened"}}
    assert b.ask("a", (5, other)) == {5: P.refused("already_resolved")} and ledger.row(call_id)["resolution"] == kept
    db = effects.connect(effect_ledger["effect_ledger"])
    assert [k for (k,) in db.execute("SELECT kind FROM log WHERE call_id = ?", (call_id,))].count("resolved") == 1
