"""The Session Provider's and the User Session's reference implementation (docs/spec/executors/session.md Part II):
the handler rows and state functions the 26–28 December decisions added, each run one commit at a time with a new
Worker for every commit (``translate``: the Worker dies right after its commit), so every commit is recovered from.

- Session Provider (II-A): aliases from a counter, the lifetime policy and ``retired_exp``, ``max_open``, a failed
  creation's clean-up (``returning``, the end call, ``held``, ``acknowledge``) and the room for it reserved at admission
  (``held_reserved``), a late answer given back.
- User Session (II-B): a task's ``once`` conversation, ``steer`` / ``configure`` / ``inspect``, ``unknown_op``,
  ``revoke``, ``result_too_large`` as ``ok``, one Interaction per conversation, ``Stop`` to a target that stays and the
  ``ended`` notice published (A8), a later ``end`` that leaves it, the ``admin`` end passed on or given back, the
  committed limits, and a Sandbox's execution end made by ``narrow`` (``lend``)."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from entelia import codec
from entelia.wire import Close, Dup, Endpoint, Init, Payload, Read, Spawn, View, Write, Xfer
from entelia_session import provider as sp_
from entelia_session.provider import SessionProvider, SessionsState
from entelia_session.state import Phase, SessionState, Stage, Step
from entelia_session import user as user_
from entelia_session.user import AdminEnd, Ended, Managed, UserSession
from entelia_std import authz, runtime
from entelia_std import protocol as P

from translated import translate, typed

LANE, CTRL = "0123456789abcdef0123456789abcdef", "c" * 32
OPS = ["task", "open", "message", "stop", "close", "refresh", "resolve", "steer", "configure", "inspect", "respond",
       "delegate", "revoke", "end", "reserve", "release", "lane_close", "file", "frobnicate"]


@pytest.fixture(autouse=True)
def worker(tmp_path):
    (tmp_path / "key").write_text("k")
    runtime.configure({"assertion_key_file": str(tmp_path / "key"), "policy": {"allow": {
        "alice": ["createSession", "use:files", "use:box", "use:m", *[f"session:{op}" for op in OPS], "delegate-to:bob"],
        "bob": ["createSession", "use:m", *[f"session:{op}" for op in OPS]],
        "olga": ["sessions:acknowledge"]}}})
    yield
    runtime.configure({})


# ---- a small world: one program, its peers outside it, ends moved as the Engine moves them ----------------------


class Net:
    """One program (``U`` or ``SP``) and the peers it talks to, which are no programs: the test speaks for them. A spawn
    gives the child's end to a peer named by its type; every commit is made by a new Worker."""

    def __init__(self, program, state) -> None:
        self.p, self.s = program, state
        self.own: dict[Endpoint, str] = {}
        self.inc: dict[Endpoint, Payload] = {}
        self.inputs: list[bytes] = []
        self.kids: list[tuple[Endpoint, str, dict]] = []    # (the program's end, the child's type, its initial state)
        self.commits: list = []
        self.x = 0

    def end(self, i: int, peer: str, mine: str = "me") -> Endpoint:
        e = Endpoint(Init(i), "+")
        self.own[e], self.own[e.dual], self.inc[e], self.inc[e.dual] = mine, peer, Payload(), Payload()
        return e

    def put(self, e: Endpoint, m) -> None:
        """``m`` written by the peer holding ``e.dual``, to the holder of ``e``."""
        self.inc[e] = self.inc[e] + m.payload()

    def back(self, e: Endpoint) -> None:
        """The peer holding ``e.dual`` gives it back over itself."""
        self.own[e.dual] = self.own[e]

    def at_peer(self, e: Endpoint, cls=P.Call) -> list:
        """The messages of ``cls`` waiting at the peer of the program's end ``e``, taken."""
        got = [v for m, n in self.inc[e.dual].items() for v in [cls.from_bytes(m)] * n if type(v) is cls]
        self.inc[e.dual] = Payload()
        return got

    def view(self) -> View:
        return View(typed(self.p, self.s), {e: self.inc[e] for e, o in self.own.items() if o == "me"})

    def step(self):
        if self.s is None:                              # it terminated
            return None
        self.x += 1
        c = translate(self.p, self.view(), x=self.x, n=0, inputs=list(enumerate(self.inputs)))
        if c.kind != "step":
            return None
        taken = set(c.inputs)
        self.inputs = [b for i, b in enumerate(self.inputs) if i not in taken]
        for st in c.steps:
            if isinstance(st, Write) and st.ep.dual in self.own:
                self.inc[st.ep.dual] = self.inc[st.ep.dual] + st.value
            elif isinstance(st, Read):
                self.inc[st.ep] = st.rest
            elif isinstance(st, Dup):
                e = Endpoint(st.chan, st.sign)
                self.own[e], self.inc[e], self.inc[e.dual] = "me", Payload(), Payload()
                self.own[e.dual] = "me" if self.own.get(st.via.dual) == "me" else self.own[st.via.dual]
            elif isinstance(st, Spawn):
                e = Endpoint(st.chan, st.sign)
                t, init = codec.decode_typed(st.init)
                self.own[e], self.inc[e], self.own[e.dual], self.inc[e.dual] = "me", Payload(), f"{t}#{len(self.kids)}", Payload()
                self.kids.append((e, t, init))
            elif isinstance(st, Xfer):
                self.own[st.ep] = self.own[st.via.dual]
            elif isinstance(st, Close):
                for e in (Endpoint(st.chan, "+"), Endpoint(st.chan, "-")):
                    self.own.pop(e, None)
                    self.inc.pop(e, None)
        self.s = c.states[-1]
        self.commits.append(c)
        return c

    def settle(self, limit: int = 100) -> list:
        made = []
        for _ in range(limit):
            c = self.step()
            if c is None:
                return made
            made.append(c)
        raise AssertionError("did not settle")

    def kid(self, t: str) -> list[Endpoint]:
        return [e for e, k, _ in self.kids if k == t]


# ---- the Session Provider ------------------------------------------------------------------------------------


def create(sid: str, sub: str = "alice", ttl: float = 60.0) -> bytes:
    return json.dumps({"op": "createSession", "session": sid, "assertion": authz.identity().mint(sub, "sessions", ttl, session=sid)}).encode()


def acknowledge(sid: str, sub: str = "olga") -> bytes:
    return json.dumps({"op": "acknowledge", "session": sid, "assertion": authz.identity().mint(sub, "sessions")}).encode()


def shared_provider(**limits) -> Net:
    n = Net(SessionProvider(), None)
    g = n.end(1, "M")
    n.s = SessionsState(grants={"m": g}, services=[{"name": "m", "kind": "shared", "grant": "m"}], limits={**sp_.LIMITS, **limits})
    return n


def test_aliases_come_from_a_counter_and_a_retired_id_is_never_taken_again():
    """E3 and §9: each admitted session gets ``session.<id>-<n>``, ``n`` never recurring; records leave by the
    lifetime policy (each principal's newest ``keep_created``, all principals' newest ``keep_created_total``), and
    a repeat of a retired id, carrying its original assertion, is refused by ``retired_exp``."""
    n = shared_provider(keep_created=2, keep_created_total=3)
    first = create("aaaaaaaa", ttl=10)
    n.inputs = [first, create("bbbbbbbb", ttl=20), create("cccccccc", ttl=30)]
    n.settle()
    assert {k: (x.status.value, x.alias) for k, x in n.s.sessions.items()} == {
        "bbbbbbbb": ("created", "session.bbbbbbbb-1"), "cccccccc": ("created", "session.cccccccc-2")}
    assert n.s.retired_exp == n.s.sessions["bbbbbbbb"].exp - 10 and n.s.open_count == 0
    assert len(n.kid("std.session")) == 3 and [i["alias"] for _, t, i in n.kids if t == "std.session"] == \
        ["session.aaaaaaaa-0", "session.bbbbbbbb-1", "session.cccccccc-2"]
    refused = n.s.refused
    n.inputs = [first]                                  # its repeat: refused, nothing asked, nothing made
    n.settle()
    assert n.s.refused == refused + 1 and "aaaaaaaa" not in n.s.sessions and len(n.kids) == 6
    n.inputs = [create("dddddddd", "bob", ttl=40), create("eeeeeeee", "bob", ttl=50)]
    n.settle()
    assert sorted(n.s.sessions) == ["cccccccc", "dddddddd", "eeeeeeee"]    # 3 created in all, whoever made them
    assert n.s.sessions["eeeeeeee"].alias == "session.eeeeeeee-4"           # the refused repeat took no number


@pytest.mark.bounds
def test_two_thousand_principals_keep_the_total_of_created_records():
    n = shared_provider(keep_created_total=50, max_open=250)    # a batch at once: none waits for room
    for k in range(0, 2000, 250):
        # each assertion expires a little after the one before: all are made in one second here, and one expiring
        # no later than a retired record's is refused (``exp > retired_exp``)
        n.inputs = [create(f"s{j:07d}", f"user{j}", ttl=60 + j / 4) for j in range(k, k + 250)]
        runtime.configure({**runtime.config(), "policy": {"allow": {f"user{j}": ["createSession", "use:m"] for j in range(2000)}}})
        n.settle(limit=600)
        assert len(n.s.sessions) == 50 and all(x.status.value == "created" for x in n.s.sessions.values())
    assert n.s.next_n == 2000 and n.s.refused == 0


def test_at_max_open_a_creation_is_refused_and_nothing_asked():
    n = Net(SessionProvider(), None)
    g = n.end(1, "W")
    n.s = SessionsState(grants={"w": g}, services=[{"name": "files", "kind": "scoped", "grant": "w", "call": {"op": "narrow"}}],
                        limits={**sp_.LIMITS, "max_open": 2})
    n.inputs = [create("aaaaaaaa"), create("bbbbbbbb"), create("cccccccc")]
    n.settle()
    assert sorted(n.s.sessions) == ["aaaaaaaa", "bbbbbbbb"] and n.s.refused == 1 and n.s.open_count == 2
    assert len(n.at_peer(g)) == 2


def sandbox_provider(**limits) -> tuple[Net, Endpoint, Endpoint]:
    """A provisioned Sandbox bound to a Workspace end, with an end call (``dispose``): a failure may owe it."""
    n = Net(SessionProvider(), None)
    box, ws = n.end(1, "BOXES"), n.end(2, "WS")
    n.s = SessionsState(grants={"boxes": box, "ws": ws}, limits={**sp_.LIMITS, **limits}, services=[
        {"name": "box", "kind": "provisioned", "grant": "boxes", "call": {"op": "prov"}, "end": {"op": "dispose"}, "lend": {"op": "narrow"},
         "bind": {"op": "bind", "field": "ws", "grant": "ws", "call": {"op": "narrow", "prefix": "/users/{principal}"}}}])
    return n, box, ws


def fail_one(n: Net, box: Endpoint, ws: Endpoint, i: int, dispose: dict | None) -> tuple[Endpoint, Endpoint]:
    """The Sandbox is made (handover end ``g``), its Workspace end comes, the ``bind`` is refused (B6: the
    Workspace end comes back with it): the session fails, owing ``dispose`` through ``g``."""
    [prov] = [c for c in n.at_peer(box)]
    g, w = n.end(100 + i, f"box{i}"), n.end(200 + i, "WS")
    n.put(box, P.Reply(prov.key, prov.req, P.ok({"ep": P.ref(g)})))
    [narrow] = n.at_peer(ws)
    n.put(ws, P.Reply(narrow.key, narrow.req, P.ok({"ep": P.ref(w)})))
    n.settle()
    [bind] = n.at_peer(g)
    assert bind.req == {"op": "bind", "ws": P.ref(w)} and n.own[w] == f"box{i}"
    n.own[w] = "me"                                     # refused, and the end it carried sent back with the answer
    n.put(g, P.Reply(bind.key, bind.req, P.refused("not_bindable")))
    n.settle()
    assert n.own[w] == "WS"                             # given back to its own service
    if dispose is not None:
        [d] = n.at_peer(g)
        assert d.req == {"op": "dispose"}
        n.put(g, P.Reply(d.key, d.req, dispose))
        n.settle()
    return g, w


@pytest.mark.parametrize("answer", [P.UNCERTAIN, P.refused("busy"), None], ids=["uncertain", "refused", "never"])
def test_a_failed_creation_is_held_until_its_end_call_says_ok_or_the_operator_acknowledges(answer):
    """A7: the end call is sent once through the handover end; answered other than ``ok`` (or not at all) the record
    stays ``held``, and ``acknowledge`` is refused while the call is out and clears it after."""
    n, box, ws = sandbox_provider()
    n.inputs = [create("aaaaaaaa")]
    n.settle()
    assert (n.s.open_count, n.s.held_reserved) == (1, 1)
    g, _ = fail_one(n, box, ws, 0, answer)
    x = n.s.sessions["aaaaaaaa"]
    assert (x.status.value, x.held, x.why, n.s.held_count, n.s.held_reserved) == ("failed", True, "box: not_bindable", 1, 0)
    n.inputs = [acknowledge("aaaaaaaa", "alice")]       # not an operator
    n.settle()
    assert n.s.sessions["aaaaaaaa"].held and n.s.refused == 1
    if answer is None:                                  # the call is out: the end stays, and no acknowledge is taken
        assert "aaaaaaaa" in n.s.making and n.own[g] == "me"
        n.inputs = [acknowledge("aaaaaaaa")]
        n.settle()
        assert n.s.sessions["aaaaaaaa"].held and n.s.refused == 2
        return
    assert x.cleanup == {"box": answer} and "aaaaaaaa" not in n.s.making and n.own[g] == "box0"    # given back
    assert n.at_peer(g) == []                           # never a second dispose, whatever Worker came after
    n.inputs = [acknowledge("aaaaaaaa")]
    n.settle()
    x = n.s.sessions["aaaaaaaa"]
    assert (x.held, x.acknowledged_by, n.s.held_count) == (False, "olga", 0)


def test_a_failed_creation_whose_end_call_says_ok_leaves_nothing_held():
    n, box, ws = sandbox_provider()
    n.inputs = [create("aaaaaaaa")]
    n.settle()
    fail_one(n, box, ws, 0, P.ok({"disposed": True}))
    x = n.s.sessions["aaaaaaaa"]
    assert (x.held, x.cleanup, n.s.held_count, n.s.held_reserved, n.s.open_count) == (False, {"box": P.ok({"disposed": True})}, 0, 0, 0)


def test_held_records_never_exceed_keep_held_even_if_every_creation_in_progress_fails():
    """26 December: the clean-up room is reserved at admission. With ``keep_held`` 3, three creations in progress
    take every place; a fourth is refused; all three fail with uncertain end calls: 3 held, never more; an
    ``acknowledge`` frees a place again."""
    n, box, ws = sandbox_provider(keep_held=3)
    n.inputs = [create(f"s{k:07d}") for k in range(4)]
    n.settle()
    assert len(n.s.sessions) == 3 and n.s.refused == 1 and n.s.held_reserved == 3
    for prov in n.at_peer(box):
        n.put(box, P.Reply(prov.key, prov.req, P.refused("no_room")))       # the Sandbox is never made
    n.settle()
    assert n.s.held_reserved == 3 and len(n.s.making) == 3                  # their Workspace calls are still out
    for narrow in n.at_peer(ws):
        n.put(ws, P.Reply(narrow.key, narrow.req, P.refused("out_of_scope")))
    n.settle()
    assert (n.s.held_count, n.s.held_reserved, n.s.open_count, n.s.making) == (0, 0, 0, {})  # nothing was owed: none held
    n.inputs = [create(f"t{k:07d}") for k in range(3)]
    n.settle()
    for k in range(3):
        n.inputs = []
        sid = f"t{k:07d}"
        assert n.s.held_count + n.s.held_reserved <= 3
    for k, prov in enumerate(n.at_peer(box)):
        g = n.end(300 + k, f"box{k}")
        n.put(box, P.Reply(prov.key, prov.req, P.ok({"ep": P.ref(g)})))
    n.settle()
    for k, narrow in enumerate(n.at_peer(ws)):
        n.put(ws, P.Reply(narrow.key, narrow.req, P.refused("out_of_scope")))
    n.settle()
    disposes = [(g, d) for g in [e for e in n.own if n.own.get(e) == "me" and n.own.get(e.dual, "").startswith("box")]
                for d in n.at_peer(g)]
    assert len(disposes) == 3 and n.s.held_count == 3 and n.s.held_reserved == 0
    for g, d in disposes:
        n.put(g, P.Reply(d.key, d.req, P.UNCERTAIN))
    n.settle()
    assert n.s.held_count == 3 and not n.s.making
    n.inputs = [create("u0000000")]
    n.settle()
    assert "u0000000" not in n.s.sessions                                   # no room left for its clean-up
    n.inputs = [acknowledge("t0000000"), create("u0000001"), create("u0000002")]
    n.settle()
    assert n.s.sessions["u0000001"].status.value == "asking" and "u0000002" not in n.s.sessions   # one place freed
    assert (n.s.held_count, n.s.held_reserved) == (2, 1)


def test_an_unknown_admin_grant_is_no_configuration():
    p = SessionProvider()
    assert not p.check(None, SessionsState(target={"type": "std.agent", "admin": "nobody"}))
    assert p.check(None, SessionsState(target={"type": "std.agent"}))


def test_a_lent_service_stays_with_the_session_and_is_its_closer():
    """A provisioned service with ``lend`` (a Sandbox): its handover end, the management end, goes to ``U`` (scoped,
    and the closer's end itself), never to ``R`` and never as a plain duplicate."""
    n, box, ws = sandbox_provider()
    n.inputs = [create("aaaaaaaa")]
    n.settle()
    [prov] = n.at_peer(box)
    g, w = n.end(100, "box0"), n.end(200, "WS")
    n.put(box, P.Reply(prov.key, prov.req, P.ok({"ep": P.ref(g)})))
    [narrow] = n.at_peer(ws)
    n.put(ws, P.Reply(narrow.key, narrow.req, P.ok({"ep": P.ref(w)})))
    n.settle()
    [bind] = n.at_peer(g)
    n.put(g, P.Reply(bind.key, bind.req, P.ok({})))
    n.settle()
    [(u, _, init)] = [k for k in n.kids if k[1] == "std.session"]
    [(_, _, reg)] = [k for k in n.kids if k[1] == "std.registry"]
    assert reg["table"] == {} and init["scoped"] == {"box": P.ref(g)} and init["lend"] == {"box": {"op": "narrow"}}
    assert init["closers"]["box"]["end"] == P.ref(g) and init["limits"] == {} and n.own[g] == "std.session#1"


# ---- the User Session -----------------------------------------------------------------------------------------


def req(op: str, who: str = "alice", **x) -> bytes:
    return json.dumps({"op": op, **x, "assertion": authz.identity().mint(who, "session.cccccccc-0")}).encode()


def numbered(op: str, seq: int, lane: str = LANE, who: str = "alice", **x) -> bytes:
    return req(op, who, lane=lane, seq=seq, **x)


def session(**fields) -> Net:
    """``U`` with a registry, its lanes granted: a work lane at 0, a control lane at 1024."""
    n = Net(UserSession(), None)
    r = n.end(1, "R")
    n.s = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc-0", r=r, **fields)
    n.inputs = [req("reserve", lane=LANE, at=0), req("reserve", lane=CTRL, at=1024, kind="control")]
    n.settle()
    assert set(n.s.lanes) == {LANE, CTRL}
    return n


def done(n: Net, seq: int) -> dict | None:
    r = n.s.requests.get(str(seq))
    return r.out if r is not None and r.status is Stage.DONE else None


def target(n: Net) -> tuple[str, Endpoint]:
    [(c, conv)] = [(c, v) for c, v in n.s.conversations.items() if v.end is not None]
    return c, conv.end


def test_a_task_is_a_conversation_that_stop_steer_and_inspect_reach():
    """§4.3: a task gets a ``once`` conversation, and its own Interaction; ``stop``, ``steer`` and ``inspect`` (control
    lane) reach it while it runs; its answer closes it; once the target's end is back its Interaction is stopped, and
    once that is gone and the entries released, the conversation goes."""
    n = session()
    n.inputs = [numbered("task", 0, text="go")]
    n.settle()
    c, a = target(n)
    conv = n.s.conversations[c]
    assert conv.once and conv.ui is not None and n.kid("std.ui") == [conv.ui]
    [(_, _, init)] = [k for k in n.kids if k[1] == "std.agent"]
    assert set(init["tools"]) == {"interaction"} and n.own[P.ep(init["tools"]["interaction"]).dual] == "std.ui#0"
    n.inputs = [numbered("stop", 1024, CTRL, conversation=c), numbered("steer", 1025, CTRL, conversation=c, text="faster"),
                numbered("inspect", 1026, CTRL, conversation=c)]
    n.settle()
    calls = {m.req["op"]: m for m in n.at_peer(a)}
    assert set(calls) == {"task", "stop", "steer", "inspect"} and calls["steer"].req == {"op": "steer", "text": "faster"}
    progress = P.ok({"progress": {"status": "working", "summary": "half", "through": 3}})
    for op, out in (("stop", P.ok({})), ("steer", P.ok({})), ("inspect", progress), ("task", P.ok({"text": "done"}))):
        n.put(a, P.Reply(calls[op].key, calls[op].req, out))
    n.back(a)                                           # it answered its task and gave its end back
    n.settle()
    assert [done(n, s) for s in (0, 1024, 1025, 1026)] == [P.ok({"text": "done"}), P.ok({}), P.ok({}), progress]
    conv = n.s.conversations[c]
    assert conv.end is None and conv.status == "closed" and conv.ui_stopped and n.at_peer(conv.ui, P.Stop)
    n.back(conv.ui)                                     # the Interaction ends
    n.inputs = [req("release", lane=LANE, below=1), req("release", lane=CTRL, below=1027)]
    n.settle()
    assert n.s.conversations == {} and n.s.requests == {}


def test_configure_is_checked_against_the_targets_overrides_and_unknown_ops_are_named():
    n = session(target={"type": "std.agent", "overrides": {"limits": {"type": "object"}}})
    n.inputs = [numbered("open", 0)]
    n.settle()
    c, a = target(n)
    n.inputs = [numbered("configure", 1, conversation=c, settings={"approve": []}),
                numbered("configure", 2, conversation=c, settings={"limits": {"turns": 3}}),
                numbered("frobnicate", 3), numbered("configure", 4, conversation="nope", settings={})]
    n.settle()
    assert done(n, 1) == P.refused("not_settable: approve") and done(n, 3) == P.refused("unknown_op")
    assert done(n, 4) == P.refused("unknown_conversation")
    [cfg] = [m for m in n.at_peer(a) if m.req["op"] == "configure"]
    assert cfg.req == {"op": "configure", "settings": {"limits": {"turns": 3}}}


def test_a_revocation_holds_from_the_next_commit():
    """§3: ``revoke`` removes the named operations from ``to``'s delegations with a delegation's timing: an input taken
    with it is still authorized by the commit's view; the next one is not."""
    n = session()
    n.inputs = [numbered("delegate", 0, to="bob", scope=["task", "reserve"])]
    n.settle()
    n.inputs = [req("reserve", "bob", lane="b" * 32, at=2048)]
    n.settle()
    n.inputs = [numbered("revoke", 1, to="bob", scope=["task"]), numbered("task", 2048, "b" * 32, "bob", text="x")]
    n.settle()
    assert done(n, 1) == P.ok({"revoked": ["task"]}) and "2048" in n.s.requests
    assert [(d.to, d.scope) for d in n.s.delegations] == [("bob", ["reserve"])]
    refused = n.s.refused
    n.inputs = [numbered("task", 2049, "b" * 32, "bob", text="y")]
    n.settle()
    assert "2049" not in n.s.requests and n.s.refused == refused + 1


def test_an_answer_above_its_room_is_ok_and_says_so():
    """§5: the request was carried out; its answer could not be kept: ``ok {result_too_large}``, U's own."""
    n = session()
    n.inputs = [numbered("open", 0)]
    n.settle()
    c, a = target(n)
    n.inputs = [numbered("message", 1, conversation=c, text="hi")]
    n.settle()
    [m] = [m for m in n.at_peer(a) if m.req["op"] == "message"]
    n.put(a, P.Reply(m.key, m.req, P.ok({"text": "z" * (1 << 20)})))
    n.settle()
    out = done(n, 1)
    assert n.s.requests["1"].own and set(out["ok"]) == {"result_too_large"} and out["ok"]["result_too_large"]["bytes"] > 1 << 20


def opened_and_ending(n: Net) -> tuple[str, Endpoint]:
    n.inputs = [numbered("open", 0)]
    n.settle()
    c, a = target(n)
    n.inputs = [numbered("end", 1024, CTRL)]
    n.settle()
    [close] = [m for m in n.at_peer(a) if m.req["op"] == "close"]
    n.put(a, P.Reply(close.key, close.req, P.ok({})))   # it answers close, and keeps its ends
    n.settle()
    return c, a


def test_a_target_that_answers_close_and_stays_is_stopped_and_its_ending_result_published():
    """§4.4 ``Stop`` and A8: ``end`` is answered naming the conversation ``stopping``; that entry is not released
    until it ends; its ``ended`` notice is published in the conversation's record, its unknown effect listed; once its
    end is back a later ``end`` reports ``{ended}``."""
    n = session()
    c, a = opened_and_ending(n)
    assert n.at_peer(a, P.Stop) and n.s.conversations[c].stopping
    assert done(n, 1024) == P.ok({"cleanup_required": {"conversations": {c: "stopping"}}}) and n.s.requests["1024"].names == [c]
    n.inputs = [req("release", lane=CTRL, below=1025)]
    n.settle()
    assert "1024" in n.s.requests                       # not settled while it is stopping
    n.put(a, Ended(leftovers={"sandbox": "a runtime"}, unknown=[{"call_id": "x1", "what": {"tool": "sandbox"}}], resolvers=[]))
    n.settle()
    assert n.s.leftovers[c] == {"leftovers": {"sandbox": "a runtime"}, "unknown": 1}
    assert [(e.call_id, e.conversation, e.tool) for e in n.s.effects] == [("x1", c, "sandbox")]
    n.back(a)
    n.settle()
    conv = n.s.conversations[c]
    assert conv.end is None and not conv.stopping
    n.inputs = [numbered("end", 1025, CTRL)]
    n.settle()
    assert done(n, 1025) == P.ok({"cleanup_required": {"conversations": {c: {"ended": {"leftovers": {"sandbox": "a runtime"}, "unknown": 1}}}}})


def test_a_later_end_leaves_a_target_that_stays():
    n = session()
    c, a = opened_and_ending(n)
    n.inputs = [numbered("end", 1025, CTRL)]
    n.settle()
    assert done(n, 1025) == P.ok({"cleanup_required": {"conversations": {c: "left"}}})
    assert n.own[a] == n.own[a.dual] and n.s.spawned == [] and not n.s.conversations[c].stopping   # our spawn end went back
    n.back(n.s.conversations[c].ui) if n.s.conversations[c].ui is not None else None
    n.inputs = [req("release", lane=CTRL, below=1026), req("release", lane=LANE, below=1)]
    n.settle()
    assert n.s.requests == {} and n.s.phase in (Phase.LEAVING, Phase.ENDING)


def test_an_admin_end_asked_for_goes_to_the_managing_party_and_an_unasked_one_back():
    """C2: with ``admin_to``, a target whose descriptor takes ``admin`` is asked for a separate one, which is passed on
    unused with ``managed``; one not asked for goes back to the target over itself."""
    n = Net(UserSession(), None)
    r, m = n.end(1, "R"), n.end(2, "MGR")
    n.s = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc-0", r=r, admin_to=m)
    n.inputs = [req("reserve", lane=LANE, at=0)]
    n.settle()
    n.inputs = [numbered("open", 0)]
    n.settle()
    c, a = target(n)
    [(_, _, init)] = [k for k in n.kids if k[1] == "std.agent"]
    # the standard Agent's descriptor takes ``admin`` (agent.md I.4.7): it is asked for a separate one
    assert init["admin"] == "separate" and n.s.conversations[c].admin_asked
    x, y = n.end(50, "std.agent#1", mine="me"), n.end(51, "std.agent#1", mine="me")
    n.put(a, AdminEnd(end=P.ref(x)))
    n.put(a, AdminEnd(end=P.ref(y)))                  # a second one was not asked for
    n.settle()
    assert n.own[x] == "MGR" and n.own[y] == "std.agent#1" and n.s.handovers == [] and n.s.strays == 1
    [said] = n.at_peer(m, Managed)
    assert (said.session, said.conversation, said.principal, said.end) == ("cccccccc", c, "alice", P.ref(x))


def test_a_sandbox_execution_end_is_made_by_narrow_for_each_target():
    """``lend``: each target gets the end the Sandbox makes by ``narrow`` through ``U``'s management end."""
    n = Net(UserSession(), None)
    r, g = n.end(1, "R"), n.end(2, "BOX")
    n.s = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc-0", r=r, scoped={"sandbox": g},
                       lend={"sandbox": {"op": "narrow"}}, descs={"sandbox": {"kind": "sandbox"}})
    n.inputs = [req("reserve", lane=LANE, at=0), numbered("task", 0, text="run")]
    n.settle()
    n.inputs = [numbered("task", 0, text="run")]
    n.settle()
    [narrow] = n.at_peer(g)
    assert narrow.req == {"op": "narrow"}
    e = n.end(60, "BOX")
    n.put(g, P.Reply(narrow.key, narrow.req, P.ok({"ep": P.ref(e)})))
    n.settle()
    [(_, _, init)] = [k for k in n.kids if k[1] == "std.agent"]
    assert init["tools"]["sandbox"] == P.ref(e) and n.own[e] == "std.agent#1"


def test_two_workers_with_different_configured_limits_decide_alike():
    """§9: ``U`` reads its committed ``limits``, never the Worker's configuration."""
    outs = []
    for configured in ({"entries": 2}, {"entries": 4096}):
        runtime.configure({**runtime.config(), "session_limits": configured})
        n = session(limits={"entries": 8, "control_headroom": 2})
        n.inputs = [numbered("frobnicate", k) for k in range(8)]
        n.settle()
        outs.append(sorted(n.s.requests))
    assert outs[0] == outs[1] == [str(k) for k in range(6)]


def test_a_prompt_that_comes_after_the_session_stopped_is_withdrawn_and_given_back():
    n = Net(UserSession(), None)
    n.s = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc-0", phase=Phase.ENDED, step=Step.ENDED)
    iota = n.end(7, "UI")
    n.put(iota, P.Prompt("late?"))
    n.settle()
    assert n.own[iota] == "UI" and n.s is None          # given back, and it ended


# ---- the races of §7 ---------------------------------------------------------------------------------------------


def test_inputs_taken_before_join_wait_in_the_record_like_any_other():
    """§7 creation race: the gateway may send inputs from the commit that made ``U``; ``U`` takes them before it has
    joined ``R``, ``member`` goes once, and the task is carried out."""
    n = Net(UserSession(), None)
    r = n.end(1, "R")
    n.s = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc-0", r=r)
    assert n.s.step is Step.JOIN
    n.inputs = [req("reserve", lane=LANE, at=0)]
    c = n.step()
    assert len(c.inputs) == 1 and LANE in n.s.lanes and len(n.at_peer(r, P.Member)) == 1
    n.inputs = [numbered("task", 0, text="go")]
    n.settle()
    assert n.at_peer(r, P.Member) == [] and n.kid("std.agent") and n.s.requests["0"].status is Stage.DISPATCHED


def test_a_start_accepted_with_end_is_made_and_then_closed_with_the_others():
    """§7 ending race: a ``task`` accepted in the commit of ``end`` is carried out: its target is made, then sent
    ``close`` like every open conversation."""
    n = session()
    n.inputs = [numbered("task", 0, text="go"), numbered("end", 1024, CTRL)]
    n.settle()
    c, a = target(n)
    assert n.s.phase is Phase.ENDING and {m.req["op"] for m in n.at_peer(a)} == {"task", "close"}


def test_a_call_returned_unread_is_answered_closed_and_a_returned_close_confirms():
    """§7 ending race: the target gives its end back with a relayed call unread: the request is answered own
    ``closed``; a ``close`` returned so confirms the conversation."""
    n = session()
    n.inputs = [numbered("open", 0)]
    n.settle()
    c, a = target(n)
    n.inputs = [numbered("message", 1, conversation=c, text="hi"), numbered("close", 1025, CTRL, conversation=c)]
    n.settle()
    assert n.s.conversations[c].status == "closing"
    n.back(a)                                           # gone, both calls unread
    n.settle()
    assert done(n, 1) == P.refused("closed") and n.s.requests["1"].own
    conv = n.s.conversations[c]
    assert conv.status == "closed" and conv.end is None and conv.close_out is None
