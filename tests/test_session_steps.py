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
