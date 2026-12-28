"""One logical step per activation in the Session Provider and the User Session (session.md A.5, B.5; README §8a): each
control state does only its own responsibility and enters ``SELECT``; ``SELECT`` sends nothing but the bookkeeping K's
replies and releases; a request that needs another's answer goes out in a later activation; the requests of one
responsibility go out together; and ``check`` refuses a call started by a state that does not own it. Every commit is
made by a new Worker (``Net``), so each committed state is recovered from."""

from __future__ import annotations

from dataclasses import replace

from entelia import codec
from entelia.wire import Dup, Read, Spawn, Write, Xfer
from entelia_session import provider as sp_
from entelia_session import user as user_
from entelia_session.provider import SessionProvider, SessionsState
from entelia_session.state import SessionState, Step
from entelia_session.user import UserSession
from entelia_std import protocol as P
from entelia_std.keyed import Pending

from test_session_lifecycle import CTRL, LANE, Net, create, numbered, req, sandbox_provider, session, worker  # noqa: F401 (fixture)


class Traced(Net):
    """``Net``, keeping for each commit the control state it was made in."""

    def __init__(self, program, state) -> None:
        super().__init__(program, state)
        self.trace: list[tuple[object, object, object]] = []    # (step before, the commit, step after)

    def step(self):
        before = None if self.s is None else self.s.step
        c = super().step()
        if c is not None:
            self.trace.append((before, c, None if self.s is None else self.s.step))
        return c


def traced(n: Net) -> Traced:
    t = Traced(n.p, n.s)
    t.own, t.inc, t.inputs, t.kids = n.own, n.inc, n.inputs, n.kids
    return t


def sent(c) -> list[str]:
    """The kinds of the messages a commit writes (their tag), ``call:<op>`` for a call."""
    out = []
    for st in c.steps:
        if isinstance(st, Write):
            for m, k in st.value.items():
                v = codec.decode(m)
                kind = v.get("p") if isinstance(v, dict) else None
                out += [f"call:{v['req'].get('op')}" if kind == "call" else str(kind)] * k
    return out


def selector_only_bookkeeping(t: Traced) -> None:
    """``SELECT`` starts no request: its commits write only replies and releases, and spawn, duplicate or transfer
    nothing (closing a returned channel is K's)."""
    for before, c, _ in t.trace:
        if before is Step.SELECT or before is sp_.Step.SELECT:
            assert set(sent(c)) <= {"reply", "release"}, sent(c)
            assert not any(isinstance(st, (Spawn, Dup, Xfer)) for st in c.steps)


# ---- the Session Provider ---------------------------------------------------------------------------------------


def test_a_creation_is_asked_bound_and_made_by_three_states_in_later_activations():
    """``ASK`` sends both asks together; ``BIND`` is sent only after both answers are read, never in the activation that
    reads them; ``CREATE`` alone spawns. Each state enters ``SELECT``."""
    n, box, ws = sandbox_provider()
    t = traced(n)
    t.inputs = [create("aaaaaaaa")]
    t.settle()
    asks = [(b, sent(c)) for b, c, _ in t.trace if sent(c)]
    assert asks == [(sp_.Step.ASK, ["call:prov", "call:narrow"])]
    [prov], [narrow] = t.at_peer(box), t.at_peer(ws)
    g, w = t.end(100, "box0"), t.end(200, "WS")
    t.put(box, P.Reply(prov.key, prov.req, P.ok({"ep": P.ref(g)})))
    t.put(ws, P.Reply(narrow.key, narrow.req, P.ok({"ep": P.ref(w)})))
    t.trace = []
    t.settle()
    reading = [c for _, c, _ in t.trace if any(isinstance(st, Read) for st in c.steps)]
    assert reading and all(not sent(c) for c in reading)           # the answers are digested, nothing is sent
    [(before, c, after)] = [x for x in t.trace if sent(x[1])]
    assert (before, sent(c), after) == (sp_.Step.BIND, ["call:bind"], sp_.Step.SELECT)
    [bind] = t.at_peer(g)
    t.put(g, P.Reply(bind.key, bind.req, P.ok({})))
    t.trace = []
    t.settle()
    spawning = [(b, a) for b, c, a in t.trace if any(isinstance(st, Spawn) for st in c.steps)]
    assert spawning == [(sp_.Step.CREATE, sp_.Step.SELECT)] and t.s.sessions["aaaaaaaa"].status.value == "created"
    assert t.s.step is sp_.Step.SELECT
    selector_only_bookkeeping(t)


def test_the_asks_of_several_sessions_go_out_in_one_ask():
    n, box, ws = sandbox_provider()
    t = traced(n)
    t.inputs = [create("aaaaaaaa"), create("bbbbbbbb"), create("cccccccc")]
    t.settle()
    asking = [(b, sent(c), a) for b, c, a in t.trace if b is sp_.Step.ASK]
    assert [x[1] for x in asking] == [["call:prov", "call:narrow"]] * 3     # one commit per session, one activation
    assert [x[2] for x in asking] == [sp_.Step.ASK, sp_.Step.ASK, sp_.Step.SELECT]
    assert len(t.at_peer(box)) == len(t.at_peer(ws)) == 3
    selector_only_bookkeeping(t)


def test_a_failed_creation_is_returned_by_its_own_state():
    """The refusal is digested by the handler; ``RETURN`` gives the end back, in a later activation."""
    n, box, ws = sandbox_provider()
    t = traced(n)
    t.inputs = [create("aaaaaaaa")]
    t.settle()
    [prov], [narrow] = t.at_peer(box), t.at_peer(ws)
    w = t.end(200, "WS")
    t.put(ws, P.Reply(narrow.key, narrow.req, P.ok({"ep": P.ref(w)})))
    t.put(box, P.Reply(prov.key, prov.req, P.refused("no_room")))
    t.trace = []
    t.settle()
    giving = [(b, a) for b, c, a in t.trace if any(isinstance(st, Xfer) for st in c.steps)]
    assert giving == [(sp_.Step.RETURN, sp_.Step.SELECT)] and t.own[w] == "WS" and t.s.making == {}
    selector_only_bookkeeping(t)


def test_check_refuses_a_call_or_a_creation_made_outside_its_state():
    p = SessionProvider()
    s = SessionsState(step=sp_.Step.SELECT)
    to = P.ep({"chan": {"init": 1}, "sign": "+"})
    asked = replace(s, calls={0: Pending(to, {"op": "derive"}, sp_.END, "aaaaaaaa files")}, next_key=1)
    assert not p.check(s, asked)
    assert p.check(replace(s, step=sp_.Step.ASK), asked)
    assert not p.check(replace(s, step=sp_.Step.BIND), asked)


# ---- the User Session --------------------------------------------------------------------------------------------


def test_join_sends_member_once_and_enters_select():
    t = traced(session())
    assert t.s.step is Step.SELECT
    t.inputs = [numbered("frobnicate", 0)]
    t.settle()
    assert len(t.at_peer(t.s.r, P.Member)) == 1


def test_a_start_asks_for_its_ends_together_and_spawns_in_a_later_activation():
    """``ASK_ENDS`` sends every derive and the settings read in one activation, each need ``asked``; the handlers
    record the answers (``ready``); ``SPAWN`` alone spawns, never in the activation that reads them."""
    n = Net(UserSession(), None)
    r, files, auth = n.end(1, "R"), n.end(2, "WS"), n.end(3, "AUTH")
    n.s = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc-0", r=r, scoped={"files": files, "auth": auth},
                       descs={"files": {"kind": "workspace"}},
                       target={"type": "std.agent", "init": {"home": "/h"}, "session_fields": ["home"], "overrides": {"limits": {"type": "object"}}})
    t = traced(n)
    t.inputs = [req("reserve", lane=LANE, at=0), req("reserve", lane=CTRL, at=1024, kind="control")]
    t.settle()
    t.trace = []
    t.inputs = [numbered("task", 0, text="go")]
    t.settle()
    [(before, c, after)] = [x for x in t.trace if sent(x[1])]
    assert before is Step.ASK_ENDS and after is Step.SELECT and sorted(sent(c)) == ["call:derive", "call:derive", "call:read"]
    assert t.s.requests["0"].needs == {"derive:files": "asked", "derive:auth": "asked", "settings": "asked"}
    ends = {}
    for e, name in ((files, "files"), (auth, "auth")):
        for m in t.at_peer(e):
            if m.req["op"] == "derive":
                ends[name] = t.end(10 + len(ends), "SVC")
                t.put(e, P.Reply(m.key, m.req, P.ok({"ep": P.ref(ends[name])})))
            else:
                t.put(e, P.Reply(m.key, m.req, P.ok({"text": '{"limits": {"turns": 2}}'})))
    t.trace = []
    t.settle()
    reading = [x for x in t.trace if any(isinstance(st, Read) for st in x[1].steps)]
    assert reading and not any(isinstance(st, Spawn) for _, c, _ in reading for st in c.steps)
    spawning = [(b, sent(c), a) for b, c, a in t.trace if any(isinstance(st, Spawn) for st in c.steps)]
    assert spawning == [(Step.SPAWN, ["call:task"], Step.SELECT)]
    [(_, _, init)] = [k for k in t.kids if k[1] == "std.agent"]
    assert set(init["tools"]) == {"files", "auth", "interaction"} and init["limits"] == {"turns": 2}
    assert t.s.requests["0"].needs == {} and t.s.requests["0"].status.value == "dispatched"
    selector_only_bookkeeping(t)


def test_end_runs_each_ending_responsibility_in_its_own_state():
    """``end`` during a running task: ``CLOSE_CONVERSATIONS`` sends ``close``; the answers come; ``ANSWER_END`` answers
    the entry; after the release ``LEAVE`` tells the registry, ``STOP_CHILDREN`` and ``GIVE_BACK`` follow, each in an
    activation of its own."""
    t = traced(session())
    t.inputs = [numbered("task", 0, text="go")]
    t.settle()
    [(c_name, conv)] = list(t.s.conversations.items())
    t.trace = []
    t.inputs = [numbered("end", 1024, CTRL)]
    t.settle()
    assert [(b, sent(c)) for b, c, _ in t.trace if sent(c)] == [(Step.CLOSE_CONVERSATIONS, ["call:close"])]
    calls = {m.req["op"]: m for m in t.at_peer(conv.end)}
    for op in ("task", "close"):
        t.put(conv.end, P.Reply(calls[op].key, calls[op].req, P.ok({})))
    t.back(conv.end)
    t.back(conv.ui)
    t.trace = []
    t.settle()
    steps = [b for b, _, _ in t.trace]
    assert Step.ANSWER_END in steps and t.s.requests["1024"].out == P.ok({})
    t.inputs = [req("release", lane=LANE, below=1), req("release", lane=CTRL, below=1025)]
    t.trace = []
    t.settle()
    leave = [(b, sent(c), a) for b, c, a in t.trace if b is Step.LEAVE]
    assert leave == [(Step.LEAVE, ["leave", "stop"], Step.SELECT)] and t.s.phase.value == "leaving"
    t.back(t.s.r)
    t.trace = []
    t.settle()
    assert [b for b, _, _ in t.trace if b not in (Step.SELECT,)][:2] == [Step.STOP_CHILDREN, Step.GIVE_BACK]
    assert t.s is None or t.s.phase.value == "ended"
    selector_only_bookkeeping(t)


def test_check_refuses_a_call_started_outside_its_state():
    p = UserSession()
    s = SessionState(principal="alice", session="c", alias="a", step=Step.SELECT)
    to = P.ep({"chan": {"init": 1}, "sign": "+"})
    asked = replace(s, calls={0: Pending(to, {"op": "derive"}, user_.For.DERIVE, "0")}, next_key=1)
    assert not p.check(s, asked)
    assert p.check(replace(s, step=Step.ASK_ENDS), replace(asked, step=Step.ASK_ENDS))
    assert not p.check(replace(s, step=Step.SPAWN), asked)


# ---- session.md Part III changes 2, 3 and 5 ------------------------------------------------------------------------


def lost(n: Net) -> None:
    """An activation whose Worker is lost before its commit: run on the same view, nothing of it applied."""
    from translated import translate
    translate(n.p, n.view(), x=n.x + 1, n=0, inputs=list(enumerate(n.inputs)))


def test_upkeep_makes_no_commit_and_starts_nothing(monkeypatch):
    """README §8a: K sends only owed answers and releases and closes returned channels; it commits nothing of its own,
    spawns, duplicates and transfers nothing, applies no revocation and touches no prompt or lane, whatever the intake."""
    from entelia.standard import TransitionContext
    t = traced(session())
    t.inputs = [numbered("delegate", 0, to="bob", scope=["task"])]
    t.settle()
    seen: list[str] = []
    calls: list[int] = []
    real = UserSession.upkeep

    def watched(self, ctx):
        before = (list(ctx.state.fresh), [(d.to, list(d.scope)) for d in ctx.state.delegations],
                  [p.status for p in ctx.state.prompts], {n: (ln.over, ln.low) for n, ln in ctx.state.lanes.items()})
        kept = {name: getattr(TransitionContext, name) for name in ("commit", "spawn", "duplicate", "transfer", "enter")}
        for name in kept:
            setattr(TransitionContext, name, lambda *a, _n=name, **k: seen.append(_n))
        try:
            real(self, ctx)
            calls.append(1)
        finally:
            for name, f in kept.items():
                setattr(TransitionContext, name, f)
        assert before == (list(ctx.state.fresh), [(d.to, list(d.scope)) for d in ctx.state.delegations],
                          [p.status for p in ctx.state.prompts], {n: (ln.over, ln.low) for n, ln in ctx.state.lanes.items()})

    monkeypatch.setattr(UserSession, "upkeep", watched)
    t.put(t.s.r, P.Call(1, {"op": "whatever"}))         # an answer owed: K sends it
    t.inputs = [numbered("frobnicate", k) for k in range(1, 200)] + [numbered("revoke", 200, to="bob")]
    t.trace = []
    t.settle()
    assert len(calls) >= len(t.trace) and seen == [] and [m.out for m in t.at_peer(t.s.r, P.Reply)] == [P.refused("unknown_op")]
    assert t.s.delegations == [] and t.s.fresh == []
    selector_only_bookkeeping(t)


def test_a_revocation_applies_from_the_next_request_after_intake():
    """``INTAKE`` applies the revocation the intake recorded and clears ``fresh``, in its own commit; until then no input is
    taken (none is judged against a mark of an earlier commit). The Worker lost before ``INTAKE``'s commit: applied from
    the same marks; lost after it: the next activation judges with the revocation."""
    n = session()
    n.inputs = [numbered("delegate", 0, to="bob", scope=["task", "reserve"])]
    n.settle()
    n.inputs = [req("reserve", "bob", lane="b" * 32, at=2048)]
    n.settle()
    n.inputs = [numbered("revoke", 1, to="bob", scope=["task"]), numbered("task", 2048, "b" * 32, "bob", text="x")]
    c = n.step()                                        # the intake: SELECT enters INTAKE
    assert len(c.inputs) == 2 and n.s.step is Step.INTAKE and n.s.fresh
    assert "2048" in n.s.requests and [(d.to, d.scope) for d in n.s.delegations] == [("bob", ["reserve", "task"])]
    n.inputs = [numbered("task", 2049, "b" * 32, "bob", text="y")]
    lost(n)                                             # lost before INTAKE's commit: nothing applied
    assert n.s.step is Step.INTAKE and [(d.to, d.scope) for d in n.s.delegations] == [("bob", ["reserve", "task"])]
    c = n.step()                                        # INTAKE's commit takes no input
    assert c.inputs == () and n.s.fresh == [] and [(d.to, d.scope) for d in n.s.delegations] == [("bob", ["reserve"])]
    assert n.s.step is Step.SELECT                      # lost after it: a new Worker goes on from here
    refused = n.s.refused
    n.settle()
    assert "2049" not in n.s.requests and n.s.refused == refused + 1


def test_a_prompt_whose_asker_left_is_withdrawn_by_its_own_state():
    """R4: the asker gives ι back with a response dispatched on it; ``WITHDRAW`` alone settles the prompt ``withdrawn``,
    and the response observes it."""
    t = traced(session())
    iota = t.end(7, "UI")
    t.put(iota, P.Prompt("go on?", responders=["alice"]))
    t.settle()
    [p] = t.s.prompts
    t.inputs = [numbered("respond", 1024, CTRL, prompt=user_.prompt_id(p.iota), answer="yes")]
    t.settle()
    assert t.s.prompts[0].sent == 1024 and t.s.requests["1024"].status.value == "dispatched"
    t.back(iota)                                        # the asker is gone: ι is wholly U's
    t.trace = []
    t.settle()
    first = next((b, c) for b, c, _ in t.trace if c.states[-1].prompts and c.states[-1].prompts[0].status == "withdrawn")
    assert first[0] is Step.WITHDRAW
    from entelia_session.state import observation
    assert observation(t.s, t.s.requests["1024"]) == {"status": "withdrawn"}
    selector_only_bookkeeping(t)


def test_a_finished_lane_is_dropped_after_its_acknowledging_commit():
    """R5: the release that finishes a lane is committed with the lane (its ``by`` and ``low`` the acknowledgement);
    ``DROP_LANES`` marks it ``over`` in a later commit and removes it in the one after; lost between, the ``over`` lane
    is removed at the next entry."""
    t = traced(session())
    t.inputs = [numbered("frobnicate", 0)]
    t.settle()
    t.inputs = [req("release", lane=LANE, below=1024)]
    t.trace = []
    t.settle()
    lanes = [(b, c.states[-1].lanes.get(LANE)) for b, c, _ in t.trace]
    released = next(i for i, (_, ln) in enumerate(lanes) if ln is not None and ln.low == ln.to)
    assert lanes[released][0] is Step.SELECT and not lanes[released][1].over and lanes[released][1].by == "alice"
    assert lanes[released + 1][0] is Step.DROP_LANES and lanes[released + 1][1].over
    assert lanes[released + 2][0] is Step.DROP_LANES and lanes[released + 2][1] is None
    assert LANE not in t.s.lanes and CTRL in t.s.lanes
    selector_only_bookkeeping(t)


def test_check_and_record_of_an_effect_are_sent_by_their_own_states():
    """An effect whose target ended: ``SETTLE`` sends ``check_effect`` only; the answer is the decision, committed by
    its handler; ``RECORD`` sends ``record_resolution`` in a later activation. The Worker lost before and after each
    commit: each call goes out once."""
    n = session()
    tool = n.end(5, "TOOL")
    n.s = replace(n.s, effects=[user_.Unresolved("x1", None, "sandbox", None, end=tool)])
    t = traced(n)
    t.inputs = [numbered("resolve", 1024, CTRL, call_id="x1", disposition="happened")]
    t.step()                                            # the intake
    while t.s.step is not Step.SETTLE:
        t.step()
    lost(t)                                             # lost before SETTLE's commit
    assert t.at_peer(tool) == []
    t.trace = []
    c = t.step()
    assert t.trace[0][0] is Step.SETTLE and sent(c) == ["call:check_effect"] and t.s.step is Step.SELECT
    t.settle()                                          # lost after it: nothing is sent again
    [check] = t.at_peer(tool)
    assert check.req["op"] == "check_effect" and check.req["call_id"] == "x1"
    t.put(tool, P.Reply(check.key, check.req, P.ok({"allowed": True, "basis": "ledger", "at": 1})))
    t.trace = []
    while t.s.step is not Step.RECORD:
        c = t.step()
        assert "call:record_resolution" not in sent(c)
    reading = [c for _, c, _ in t.trace if any(isinstance(st, Read) for st in c.steps)]
    assert reading and t.s.effects[0].decision is not None and P.outcome(t.s.requests["1024"].out) == "ok"
    lost(t)                                             # lost before RECORD's commit
    assert t.at_peer(tool) == []
    t.trace = []
    c = t.step()
    assert t.trace[0][0] is Step.RECORD and sent(c) == ["call:record_resolution"]
    t.settle()                                          # lost after it: told once
    [record] = t.at_peer(tool)
    assert record.req == {"op": "record_resolution", "call_id": "x1", "resolution": t.s.effects[0].decision}
    t.put(tool, P.Reply(record.key, record.req, P.ok({})))
    t.settle()
    assert t.s.effects == []
    p = UserSession()
    s = replace(t.s, step=Step.SETTLE)
    asked = replace(s, calls={99: Pending(tool, {"op": "record_resolution"}, user_.For.RECORD, "x1")}, next_key=100)
    assert not p.check(s, asked) and p.check(replace(s, step=Step.RECORD), asked)


def test_an_interaction_refused_by_its_descriptor_is_bad_target_and_nothing_is_spawned():
    """session.md change 2: the Interaction's probe initialization (its ``parent``) is checked as the target's is; its
    descriptor refusing it, the derived ends go back, nothing is spawned, and the start is answered ``bad_target``."""
    n = Net(UserSession(), None)
    r, files = n.end(1, "R"), n.end(2, "WS")
    n.s = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc-0", r=r, scoped={"files": files},
                       target={"type": "std.agent", "interaction": "std.registry"})     # takes no ``parent``
    n.inputs = [req("reserve", lane=LANE, at=0)]
    n.settle()
    n.inputs = [numbered("task", 0, text="go")]
    n.settle()
    [derive] = n.at_peer(files)
    e = n.end(10, "WS")
    n.put(files, P.Reply(derive.key, derive.req, P.ok({"ep": P.ref(e)})))
    n.settle()
    assert n.s.requests["0"].out == P.refused("bad_target") and n.s.requests["0"].own
    assert n.kids == [] and n.s.conversations == {} and n.own[e] == "WS"


def test_a_session_service_of_a_provider_type_is_refused():
    """session.md change 1: a Provider is never a ``session`` service (``session_provider_type``): it would be outside
    the managed tree and miss the operator's withdrawals. The same Provider, ``provisioned`` by ``prov`` of a managed
    ``std.provider``, is a configuration."""
    p = SessionProvider()
    box = {"name": "sandbox", "kind": "session", "type": "std.provider", "init": {"policies": {}}}
    assert "session_provider_type" in sp_.services_error([box], {})
    assert not p.check(None, SessionsState(services=[box]))
    provisioned = {"name": "sandbox", "kind": "provisioned", "grant": "sandboxes", "call": {"op": "prov", "type": "std.provider"}}
    assert sp_.services_error([provisioned], {"sandboxes": None}) is None
    assert p.check(None, SessionsState(services=[{"name": "ui", "kind": "session", "type": "std.ui"}]))
