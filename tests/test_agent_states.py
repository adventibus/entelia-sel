"""The General Agent's states one by one (agent.md Part II, README §8a): one logical step per activation.

Each test drives the program through real SDK commits (``test_agent.Sim``) and checks, commit by commit, what a state
may do: a selector starts no request; a specialised state sends only the requests it owns (invariant 25) and enters its
selector; progress and question waits end on their committed deadlines; no duty is dropped without an heir (invariant
24, T13a); the Agent makes, binds and disposes of its own Sandbox through ``provider:sandbox``; and recovery after each
commit changes nothing."""

from __future__ import annotations

from typing import Any, Callable

from entelia_agent import Phase
from entelia_agent import agent as agent_module
from entelia_agent.state import DUTIES, OWNER, SELECTORS, TIMING
from entelia_model.protocol import result
from entelia_std import protocol as P
from test_agent import AUTH, MCP, SB, WS, Sim, World, calling, helpers, make, said, service

SPECIALISED = tuple(p for p in Phase if p not in SELECTORS and p not in (Phase.HANDOVER, Phase.ENDED))


def traced(sim: Sim, limit: int = 300) -> list[tuple[Phase, list[str], Phase]]:
    """Commits until the Agent rests: ``(phase before, purposes of the requests it started, phase after)``."""
    log = []
    for _ in range(limit):
        phase, before = sim.s.phase, set(sim.s.pending)
        if sim.step().kind != "step":
            return log
        log.append((phase, [sim.s.pending[k].purpose for k in sorted(set(sim.s.pending) - before)], sim.s.phase))
    raise AssertionError("no rest")


def owner_ok(sim: Sim, log: list) -> None:
    for phase, started, after in log:
        if phase in SELECTORS:
            assert started == [], (phase, started)                  # a selector starts no request
        for purpose in started:                                     # invariant 25: only the owning state sends it
            assert purpose in ("prov", "ws_narrow") or OWNER[purpose] is phase, (phase, purpose)
        if phase in SPECIALISED:                                    # one step, then back to a selector (or ending)
            assert after in (*SELECTORS, Phase.HANDOVER) or after is phase and not started, (phase, after)


def coding_world(script: Callable[[dict], dict], **kw: Any) -> tuple[World, Sim]:
    world = World(script)
    sim = make(script, world, ends={"workspace": WS, "sandbox": SB}, **kw)
    return world, sim


# ---- selectors and ownership --------------------------------------------------------------------------------------


def test_a_turn_with_a_tool_call_goes_one_step_per_activation_and_selectors_send_nothing():
    _, sim = coding_world(calling(("sandbox__run", {"argv": ["wc", "-l", "a"]})))
    sim.call(1, {"op": "message", "text": "count"})
    log = traced(sim)
    owner_ok(sim, log)
    seen = {p for p, _, _ in log}
    assert {Phase.IDLE, Phase.TAKE_JOB, Phase.PREPARE, Phase.DISCOVER, Phase.LOAD_TOOLS, Phase.INFER, Phase.ACT,
            Phase.INVOKE_TOOLS, Phase.ANSWER} <= seen, seen
    assert said(sim, 1)["text"] == "done" and sim.s.phase is Phase.IDLE
    # the turn's call went out from INVOKE_TOOLS, its inference from INFER, each in its own commit
    assert [(p, s) for p, s, _ in log if s] == [(p, s) for p, s, _ in log if s and p in SPECIALISED]


def test_independent_sources_are_asked_together_by_their_own_states():
    _, sim = coding_world(lambda req: result("hi"))
    sim.call(1, {"op": "message", "text": "hi"})
    log = traced(sim)
    owner_ok(sim, log)
    tools = [s for p, s, _ in log if p is Phase.LOAD_TOOLS and s]
    assert tools and sorted(tools[0]) == ["describe", "describe", "describe"], tools   # model, workspace, sandbox at once
    assert any(p is Phase.LOAD_INSTRUCTIONS and s == ["project"] for p, s, _ in log)
    assert any(p is Phase.DISCOVER_SKILLS and s == ["skill_locate"] for p, s, _ in log)


def test_close_goes_through_the_duty_states_and_handover_then_ends():
    _, sim = coding_world(calling(("sandbox__start", {"argv": ["sleep", "9"]})))
    sim.call(1, {"op": "message", "text": "start"})
    sim.settle()
    sim.call(2, {"op": "close"})
    log = traced(sim)
    owner_ok(sim, log)
    phases = [p for p, _, _ in log]
    assert Phase.CANCEL_WORK in phases and Phase.HANDOVER in phases and sim.s.phase is Phase.ENDED
    assert ("sandbox", {"op": "cancel", "run": "r1"}) in sim.sent                  # CANCEL_WORK's stop operation
    assert all(p in (*SELECTORS, *DUTIES, Phase.TAKE_JOB, Phase.HANDOVER, Phase.ENDED, Phase.ANSWER)
               for p in phases[phases.index(Phase.CLOSING):]), phases


def test_a_tasks_answer_event_is_archived_after_the_last_answer_and_the_agent_ends():
    """CLOSING row 6a: a ``task``'s answer event is told with its last answer (B3); ARCHIVE writes it, then the exit."""
    world = World(calling())
    sim = make(world.script, world)
    sim.call(1, {"op": "task", "text": "go"})
    log = traced(sim)
    owner_ok(sim, log)
    assert said(sim, 1)["status"] == "completed" and sim.s.phase is Phase.ENDED
    last = next(i for i, (p, _, _) in enumerate(log) if p is Phase.HANDOVER)
    assert Phase.ARCHIVE in [p for p, _, _ in log[last:]]                       # after the last answer
    written = [r["path"] for _, r in sim.sent if r.get("op") == "write" and r.get("exclusive")]
    assert len(written) == len(set(written)) == 2                               # the user event, the answer: each once


# ---- wait policies (II.5.0) ---------------------------------------------------------------------------------------


def test_the_wait_policies_are_committed_settings_with_the_ten_minute_and_one_hour_defaults():
    _, sim = coding_world(lambda req: result("hi"))
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    assert sim.s.timing == TIMING
    assert (TIMING["call_wait_ms"], TIMING["question_wait_ms"], TIMING["helper_wait_ms"]) == (600_000, 600_000, 3_600_000)


def test_an_inference_past_its_deadline_fails_the_turn_and_a_late_answer_is_dropped(monkeypatch):
    clock = [10_000_000]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    world = World(lambda req: result("late"), held=("model",))
    sim = make(world.script, world, ends={})
    world.held.discard("model")
    sim.answer["model"] = service(lambda req: world.model(req) if req["op"] == "describe" else None)
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    [(k, p)] = [(k, p) for k, p in sim.s.pending.items() if p.purpose == "infer"]
    assert p.due == clock[0] + 600_000      # committed; the rest wakes a tick later at most (README §8a), so the answer,
    assert sim.rests[-1].after_ms == TIMING["tick_ms"]     # or any input, waits no longer than that
    clock[0] += TIMING["tick_ms"]
    n = len(sim.commits)
    assert sim.step().kind == "later" and len(sim.commits) == n     # woken by its time alone, not due yet: rests again
    clock[0] += 600_000 - TIMING["tick_ms"]
    sim.settle()                            # nothing arrives: the deadline is acted on by its own wake
    out = said(sim, 1)
    assert out["status"] == "failed" and out["reason"] == "no_answer" and sim.s.inference is None
    sim.release()                                                   # the answer comes after all: not current
    sim.settle()
    assert [r["key"] for r in sim.replies if r["to"] == "user"] == [1] and sim.s.phase is Phase.IDLE


def test_a_sent_tool_call_past_its_deadline_goes_late_and_its_answer_is_recorded_late(monkeypatch):
    clock = [10_000_000]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    world, sim = coding_world(calling(("sandbox__run", {"argv": ["sleep", "1"]})))
    sim.answer["sandbox"] = service(lambda req: None if req["op"] == "run" else world.sandbox(req))
    sim.call(1, {"op": "message", "text": "run"})
    sim.settle()
    [w] = sim.s.work.values()
    assert w.status == "SENT" and sim.s.phase is Phase.ACT
    clock[0] += 600_000
    sim.settle()
    assert said(sim, 1)["text"] == "done"                           # the turn went on without it
    [w] = sim.s.work.values()
    assert w.status == "LATE"
    shown = [e["content"] for e in sim.s.events if e["kind"] == "result"]
    assert shown[0] == P.refused("no_answer: outcome unknown")
    sim.release()
    sim.settle()
    assert sim.s.work == {} and sim.s.events[-1]["kind"] == "result" and sim.s.events[-1].get("late") is True


def test_an_approval_question_past_its_deadline_is_withdrawn_and_taken_as_a_denial(monkeypatch):
    clock = [10_000_000]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    world = World(calling(("sandbox__run", {"argv": ["ls"]})))
    sim = make(world.script, world, ends={"workspace": WS, "sandbox": SB, "interaction": AUTH}, approval=["sandbox__run"])
    sim.answer["interaction"] = service(lambda req: None if req["op"] == "ask" else P.ok({}))
    sim.call(1, {"op": "message", "text": "run"})
    sim.settle()
    [k] = [k for k, p in sim.s.pending.items() if p.purpose == "approve"]
    clock[0] += 600_000
    sim.settle()
    assert ("interaction", {"op": "withdraw", "key": k}) in sim.sent or k in sim.s.sent_withdrawals
    assert P.refused("not_approved: no answer") in [e["content"] for e in sim.s.events if e["kind"] == "result"]
    assert "run" not in sim.ops("sandbox")


# ---- invariant 24 (T13a): no duty dropped without an heir ---------------------------------------------------------


def closed_by_one_who_goes(sim: Sim) -> None:
    asker = sim.give("caller")
    sim.s.rights[asker] = ["manage"]
    sim.call(9, {"op": "close"}, via=asker)
    sim.step()
    del sim.incoming[asker]


def test_t13a_a_given_up_helper_with_no_heir_stays_and_the_agent_never_ends(monkeypatch):
    clock = [1_000_000]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    sim = helpers(calling(("agent__start", {}), then="started"))
    sim.call(1, {"op": "message", "text": "start one"})
    sim.settle()
    sim.answer["child"] = service(lambda req: None if req["op"] == "close" else P.ok({"revision": 1}))
    closed_by_one_who_goes(sim)
    for wait in (0, 10_000, 30_000, 60_000, 600_000, 3_600_000):
        clock[0] += wait
        sim.settle()
    assert sim.s.last_sent and sim.s.phase is not Phase.ENDED
    assert sim.s.helpers["h0"].status == "GIVEN_UP" and sim.s.helpers["h0"].end is not None
    assert not any(to == "user" and e == sim.s.helpers["h0"].end for to, e in sim.transferred)


def test_t13a_an_entry_holding_a_resolver_end_with_no_heir_stays():
    world = World(calling(("mcp__word_stats", {"text": "a"})))
    sim = make(world.script, world, ends={"mcp": MCP, "auth": AUTH})
    ends: list = []

    def mcp(req: dict) -> Any:
        if req["op"] == "invoke":
            return P.uncertain("call-1")
        if req["op"] == "resolver":
            ends.append(sim.give("resolver"))
            return P.ok({"ep": P.ref(ends[-1])})
        return world.mcp(req)
    sim.answer["mcp"] = service(mcp)
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    closed_by_one_who_goes(sim)
    sim.settle()
    assert sim.s.last_sent and sim.s.phase is not Phase.ENDED
    [u] = sim.s.unsettled
    assert not u.given and (u.end is not None or u.asked_end or u.end_due)


def test_t13a_a_given_up_sandbox_with_no_heir_stays(monkeypatch):
    clock = [1_000_000]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    world, sim = own_sandbox(lambda req: result("hi"))
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    sim.answer["own-sandbox"] = service(lambda req: None if req["op"] == "dispose" else world.sandbox(req))
    closed_by_one_who_goes(sim)
    for wait in (0, 10_000, 30_000, 60_000):
        clock[0] += wait
        sim.settle()
    given = [b for b in sim.s.held.values() if b.status == "GIVEN_UP"]
    assert len(given) == 1 and sim.s.phase is not Phase.ENDED and sim.s.last_sent
    assert sum(1 for n, r in sim.sent if n == "own-sandbox" and r["op"] == "dispose") == 3


# ---- each Agent its own Sandbox (II.5.12) -------------------------------------------------------------------------


def own_sandbox(script: Callable[[dict], dict]) -> tuple[World, Sim]:
    """An Agent whose registry shows a Sandbox provider (``provider:sandbox``) and that is bound no ``sandbox``."""
    world = World(script, entries=[["model", {"kind": "model"}], ["sandbox", {"kind": "provider"}]])
    sim = make(script, world, ends={"workspace": WS})

    def provider(req: dict) -> Any:
        assert req == {"op": "prov", "type": "std.sandbox", "def": {}}, req
        return P.ok({"ep": P.ref(sim.give("own-sandbox"))})
    sim.answer["provider"] = service(provider)
    sim.answer["own-sandbox"] = service(world.sandbox)
    return world, sim


def test_the_agent_makes_binds_uses_and_disposes_of_its_own_sandbox():
    _, sim = own_sandbox(calling(("sandbox__run", {"argv": ["wc", "-l", "a"]})))
    sim.call(1, {"op": "message", "text": "count"})
    log = traced(sim)
    owner_ok(sim, log)
    assert ("registry", {"op": "lookup", "name": "sandbox"}) in sim.sent
    made = [s for p, s, _ in log if p is Phase.PREPARE_SANDBOX and s]
    assert made == [["prov"], ["ws_narrow"], ["bind"]], made                     # one step per activation
    assert ("workspace", {"op": "narrow", "prefix": "/u", "mode": "rw"}) in sim.sent
    ops = [r["op"] for n, r in sim.sent if n == "own-sandbox"]
    assert "describe" in ops and ops.index("bind") < ops.index("run") and ops.count("bind") == 1, ops
    assert said(sim, 1)["text"] == "done"
    sim.call(2, {"op": "close"})
    sim.settle()
    assert [r["op"] for n, r in sim.sent if n == "own-sandbox"][-1] == "dispose" and sim.s.phase is Phase.ENDED


def test_two_agents_each_make_their_own_sandbox_and_a_bound_one_is_never_disposed():
    sims = [own_sandbox(calling(("sandbox__run", {"argv": ["ls"]})))[1] for _ in range(2)]
    for sim in sims:
        sim.call(1, {"op": "message", "text": "ls"})
        sim.settle()
    assert all(("provider", {"op": "prov", "type": "std.sandbox", "def": {}}) in sim.sent for sim in sims)
    _, bound = coding_world(calling(("sandbox__run", {"argv": ["ls"]})))
    bound.call(1, {"op": "message", "text": "ls"})
    bound.settle()
    bound.call(2, {"op": "close"})
    bound.settle()
    assert not {"prov", "bind", "dispose", "narrow"} & set(bound.ops("sandbox")) and bound.s.phase is Phase.ENDED


# ---- recovery after every commit ----------------------------------------------------------------------------------


def run_own_sandbox(recover: bool) -> Sim:
    _, sim = own_sandbox(calling(("sandbox__run", {"argv": ["ls"]})))
    sim.recover = sim.twice = recover
    sim.call(1, {"op": "message", "text": "ls"})
    sim.settle()
    sim.call(2, {"op": "close"})
    sim.settle()
    return sim


def test_recovery_after_every_commit_of_the_own_sandbox_lifecycle_changes_nothing():
    plain, again = run_own_sandbox(False), run_own_sandbox(True)
    plain_sent, again_sent = ([(n, {k: v for k, v in r.items() if k != "ws"}) for n, r in x.sent] for x in (plain, again))
    assert again_sent == plain_sent and [r["out"] for r in again.replies] == [r["out"] for r in plain.replies]
    assert again.s.phase is Phase.ENDED
