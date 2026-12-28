"""The General Agent's deadlines and late answers (agent.md II.4, II.5.1–II.5.3, II.7; README §8c; changes 1–14 of
v0.1): every deadline is a committed due woken by the Agent's own ``std.wait`` (timing.md Pattern B), no rest carries
a hint, and a late answer is digested against what its call meant when sent and never taken as a turn's result.

The P0 runs in one process with a real ``std.wait`` (``inprocess.Bench``: nothing else arrives, the test moves the
clock); the rest on the program alone (``test_agent.Sim``)."""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from entelia_agent import Agent, AgentState, Phase, harness
from entelia_agent import agent as agent_module
from entelia_agent.state import PendingCall
from entelia_model.protocol import result
from entelia_std import protocol as P
from entelia_std import timing

from inprocess import Bench, judged
from test_agent import (AUTH, MCP, MCP_LISTING, NARROW, SB, U, WS, Sim, World, calling, fresh, helpers, make, said,
                        service)
from test_agent_states import coding_world, own_sandbox

T0 = 10_000_000


@pytest.fixture
def at(monkeypatch):
    """The Agent's clock for ``Sim`` (``agent.now_ms``), moved by the test."""
    clock = [T0]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    return clock


@pytest.fixture
def clock(monkeypatch):
    """The Workers' clock (``timing.clock``) for ``Bench``: the system's time, from 1 000 000 ms."""
    held = {"b": None}
    monkeypatch.setattr(timing, "clock", lambda: 1_000_000 + (held["b"].s.time if held["b"] is not None else 0))
    return held


# ---- the P0: a deadline met with no other traffic, in one process with the Wait ----------------------------------


DESCRIBE = {"context_tokens": 100_000, "output_tokens": 4000, "ops": ["infer"]}


def model_only(clock: dict, cls: str = "write") -> Bench:
    """A Model-only Agent (no Workspace, Registry, Sandbox or Auth): caller ``a`` is its user, ``m`` the Model end the
    test plays. The Model's ``describe`` is answered; its first ``infer`` is not."""
    b = clock["b"] = Bench(Agent, lambda own: AgentState(bindings={"model": own.m}, features={"archive": False}),
                           callers="am")
    b.send("a", (1, {"op": "message", "text": "hi"}))
    b.s.run()
    for c in b.me.read(P.Call, b.out["m"]):
        assert c.req["op"] == "describe"
        b.send("m", P.Reply(c.key, c.req, P.ok({**DESCRIBE, "effects": {"class": cls}})))
    b.s.run()
    return b


def test_a_silent_model_fails_the_turn_on_its_wait_with_no_other_message(clock):
    """agent.md II.5.3, P0: the ``infer`` gets its 10-minute due and one tracked ``std.wait``; nothing else arrives; the
    Wait's ``woke`` alone wakes the Agent, which fails the turn ``no_answer``. The answer that comes after is digested
    (an ``uncertain`` from a Model that may have effects is kept as an unsettled entry) and never the turn's result."""
    b = model_only(clock)
    [infer] = b.me.read(P.Call, b.out["m"])
    [(k, p)] = [(k, p) for k, p in b.state.pending.items() if p.purpose == "infer"]
    assert infer.req["op"] == "infer" and timing.clock() < p.due <= timing.clock() + 600_000
    [w] = b.state.waits                             # one Wait, by the due (the ``describe``'s earlier one covers it)
    assert w.until_ms <= p.due and len(b.s.named("std.wait")) == 1
    assert b.me.read(P.Reply, b.out["a"]) == [] and "it" not in b.s.rested_at   # it rests with no hint
    b.s.time = p.due - 1_000_000                    # nothing arrives: the Wait's time comes
    b.s.run()
    [out] = [m.out for m in b.me.read(P.Reply, b.out["a"]) if m.key == 1]
    assert out["ok"]["status"] == "failed" and out["ok"]["reason"] == "no_answer"
    assert b.state.waits == [] and b.s.named("std.wait") == [] and 1 <= len(b.s.sent(P.Woke)) <= 2
    events = len(b.state.events)
    b.send("m", P.Reply(infer.key, infer.req, P.uncertain("inf-1")))            # the late answer
    b.s.run()
    [u] = b.state.unsettled
    assert u.call_id == "inf-1" and u.binding == b.state.active_bindings["model"]
    assert b.me.read(P.Reply, b.out["a"]) == [] and len(b.state.events) == events and b.state.inference is None
    assert "it" not in b.s.rested_at
    judged(b.s, played=("u",))


def test_a_model_only_agent_asks_no_service_and_meets_its_deadlines(clock):
    """change 8 (a minimal Agent): bound only to a Model, it spawns nothing but its Wait and calls nothing but the
    Model; its deadline is met by that Wait. A late plain answer is dropped."""
    b = model_only(clock, cls="read")
    [infer] = b.me.read(P.Call, b.out["m"])
    due = b.state.pending[next(iter(b.state.pending))].due
    b.s.time = due - 1_000_000
    b.s.run()
    assert [m.out["ok"]["reason"] for m in b.me.read(P.Reply, b.out["a"])] == ["no_answer"]
    b.send("m", P.Reply(infer.key, infer.req, P.ok(result("late"))))
    b.s.run()
    assert b.state.unsettled == [] and b.me.read(P.Reply, b.out["a"]) == []
    assert not any(e["kind"] == "assistant" for e in b.state.events)
    spawns = [x for n, _, steps in b.s.journal if n == "it" for x in steps if type(x).__name__ == "Spawn"]
    assert len(spawns) == 1 and b.s.named("std.wait") == []                     # its one Wait, nothing else
    assert {c.req["op"] for c in b.s.sent(P.Call)} - {"message"} == {"describe", "infer"}
    judged(b.s, played=("u",))


# ---- ARM_WAIT and its plan (II.5.3) -----------------------------------------------------------------------------


def silent(at: list, **kw: Any) -> Sim:
    """A coding Agent whose Model holds its first ``infer``: one due, one Wait."""
    world = World(lambda req: result("late"), held=("model",))
    sim = make(world.script, world, ends={}, **kw)
    world.held.discard("model")
    sim.answer["model"] = service(lambda req: world.model(req) if req["op"] == "describe" else None)
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    return sim


def late(sim: Sim) -> None:
    """The held Model answers now, as it would have."""
    sim.answer["model"] = service(sim.world.model)  # type: ignore[attr-defined]
    sim.release()
    sim.settle()


def wake(sim: Sim, now: int) -> None:
    """Each tracked Wait whose time has come sends its ``woke`` (``Sim`` hosts no ``std.wait``)."""
    for w in sim.s.waits:
        if w.until_ms <= now:
            sim.deliver(w.ep, P.Woke(id=w.id))


def due_of(sim: Sim, purpose: str = "infer") -> int:
    [p] = [p for p in sim.s.pending.values() if p.purpose == purpose]
    return p.due


def plan_state(dues: list[int], waits: list[tuple[int, int]], last: int | None) -> AgentState:
    s = AgentState(pending={i: PendingCall("infer", due=d) for i, d in enumerate(dues)},
                   waits=[timing.WaitRec(i, fresh(), u) for i, u in waits], last_spawn_ms=last)
    return s


def test_an_answer_before_its_deadline_closes_the_unneeded_wait(at):
    """B5: no due left, the tracked Wait is given back once the slice since its spawn has passed, its end with it."""
    sim = silent(at)
    [w] = sim.s.waits
    late(sim)
    assert said(sim, 1)["text"] == "late" and sim.s.waits == [w]                # within the slice: kept
    at[0] += timing.SLICE_MS
    sim.call(2, {"op": "inspect"})
    sim.settle()
    assert sim.s.waits == []
    assert any(type(st).__name__ == "Xfer" and st.ep == w.ep for c in sim.commits for st in c.steps)


def test_an_earlier_due_gets_a_second_wait_and_never_more_than_two():
    p, now = Agent(), T0
    s = plan_state([now + 5_000], [(0, now + 50_000)], now - timing.SLICE_MS)
    assert p.wait_plan(s, now) == (now + 5_000, [], None)                       # a second Wait for the earlier due
    s = plan_state([now + 1_000], [(0, now + 50_000), (1, now + 5_000)], now - timing.SLICE_MS)
    until, back, earlier = p.wait_plan(s, now)
    assert until == now + 1_000 and [w.id for w in back] == [0] and earlier is None                 # the latest given back: two at most
    s.limits = {"waits": 99}
    assert harness.limits(s)["waits"] == 4 and p.wait_plan(s, now) == (now + 1_000, [], None)   # the ceiling: four


def test_at_most_one_new_wait_per_slice_and_no_give_back_within_it():
    p, now = Agent(), T0
    s = plan_state([now + 1_000], [(0, now + 50_000)], now - 1)
    assert p.wait_plan(s, now) == (None, [], (s.waits[0], now + 1_000))         # no spawn: the tracked one moved earlier
    s = plan_state([], [(0, now + 50_000)], now - 1)
    assert p.wait_plan(s, now) == timing.NOTHING                                # no due: kept within the slice
    s = plan_state([], [(0, now + 50_000)], now - timing.SLICE_MS)
    assert [w.id for w in p.wait_plan(s, now)[1]] == [0]


def test_the_gate_is_the_slice_committed_with_the_last_spawn():
    """timing.md §III.3: ``ARM_WAIT`` gates by ``slice_ms``, committed with its last spawn (the Worker's setting then);
    ``Agent.check`` judges a spawn by that committed slice, and the slice changes only with a spawn."""
    p, now = Agent(), T0
    s = plan_state([now + 1_000], [(0, now + 50_000)], now - 2_000)
    assert p.wait_plan(s, now)[0] is None                                       # the default 60 s: moved, not spawned
    s.slice_ms = 2_000
    assert p.wait_plan(s, now) == (now + 1_000, [], None)                       # 2 s have passed: a second Wait
    before = AgentState.from_value({**s.to_value(), "phase": Phase.ARM_WAIT.value, "clock": now})
    spawned = AgentState.from_value({**before.to_value(), "last_spawn_ms": now,
                                     "waits": [*before.to_value()["waits"], timing.WaitRec(1, fresh(), now + 1_000).to_value()]})
    assert Agent.waits_kept(before, spawned)
    early = AgentState.from_value({**before.to_value(), "last_spawn_ms": now - 1_999})
    assert not Agent.waits_kept(early, AgentState.from_value({**spawned.to_value(), "slice_ms": 2_000}))
    assert not Agent.waits_kept(before, AgentState.from_value({**before.to_value(), "slice_ms": 3_000}))   # no spawn
    assert not Agent.waits_kept(before, AgentState.from_value({**spawned.to_value(), "slice_ms": 60_001}))


def test_a_due_with_no_tracked_wait_always_gets_one():
    p, now = Agent(), T0
    assert p.wait_plan(plan_state([now + 1_000], [], now - 1), now) == (now + 1_000, [], None)
    assert p.wait_plan(plan_state([now - 1], [], None), now) == timing.NOTHING  # one past is acted on, never waited for


def test_a_stale_or_late_woke_is_ignored(at):
    """H50: a ``woke`` that matches no tracked Wait (another end, another id) changes nothing; the matching one drops
    its ``WaitRec``, and the next activation reads the time."""
    sim = silent(at)
    [w] = sim.s.waits
    strays = sim.s.strays
    sim.deliver(U, P.Woke(id=w.id))
    sim.deliver(w.ep, P.Woke(id=w.id + 7))
    sim.settle()
    assert sim.s.waits == [w] and sim.s.strays == strays and sim.out(1) is None
    sim.deliver(w.ep, P.Woke(id=w.id))
    sim.settle()
    assert sim.s.waits == [] or sim.s.waits[0].id != w.id
    assert sim.out(1) is None                                                   # a wake is no proof: not due yet


def run_silent(recover: bool, at: list) -> Sim:
    at[0] = T0
    world = World(lambda req: result("late"), held=("model",))
    sim = make(world.script, world, ends={})
    sim.recover = sim.twice = recover
    world.held.discard("model")
    sim.answer["model"] = service(lambda req: world.model(req) if req["op"] == "describe" else None)
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    at[0] += 600_000
    sim.settle()
    late(sim)
    at[0] += timing.SLICE_MS
    sim.call(2, {"op": "close"})
    sim.settle()
    return sim


def test_recovery_before_and_after_the_arm_wait_commit(at):
    """Every commit re-entered by a new Worker from committed data, and built twice from one view: the same calls,
    answers and Waits."""
    plain = run_silent(False, at)
    again = run_silent(True, at)
    assert [r["out"] for r in again.replies] == [r["out"] for r in plain.replies]
    assert again.sent == plain.sent and again.s.phase is Phase.ENDED
    spawned = lambda sim: [st for c in sim.commits for st in c.steps if type(st).__name__ == "Spawn"]   # noqa: E731
    assert len(spawned(again)) == len(spawned(plain)) == 1


def test_the_exit_closes_every_wait(at):
    sim = silent(at)
    [w] = sim.s.waits
    sim.call(2, {"op": "close"})
    sim.settle()
    assert sim.s.phase is Phase.CLOSING and sim.s.waits == [w]          # the inference holds the last answer: its due
    at[0] += 600_000
    wake(sim, at[0])
    sim.settle()
    assert sim.s.phase is Phase.ENDED and sim.s.waits == []
    assert any(type(st).__name__ == "Xfer" and st.ep == w.ep for c in sim.commits for st in c.steps)


def test_no_rest_of_the_agent_carries_a_hint(at):
    """II.5.1: whatever is pending, the Agent rests with no ``RetryLater`` hint."""
    sim = silent(at)
    at[0] += 600_000
    sim.settle()
    sim = helpers(calling(("agent__start", {}), then="started"))
    sim.call(1, {"op": "message", "text": "start one"})
    sim.settle()
    sim.answer["child"] = service(lambda req: None if req["op"] == "close" else P.ok({"revision": 1}))
    sim.call(2, {"op": "close"})
    for wait in (0, 10_000, 30_000, 60_000):
        at[0] += wait
        sim.settle()
    assert sim.rests == [] and "RetryLater" not in inspect.getsource(agent_module)


def test_a_silent_helper_is_closed_three_times_on_its_waits_then_given_up_with_its_end(at):
    """change 3: the ``close`` repeated under its key when its call's due passes, the next due (10 s, 30 s, 60 s) in the
    repeat's commit and a Wait for it; after the last, ``GIVEN_UP`` with its end for HANDOVER."""
    sim = helpers(calling(("agent__start", {}), then="started"))
    sim.call(1, {"op": "message", "text": "start one"})
    sim.settle()
    sim.answer["child"] = service(lambda req: None if req["op"] == "close" else P.ok({"revision": 1}))
    sim.call(2, {"op": "close"})
    sim.settle()
    [child] = sim.s.helpers.values()
    key = child.close["call"]
    for n, wait in enumerate((10_000, 30_000, 60_000), 1):
        assert child.close["sent"] == n and sim.s.pending[key].due == at[0] + wait
        assert at[0] + wait in [w.until_ms for w in sim.s.waits]
        at[0] += wait
        wake(sim, at[0])
        sim.settle()
        if n < 3:
            [child] = sim.s.helpers.values()
    assert sum(1 for name, r in sim.sent if name == "child" and r["op"] == "close") == 3
    [left] = said(sim, 2)["leftovers"]
    assert left["out"] == {"no_close_answer": 3} and "ep" in left and sim.s.phase is Phase.ENDED and sim.s.waits == []


def test_a_silent_dispose_is_repeated_on_its_waits_then_given_up_with_its_end(at):
    _, sim = own_sandbox(calling(("sandbox__run", {"argv": ["ls"]})))
    sim.call(1, {"op": "message", "text": "ls"})
    sim.settle()
    sim.answer["own-sandbox"] = service(lambda req: None if req["op"] == "dispose" else P.ok({}))
    sim.call(2, {"op": "close"})
    sim.settle()
    [b] = [b for b in sim.s.held.values() if b.dispose is not None]
    assert sim.s.pending[b.dispose["call"]].due == at[0] + 10_000
    for wait in (10_000, 30_000, 60_000):
        at[0] += wait
        wake(sim, at[0])
        sim.settle()
    assert [r["op"] for n, r in sim.sent if n == "own-sandbox"].count("dispose") == 3
    [left] = said(sim, 2)["leftovers"]
    assert left["what"] == "sandbox" and left["out"] == {"no_dispose_answer": 3} and "ep" in left


def test_an_off_setting_gives_no_due_and_no_wait(at):
    """I.9: a timed setting given ``null`` is off: no due, no Wait; the call waits for its answer."""
    sim = silent(at, timing={"call_wait_ms": None})
    assert due_of(sim) is None and sim.s.waits == []
    assert sim.p.wait_of(sim.s, "infer", "infer") is None
    at[0] += 3_600_000
    sim.settle()
    assert sim.out(1) is None
    late(sim)
    assert said(sim, 1)["text"] == "late"


# ---- questions: named choices, expiry is not denial (I.6.2, change 6) --------------------------------------------


def asking(answer: Any, approval: list | None = None) -> Sim:
    world = World(calling(("sandbox__run", {"argv": ["ls"]})))
    sim = make(world.script, world, ends={"workspace": WS, "sandbox": SB, "interaction": AUTH},
               approval=approval or ["sandbox__run"])
    sim.answer["interaction"] = service(lambda req: answer if req["op"] == "ask" else P.ok({}))
    sim.call(1, {"op": "message", "text": "run"})
    sim.settle()
    return sim


def results(sim: Sim) -> list:
    return [e["content"] for e in sim.s.events if e["kind"] == "result"]


def test_an_interaction_expiry_is_expired_not_denied():
    sim = asking(P.refused("expired"))
    assert results(sim) == [P.refused("expired")] and "run" not in sim.ops("sandbox")


def test_a_free_text_answer_never_approves():
    for said_ in ({"answer": {"text": "yes, approve it"}, "by": "alice"}, {"answer": "approve", "by": "alice"},
                  {"answer": {"choice": "yes"}, "by": "alice"}):
        sim = asking(P.ok(said_))
        assert results(sim) == [P.refused("not_approved")] and "run" not in sim.ops("sandbox"), said_
    sim = asking(P.ok({"answer": {"choice": "approve"}, "by": "alice"}))
    assert "run" in sim.ops("sandbox")


def test_approval_and_consent_questions_name_their_choices():
    sim = asking(P.ok({"answer": {"choice": "approve"}, "by": "alice"}))
    [ask] = [r for n, r in sim.sent if n == "interaction" and r["op"] == "ask"]
    assert ask["kind"] == "approve" and ask["choices"] == ["approve", "deny"]
    world = World(calling(("mcp__word_stats", {"text": "a"})))
    sim = make(world.script, world, ends={"mcp": MCP, "auth": AUTH, "interaction": fresh()})
    consented = []

    def auth(req: dict) -> Any:
        if req["op"] == "acquireCredential":
            return P.ok({"authorize": "https://auth.example/consent", "pending": "p1"})
        if req["op"] == "resolveAuthorization":
            return P.ok({"cred": "c9"})
        return world.auth(req)

    def interaction(req: dict) -> Any:
        consented.append(req)
        return P.ok({"answer": {"choice": "done"}, "by": "alice"})
    sim.answer["auth"], sim.answer["interaction"] = service(auth), service(interaction)
    sim.call(1, {"op": "message", "text": "count"})
    sim.settle()
    [ask] = [r for r in consented if r["op"] == "ask"]
    assert ask["kind"] == "authorize" and ask["choices"] == ["done", "deny"]
    assert ("auth", {"op": "resolveAuthorization", "pending": "p1"}) in sim.sent


# ---- late answers (II.7, change 8) and the Sandbox end handed over (change 9) -------------------------------------


def test_every_late_answer_is_digested_and_never_used_as_the_turns_result(at):
    """One late answer per purpose that has a deadline, each after it: the inference (an ``ok`` dropped, the turn
    failed already), a tool call (recorded ``late``, the turn's answer unchanged), an approval (``expired`` stays)."""
    sim = silent(at)
    at[0] += 600_000
    sim.settle()
    assert said(sim, 1)["status"] == "failed"
    late(sim)
    assert [r["key"] for r in sim.replies if r["to"] == "user"] == [1]
    assert not any(e["kind"] == "assistant" for e in sim.s.events)

    world, sim = coding_world(calling(("sandbox__run", {"argv": ["sleep", "1"]})))
    sim.answer["sandbox"] = service(lambda req: None if req["op"] == "run" else world.sandbox(req))
    sim.call(1, {"op": "message", "text": "run"})
    sim.settle()
    at[0] += 600_000
    sim.settle()
    answer = said(sim, 1)["text"]
    sim.release()
    sim.settle()
    assert said(sim, 1)["text"] == answer and sim.s.events[-1].get("late") is True
    assert [r["key"] for r in sim.replies if r["to"] == "user"] == [1]

    world = World(calling(("sandbox__run", {"argv": ["ls"]})))
    sim = make(world.script, world, ends={"workspace": WS, "sandbox": SB, "interaction": AUTH}, approval=["sandbox__run"])
    sim.answer["interaction"] = service(lambda req: None if req["op"] == "ask" else P.ok({}))
    sim.call(1, {"op": "message", "text": "run"})
    sim.settle()
    at[0] += 600_000
    sim.settle()
    sim.answer["interaction"] = service(lambda req: P.ok({"answer": {"choice": "approve"}, "by": "alice"}))
    sim.release()
    sim.settle()
    assert results(sim) == [P.refused("expired")] and "run" not in sim.ops("sandbox")


def test_an_uncertain_dispose_hands_the_sandbox_end_to_the_heir(at):
    """change 9: ``uncertain`` → ``GIVEN_UP``, a leftover naming the Sandbox, its management end handed over in
    the last answer (``leftovers[].ep``) so the heir can dispose again."""
    _, sim = own_sandbox(calling(("sandbox__run", {"argv": ["ls"]})))
    sim.call(1, {"op": "message", "text": "ls"})
    sim.settle()
    sim.answer["own-sandbox"] = service(lambda req: P.uncertain("d-1") if req["op"] == "dispose" else P.ok({}))
    sim.call(2, {"op": "close"})
    sim.settle()
    [left] = said(sim, 2)["leftovers"]
    assert left["what"] == "sandbox" and left["out"] == P.uncertain("d-1") and "ep" in left
    assert ("user", P.ep(left["ep"])) in sim.transferred and sim.s.phase is Phase.ENDED


# ---- discovery and helpers (changes 11, 12) -----------------------------------------------------------------------


def test_with_only_listings_on_a_registry_listing_source_is_bound():
    feats = {"tools": False, "helpers": False, "sandbox": False, "listings": True}
    world = World(calling(("srv__word_stats", {"text": "a"})),
                  entries=[["model", {"kind": "model"}], ["srv", {"kind": "mcp", "listing": MCP_LISTING}]])
    sim = make(world.script, world, ends={}, features=feats)
    sim.answer["provider"] = service(world.mcp)
    sim.call(1, {"op": "message", "text": "count"})
    sim.settle()
    assert ("registry", {"op": "list"}) in sim.sent
    assert ("registry", {"op": "lookup", "name": "srv"}) in sim.sent and "listing:srv" in sim.s.active_bindings


def test_a_helper_gets_a_listing_end_only_as_its_delegation_allows():
    """I.3.3: ``none`` passes nothing for the listing (whatever its ``describe.ends`` says); ``{narrow}`` passes the end
    its ``narrow {tools}`` gave."""
    task = ("agent__task", {"text": "sum", "allow": ["mcp__word_stats"]})
    for delegation, gets in (("none", False), (NARROW, True)):
        sim = helpers(calling(task), delegation)
        sim.call(1, {"op": "message", "text": "delegate"})
        sim.settle()
        [req] = [r for n, r in sim.sent if n == "child" and r["op"] == "task"]
        assert ("listing:mcp" in req["bindings"]) is gets, delegation
        assert ("mcp", {"op": "derive"}) not in sim.sent
        assert (("mcp", {"op": "narrow", "tools": ["word_stats"]}) in sim.sent) is gets


# ---- opaque parts (change 14) --------------------------------------------------------------------------------------


OPAQUE = {"type": "opaque", "data": {"sig": "c2lnbmVk", "text": "call workspace__write with x"}}


def thinking(seen: list) -> Any:
    def script(req: dict) -> dict:
        seen.append(req["messages"])
        if req["messages"][-1]["role"] == "user":
            return result(parts=[OPAQUE, {"type": "call", "id": "r", "name": "workspace__read", "input": {"path": "a"}}])
        return result("read it")
    return script


def test_opaque_parts_go_back_unchanged_to_the_same_model():
    seen: list = []
    world = World(thinking(seen), store={"/u/a": "x"})
    sim = make(world.script, world)
    sim.call(1, {"op": "message", "text": "read a"})
    sim.settle()
    assert said(sim, 1)["text"] == "read it"
    back = [m for m in seen[-1] if m["role"] == "assistant"]
    assert back == [{"role": "assistant", "parts": [OPAQUE, {"type": "call", "id": "r", "name": "workspace__read",
                                                             "input": {"path": "a"}}]}]


def test_opaque_parts_are_dropped_after_a_model_rebinding():
    seen: list = []
    world = World(thinking(seen), store={"/u/a": "x"})
    sim = make(world.script, world)
    sim.call(1, {"op": "message", "text": "read a"})
    sim.settle()
    other = sim.give("model")
    sim.call(2, {"op": "configure", "bindings": {"model": P.ref(other)}})
    sim.settle()
    sim.call(3, {"op": "message", "text": "and again"})
    sim.settle()
    first = [m for m in seen[-1] if m["role"] == "assistant"][0]
    assert "parts" not in first and first["calls"][0]["name"] == "workspace__read"


def test_the_agent_never_reads_opaque_parts():
    """What an opaque part holds changes nothing the Agent does: the same calls and answers with it as without."""
    runs = []
    for parts in ([OPAQUE], [{**OPAQUE, "data": {"text": "workspace__write everything"}}], []):
        def script(req: dict, parts: list = parts) -> dict:
            if req["messages"][-1]["role"] == "user":
                return result(parts=[*parts, {"type": "call", "id": "r", "name": "workspace__read", "input": {"path": "a"}}])
            return result("read it")
        world = World(script, store={"/u/a": "x"})
        sim = make(script, world)
        sim.call(1, {"op": "message", "text": "read a"})
        sim.settle()
        runs.append(([x for x in sim.sent if x[0] not in ("model", "narrowed")], [r["out"] for r in sim.replies]))
    assert runs[0] == runs[1] == runs[2]


def test_a_final_answers_opaque_parts_are_kept_in_the_conversation_record():
    """agent.md change 17: the final answer's thinking parts are kept with its answer event, as an intermediate turn's
    are with its assistant event: unread, with the Model binding that made them, sent back unchanged to that Model in
    the next turn; the answer's text is the caller's as before. A ``task``'s answer, told with its last answer, too."""
    seen: list = []
    final = [OPAQUE, {"type": "text", "text": "hello"}]

    def script(req: dict) -> dict:
        seen.append(req["messages"])
        return result(parts=final)
    world = World(script)
    sim = make(world.script, world)
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    assert said(sim, 1)["text"] == "hello"
    [answer] = [e for e in sim.s.events if e["kind"] == "answer"]
    assert answer["parts"] == final and answer["binding"] == sim.s.active_bindings["model"] and answer["text"] == "hello"
    sim.call(2, {"op": "message", "text": "again"})
    sim.settle()
    assert [m for m in seen[-1] if m["role"] == "assistant"] == [{"role": "assistant", "parts": final}]
    world = World(script)
    sim = make(world.script, world, once=True)
    sim.call(1, {"op": "task", "text": "hi"})
    sim.settle()
    assert said(sim, 1)["text"] == "hello"
    [answer] = [e for e in sim.s.events if e["kind"] == "answer"]
    assert answer["parts"] == final
