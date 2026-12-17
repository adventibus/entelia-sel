"""SEL-N01 to N10 in process: every order of arrival, a crash after every commit, SEL's own contract checkers
on the whole history. With real Workers and the real ledger: ``test_real.py``."""
import itertools

import pytest
from entelia import codec
from entelia.raw import Endpoint
from entelia.testing.system import Crash, System, crash_everywhere
from entelia.wire import Init
from entelia_std import bounds, effects, runtime
from entelia_std import protocol as P

import agent as A
import tool as T
from agent import Agent, AgentState
from registry import Entry, Phase, Registry, RegistryState
from model import Model
from test_look import CALLS, Files, Ui, build, judged, ledger, new_ledger, types  # noqa: F401


def replies(o):
    return {m.key: m.out for m in o.read(P.Reply)}


# ---- N01 to N03: the Registry's same-commit duties ------------------------------------------------------------

def registry(requests, order, start, admin_end=True, **fields):
    """The requests and a ``Stop``, all there at once. ``order`` permutes the keys (and so the order in which the
    SDK offers the calls), ``start`` rotates where it begins: together, every order."""
    s = System([Registry, Model])
    s.keep = True
    a, m, w = s.channel(), s.channel(), s.channel()
    s.add("reg", Registry, RegistryState(table={"model": Entry(m[0])}, admins={a[1]}, members={w[1]}, **fields), [a[1], m[0], w[1]])
    s.add("model", Model, Model.State(), [m[1]])
    s.u, s.a, s.w = s.outside("u", [a[0], w[0]]), a[0], w[0]
    s._right = start
    for key, r in zip(order, requests):
        s.u.send(s.a, P.Call(key, r))
    s.u.send(s.a, P.Stop())
    s.out = {}
    return s


MEMBER = ("is not a member: u has",)       # the member is the test itself
REQUESTS = [{"op": "grantAdmin"}, {"op": "create", "name": "m2", "type": "std.model", "init": {"model": "echo"}}, {"op": "members"}]


@pytest.mark.parametrize("order", list(itertools.permutations(range(3))), ids=str)
@pytest.mark.parametrize("start", range(4))
def test_n01_n02_a_request_beside_stop_is_served_in_its_commit_in_every_order(order, start):
    def drive(s):
        s.run()
        s.out |= replies(s.u)

    def holds(s):
        grant, create, members = (s.out[k] for k in order)
        assert "ok" in grant and create == P.ok() and members == P.ok({"members": [P.ref(s.w.dual)]})
        st = s.state("reg")
        assert st.stopping and st.phase is Phase.OPEN and st.members == {s.w.dual}, "it ends only once its member has left"
        assert P.ep(P.ok_end(grant)).dual in st.admins and "m2" in st.table
        judged(s, MEMBER)
    crash_everywhere(lambda: registry(REQUESTS, order, start), drive, holds)


def test_n03_stop_waits_for_members_and_forwards_then_everything_goes_back():
    """A lookup forwarded upward, a member, and a stop: the answer is still passed on, the records agree in
    every committed state (``judged``), and the registry goes only when the member has left."""
    def b():
        s = System([Registry, Model])
        s.keep = True
        up, a, w = s.channel(), s.channel(), s.channel()
        s.add("reg", Registry, RegistryState(env=up[0], admins={a[1]}, members={w[1]}), [up[0], a[1], w[1]])
        s.u, s.above = s.outside("u", [a[0], w[0]]), s.outside("above", [up[1]])
        s.a, s.w, s.up, s.out, s.told = a[0], w[0], up[1], {}, False
        s.u.send(s.w, P.Call(0, {"op": "resolve", "name": "x", "budget": 2}))
        s.u.send(s.a, P.Stop())
        return s

    def drive(s):
        s.run()
        for m in s.above.read(P.Call):
            assert m.req == {"op": "resolve", "name": "x", "budget": 1}
            s.above.send(s.up, P.Reply(m.key, m.req, P.refused("not_found")))
        s.run()
        s.out |= replies(s.u)
        if 0 in s.out and not s.told:
            assert s.named("std.registry") == ["reg"]
            s.told = True
            s.u.send(s.w, P.Leave())
        s.run()

    def holds(s):
        assert s.out == {0: P.refused("not_found")} and s.named("std.registry") == []
        assert {s.a, s.a.dual, s.w, s.w.dual} <= s.u.endpoints and {s.up, s.up.dual} <= s.above.endpoints
        judged(s, MEMBER)
    crash_everywhere(b, drive, holds)


def test_n03_a_member_moves_between_registries_with_a_crash_after_every_commit():
    def b():
        s = System([Registry, Model])
        s.keep = True
        a, w = s.channel(), s.channel()
        s.add("reg", Registry, RegistryState(admins={a[1]}, members={w[1]}), [a[1], w[1]])
        s.u, s.a, s.w, s.out, s.step = s.outside("u", [a[0], w[0]]), a[0], w[0], {}, 0
        return s

    def drive(s):
        for k, r in enumerate([{"op": "create", "name": "other", "type": "std.registry", "init": {"migration": ["$self"]}, "mig": True},
                               {"op": "migrateOut", "ep": P.ref(s.w.dual), "to": "other"}, {"op": "members"}]):
            if s.step == k:
                s.step += 1
                s.u.send(s.a, P.Call(k, r))
            s.run()
            s.out |= replies(s.u)

    def holds(s):
        assert s.out == {0: P.ok(), 1: P.ok(), 2: P.ok({"members": []})}, s.out
        (other,) = [n for n in s.named("std.registry") if n != "reg"]
        assert s.state(other).members == {s.w.dual} and s.w.dual in s.executors[other].endpoints
        assert s.state("reg").offers == [] and s.state(other).consents == []
        judged(s, MEMBER)
    crash_everywhere(b, drive, holds)


def test_n01_only_an_admin_stops_a_registry():
    s = registry([], (), 0)
    s.u.read(P.Reply)
    s2 = System([Registry, Model])
    a, w = s2.channel(), s2.channel()
    s2.add("reg", Registry, RegistryState(admins={a[1]}), [a[1], w[1]])
    u = s2.outside("u", [a[0], w[0]])
    u.send(w[0], P.Stop())
    s2.run()
    assert not s2.state("reg").stopping and s2.incoming[w[1]], "kept unread"


# ---- N04 to N06: the Tool --------------------------------------------------------------------------------------

def one_tool(*programs, name=Files):
    CALLS.clear()
    new_ledger()
    s = System(programs or [Files])
    s.keep = True
    a, b = s.channel()
    s.add("t", name, name.State(), [b])
    s.u, s.a, s.out = s.outside("u", [a]), a, {}
    return s


def test_n04_no_run_after_release_or_twice():
    """The same calls again at every point, and after the release: nothing is made a second time."""
    def b():
        s = one_tool()
        s.step = 0
        return s

    def drive(s):
        for k in range(s.step, 6):
            s.step = k + 1
            for key in (0, 1):
                s.u.send(s.a, P.Call(key, {"op": "write", "path": str(key)}))
            if k == 3:
                s.u.send(s.a, P.Release(2))
            s.run()
        s.run()

    def holds(s):
        assert len(CALLS) == len(set(CALLS)) and set(CALLS) <= {"0", "1"}, CALLS
        assert all(k.st is T.St.UNCERTAIN for k in s.state("t").record), "what is settled and released is gone"
        judged(s, ("[caller/",))            # it releases keys early and uses them again
    crash_everywhere(b, drive, holds)


class Big(Files):
    type = "t.big"

    def invoke(self, s, req):
        CALLS.append(req["path"])
        return P.ok({"text": "x" * (2 * bounds.result())})


def test_n05_the_stored_answer_is_the_sent_one_bounded_before_both():
    s = one_tool(Big, name=Big)
    sent = []
    for _ in range(2):
        s.u.send(s.a, P.Call(0, {"op": "write", "path": "a"}))
        s.run()
        sent += [m.out for m in s.u.read(P.Reply)]
    assert CALLS == ["a"] and sent[0] == sent[1] == s.state("t").record[0].out and bounds.size(sent[0]) <= bounds.result()
    judged(s)


def test_n06_unknown_effects_are_kept_limited_and_settled_only_by_a_decision(monkeypatch):
    monkeypatch.setattr(T, "UNRESOLVED", 3)
    s = one_tool()
    for k in range(5):
        s.u.send(s.a, P.Call(k, {"op": "write", "path": "boom"}))
        s.run()
        s.out |= replies(s.u)
    assert [P.outcome(s.out[k]) for k in range(5)] == ["uncertain"] * 3 + ["refused"] * 2
    assert s.out[4] == P.refused("unresolved_effects") and CALLS == ["boom"] * 3, "refused before any intent"
    s.u.send(s.a, P.Release(5))
    s.run()
    assert len(s.state("t").record) == 3, "a release removes none of them"
    cid = P.uncertain_call(s.out[1])

    def ask(key, **req):
        s.u.send(s.a, P.Call(key, req))
        s.run()
        return replies(s.u)[key]
    # it may still complete: nobody may say that it did not happen
    assert ask(10, op="check_effect", call_id=cid, disposition="not_happened")["ok"]["why"] == "may_still_complete"
    assert ask(11, op="check_effect", call_id=cid, disposition="happened")["ok"]["allowed"] is True
    said = {"resolution_id": "r1", "call_id": cid, "disposition": "happened"}
    assert ask(12, op="record_resolution", call_id=cid, resolution=said) == P.ok({"recorded": "r1"})
    assert effects.ledger().row(cid)["resolution"] == said
    assert sum(k.st is T.St.UNCERTAIN for k in s.state("t").record) == 2 and P.outcome(ask(13, op="write", path="a")) == "ok"
    s.u.send(s.a, P.Release(14))
    s.run()
    assert [k.st for k in s.state("t").record] == [T.St.UNCERTAIN] * 2, "settled ones can be released"
    judged(s)


def test_n06_a_crash_at_every_step_of_a_call_is_never_a_second_invocation_nor_a_false_result():
    """Also within the second commit: before the reservation, after it, and after the invocation."""
    for at in ("reserve", "run", "after"):
        s = one_tool()
        real = {"reserve": effects.Call.reserve, "run": effects.Call.run}
        died = []

        def crash(when):
            if when == at and not died:
                died.append(1)
                raise Crash

        def reserve(self):
            crash("reserve")
            out = real["reserve"](self)
            crash("run")
            return out

        def run(self, f, commit):
            out = real["run"](self, f, commit)
            crash("after")
            return out
        with pytest.MonkeyPatch.context() as m:
            m.setattr(effects.Call, "reserve", reserve)
            m.setattr(effects.Call, "run", run)
            s.u.send(s.a, P.Call(0, {"op": "write", "path": "a"}))
            with pytest.raises(Crash):
                s.run()
            s.run()
        (out,) = replies(s.u).values()
        cid = P.uncertain_call(out)
        assert cid and CALLS == (["a"] if at == "after" else []), (at, out, CALLS)
        row = effects.ledger().row(cid)
        assert bool(row.get("never_started")) == (at == "reserve"), "only then can it be said that nothing was sent"
        judged(s)


# ---- N07, N08: Stop and Close at every step ----------------------------------------------------------------------

@pytest.mark.parametrize("op", ["stop", "close"])
@pytest.mark.parametrize("text", ["two", "child", "boom"])
def test_n07_n08_stop_or_close_after_every_commit_then_a_new_turn(text, op):
    """The user says it after each commit of the whole system in turn, so at every step of a subagent's life."""
    s, d = build(text, close=False)
    d(s)
    total = len(s.journal)
    for at in range(total + 1):
        s, d = build(text, close=False)

        def say(act, at=at, s=s, real=s.applied):
            if len(s.journal) == at:
                s.u.send(s.e, P.Call(50, {"op": op}))
            real(act)
        s.applied = say
        if at == 0:
            s.u.send(s.e, P.Call(50, {"op": op}))
        s.run()
        out = replies(s.u)
        assert {0, 50} <= set(out), (at, out)
        if op == "stop":
            s.u.send(s.e, P.Call(60, {"op": "message", "text": "hello"}))
            s.run()
            out |= replies(s.u)
            assert out[60]["ok"]["text"].startswith("done") , (at, out)
            a = s.state("agent")
            assert a.phase is A.Phase.IDLE and not a.work and not a.children and not a.calls and not a.answers, at
            s.u.send(s.e, P.Call(70, {"op": "close"}))
            s.run()
        assert s.named("std.agent") == [] and s.named("std.registry") == ["reg"], (at, "something of a subagent is left")
        assert s.state("reg").members == set() and len(CALLS) == len(set(CALLS)), at
        told = [u for o in out.values() if isinstance(o.get("ok"), dict) for u in o["ok"].get("uncertain", [])]
        if CALLS == ["boom"] and op == "stop":
            assert len(told) + len([1 for m in s.u.read(P.Reply) if "uncertain" in m.out.get("ok", {})]) == 1, "told once"
        judged(s)


def test_n08_a_late_result_stays_with_its_turn():
    s, d = build("two", close=False)
    end = s.state("reg").table["workspace"].end.dual
    s.executors["workspace"].endpoints.discard(end)
    ws = s.outside("ws", [end])
    s.run()
    ends = [e for e in ws.endpoints if s.incoming[e]]
    asked = [(e, m) for e in ends for m in ws.read(P.Call, e)]
    assert len(asked) == 2
    s.u.send(s.e, P.Call(5, {"op": "stop"}))
    s.run()
    s.u.send(s.e, P.Call(6, {"op": "message", "text": "hello"}))
    s.run()
    before = list(s.state("agent").events)
    for e, m in asked:
        ws.send(e, P.Reply(m.key, m.req, P.ok({"written": "late"})))
    s.run()
    late = s.state("agent").events[len(before):]
    assert [(e["kind"], e["turn"], e["late"]) for e in late] == [("result", 0, True)] * 2 and s.state("agent").work == {}
    judged(s)


# ---- N06 at the Agent: a person settles an effect of unknown outcome ----------------------------------------------

def test_an_unknown_effect_is_told_blocks_its_repetition_and_is_settled_once():
    def b():
        s, _ = build("boom", close=False)
        s.got, s.step = {}, 0
        return s

    def drive(s):
        s.run()
        s.got |= replies(s.u)
        cid = s.got[0]["ok"]["uncertain"][0]["call_id"]
        asks = [("message", {"text": "boom"}), ("resolve", {"call_id": cid, "disposition": "not_happened", "by": "u"}),
                ("resolve", {"call_id": cid, "disposition": "happened", "by": "u", "note": "seen"}),
                ("resolve", {"call_id": cid, "disposition": "happened", "by": "u"})]
        for k in range(s.step, len(asks)):
            s.step = k + 1
            s.u.send(s.e, P.Call(k + 1, {"op": asks[k][0], **asks[k][1]}))
            s.run()
            s.got |= replies(s.u)
        s.run()
        s.got |= replies(s.u)

    def holds(s):
        cid = s.got[0]["ok"]["uncertain"][0]["call_id"]
        row = effects.ledger().row(cid)
        assert CALLS.count("boom") <= 1, "never repeated"
        happened = s.got[3]
        if row.get("never_started"):        # the Worker died before it: then it may be said that it did not happen
            assert s.got[2]["ok"]["resolution"]["basis"] == "never_started" and "refused" in happened
        else:
            assert s.got[2] == P.refused("may_still_complete") and happened["ok"]["resolution"]["basis"] == "statement"
        assert s.got[4] in (P.refused("unknown_effect"), P.refused("already_resolved"))
        assert s.state("agent").uncertain == [] and row["resolution"]["by"] == "u"
        judged(s)
    crash_everywhere(b, drive, holds)


@pytest.mark.parametrize("text", ["short", "x" * 200_000], ids=["short", "long"])
@pytest.mark.parametrize("big", [False, True], ids=["small", "big"])
def test_told_is_only_what_is_in_the_message_sent(text, big):
    """A long answer is shortened before any unknown effect is left out; a large request is named by its digest; what
    had no room is told with the next answer; and nothing is taken as told when nobody is there to read it."""
    sent = []

    class Ctx:
        there = False
        state = AgentState(uncertain=[A.Unknown("workspace", {"op": "write", "path": str(i), "text": "y" * (90_000 if big else 10)},
                                                f"digest{i}", f"call{i}") for i in range(40)])

        def owns(self, e):
            return self.there if e == END else False

        def send(self, e, m):
            sent.append(m.out)

    END = Endpoint(Init(0), "+")
    ctx, agent, job = Ctx(), A.Agent(), A.Job(END, 1, {"op": "message", "text": "q"})
    agent.tell_user(ctx, job, {"text": text})
    assert not sent and not any(u.reported for u in ctx.state.uncertain), "nobody was there"
    ctx.there = True
    agent.tell_user(ctx, job, {"text": text})
    named = [u["call_id"] for u in sent[0]["ok"]["uncertain"]]
    assert bounds.size(sent[0]) <= bounds.result() and named == [u.call_id for u in ctx.state.uncertain if u.reported] and len(named) == 40
    assert all(("digest" in u) == ("text" not in u) for u in sent[0]["ok"]["uncertain"])
    agent.tell_user(ctx, job, {"text": text})
    assert "uncertain" not in sent[1]["ok"], "once"
    ctx.state.uncertain = [A.Unknown("s" * 64, {"op": "o" * 64}, "d" * 64, f"{i:064}") for i in range(2_000)]
    while not all(u.reported for u in ctx.state.uncertain):
        agent.tell_user(ctx, job, {"text": text})
        assert bounds.size(sent[-1]) <= bounds.result()
    all_ = [u["call_id"] for out in sent[2:] for u in out["ok"]["uncertain"]]
    assert len(all_) == len(set(all_)) == 2_000 and len(sent) > 3, "in several answers, each once"


def test_at_the_limit_of_unknown_effects_no_tool_is_invoked(monkeypatch):
    monkeypatch.setattr(A, "UNRESOLVED", 1)
    s, d = build("boom", "two", close=False)
    d(s)
    assert CALLS in (["boom"], ["a", "b", "boom"]) and len(s.state("agent").uncertain) == 1
    s.u.send(s.e, P.Call(7, {"op": "message", "text": "two"}))
    s.run()
    refused = [e for e in s.state("agent").events if e["kind"] == "result" and e["content"] == P.refused("unresolved_effects")]
    assert CALLS.count("a") <= 1 and (refused or CALLS == ["a", "b", "boom"])


# ---- who may settle an effect of unknown outcome, after its Agent has ended ------------------------------------------

def unknowns(*paths):
    """A Tool that has been called through ``s.a``, and cannot say what became of each of ``paths``."""
    s = one_tool()
    for k, path in enumerate(paths):
        s.u.send(s.a, P.Call(k, {"op": "write", "path": "boom", "n": path}))
    s.run()
    got = replies(s.u)
    s.key = itertools.count(100)

    def ask(end, op, **req):
        k = next(s.key)
        s.u.send(end, P.Call(k, {"op": op, **req}))
        s.run()
        return replies(s.u)[k]
    s.ask = ask
    return s, [P.uncertain_call(got[k]) for k in range(len(paths))]


SAYS = {"disposition": "happened", "by": "u"}


def settle(s, end, cid):
    return s.ask(end, "record_resolution", call_id=cid, resolution={"resolution_id": "r" + cid, "call_id": cid, **SAYS})


def test_a_resolver_checks_and_settles_the_calls_it_names_and_does_nothing_else():
    s, (a, b) = unknowns("a", "b")
    made = len(CALLS)
    end = P.ep(P.ok_end(s.ask(s.a, "resolver", calls=[a], rights=["check", "settle"])))
    assert end in s.u.endpoints
    for op, req in (("write", {"path": "x"}), ("narrow", {"prefix": "/"})):
        assert s.ask(end, op, **req) == P.refused("not_permitted")
    for op, req in (("check_effect", SAYS), ("record_resolution", {"resolution": {"resolution_id": "r", **SAYS}})):
        assert s.ask(end, op, call_id=b, **req) == s.ask(end, op, call_id="no such call", **req) == P.refused("unknown_call"), "nor does it learn of it"
    assert len(CALLS) == made
    assert s.ask(end, "check_effect", call_id=a, **SAYS)["ok"]["allowed"]
    assert settle(s, end, a) == P.ok({"recorded": "r" + a})
    assert effects.ledger().row(a)["resolution"]["disposition"] == "happened" and effects.ledger().row(b)["resolution"] is None
    s.run()
    assert end in s.u.endpoints and end.dual in s.u.endpoints and s.state("t").resolvers == {}, "used up: it comes back to its holder"


def test_a_resolver_gives_on_no_more_than_it_has():
    s, (a, b) = unknowns("a", "b")
    both = P.ep(P.ok_end(s.ask(s.a, "resolver", calls=[a, b], rights=["check"])))
    ask = lambda end, calls, *rights: s.ask(end, "resolver", calls=calls, rights=list(rights))  # noqa: E731
    assert ask(both, [a], "check", "settle") == ask(both, [a], "settle") == P.refused("not_permitted")
    one = P.ep(P.ok_end(ask(both, [a], "check")))
    assert ask(one, [a, b], "check") == ask(one, [b], "check") == P.refused("unknown_call")
    for end in (both, one):
        assert s.ask(end, "check_effect", call_id=a, **SAYS)["ok"]["allowed"]
        assert settle(s, end, a) == P.refused("not_permitted"), "a monitor decides nothing"
    assert effects.ledger().row(a)["resolution"] is None
    for calls, rights in (([], ["check"]), ([a], []), ([a, a], ["check"]), ([a], ["invoke"]), (a, ["check"]), ([[a]], ["check"])):
        assert s.ask(s.a, "resolver", calls=calls, rights=rights) == P.refused("bad_request")


def test_asking_for_the_same_resolver_again_makes_no_other_channel(monkeypatch):
    s, (a, b) = unknowns("a", "b")
    req = {"op": "resolver", "calls": [a, b], "rights": ["check", "settle"]}
    s.u.send(s.a, P.Call(50, req))
    s.run()
    (first,) = replies(s.u).values()
    s.u.send(s.a, P.Call(50, req))          # the same call: the same answer
    s.run()
    assert replies(s.u) == {50: first}
    assert s.ask(s.a, "resolver", calls=[b], rights=["check"]) == P.refused("already_given")
    assert len(s.state("t").resolvers) == 1
    monkeypatch.setattr(T, "RESOLVERS", 1)
    assert s.ask(P.ep(P.ok_end(first)), "resolver", calls=[b], rights=["check"]) == P.refused("too_many_resolvers")
    s.u.give(P.ep(P.ok_end(first)), via=P.ep(P.ok_end(first)))      # given back: the right is gone, the effect is not
    s.run()
    assert s.state("t").resolvers == {} and len([k for k in s.state("t").record if k.st is T.St.UNCERTAIN]) == 2


def test_a_resolver_is_made_whole_or_not_at_all():
    """A crash after every commit: whoever has the channel can use it, and there is one."""
    def b():
        s, s.ids = unknowns("a")
        s.got, s.end = {}, None
        s.u.send(s.a, P.Call(50, {"op": "resolver", "calls": s.ids, "rights": ["check", "settle"]}))
        return s

    def drive(s):
        s.run()
        s.got |= replies(s.u)
        if s.end is None:
            s.end = P.ep(P.ok_end(s.got[50]))
            assert s.end in s.u.endpoints and list(s.state("t").resolvers) == [s.end.dual]
            s.u.send(s.end, P.Call(51, {"op": "record_resolution", "call_id": s.ids[0], "resolution": {"resolution_id": "r", "call_id": s.ids[0], **SAYS}}))
            s.run()
            s.got |= replies(s.u)

    def holds(s):
        assert s.got[51] == P.ok({"recorded": "r"}) and {s.end, s.end.dual} <= s.u.endpoints and s.state("t").resolvers == {}
    crash_everywhere(b, drive, holds)


@pytest.mark.parametrize("through", ["the parent", "whoever closed it"])
def test_what_an_ended_agent_did_not_know_can_still_be_settled(through):
    """A subagent's effect, after it has ended; and an Agent's own, and its subagent's, after that one has. A crash after
    every commit."""
    def b():
        s, _ = build("child:boom", "hello" if through == "the parent" else "boom too", close=False)
        s.got, s.step = {}, 0
        return s

    def send(s, at, end, req):
        if s.step == at:
            s.step += 1
            s.u.send(end, P.Call(100 + at, req))
        s.run()
        s.got |= replies(s.u)

    def drive(s):
        s.run()
        s.got |= replies(s.u)
        ids = [u["call_id"] for k in (0, 1) for u in s.got[k]["ok"].get("uncertain", [])]
        if through == "the parent":
            assert s.step or s.named("std.agent") == ["agent"], "the subagent has ended"
            send(s, 0, s.e, {"op": "resolve", "call_id": ids[0], **SAYS})
            send(s, 1, s.e, {"op": "close"})
        else:
            send(s, 0, s.e, {"op": "close"})
            s.ends = {c: P.ep(r["ep"]) for r in s.got[100]["ok"]["resolvers"] for c in r["calls"]}
            for at, cid in enumerate(sorted(ids), 1):
                send(s, at, s.ends[cid], {"op": "record_resolution", "call_id": cid, "resolution": {"resolution_id": "r" + cid, "call_id": cid, **SAYS}})

    def holds(s):
        ids = [u["call_id"] for k in (0, 1) for u in s.got[k]["ok"].get("uncertain", [])]
        assert len(ids) == len(set(ids)) == (1 if through == "the parent" else 2)
        assert all("ok" in out for out in s.got.values()), s.got
        assert s.named("std.agent") == [] and len(CALLS) == len(set(CALLS))
        for cid in ids:
            assert effects.ledger().row(cid)["resolution"]["disposition"] == "happened"
        assert s.state("workspace").resolvers == {} and all(k.st is T.St.DONE for k in s.state("workspace").record)
        judged(s)
    crash_everywhere(b, drive, holds)


def test_a_parent_takes_over_everything_its_subagent_did_not_know(monkeypatch):
    """More than the subagent's one answer holds: the parent asks for the rest before it lets it end."""
    monkeypatch.setattr(bounds, "result", lambda cfg=None: 1_200)

    def b():
        s, _ = build("child:booms", close=False)
        s.got = {}
        return s

    def drive(s):
        s.run()
        s.got |= replies(s.u)

    def holds(s):
        unknown = s.state("agent").uncertain
        assert s.named("std.agent") == ["agent"] and {u.req["op"] for u in unknown} == {"write"}
        assert len({u.call_id for u in unknown}) == 9 and all(u.end in s.executors["agent"].endpoints for u in unknown)
        assert sum(m.req["op"] == "unresolved" for m in s.sent(P.Call)) >= 2
        judged(s)
    crash_everywhere(b, drive, holds)


@pytest.mark.parametrize("listens", [True, False])
def test_an_agent_does_not_end_before_every_unknown_effect_is_told_and_given(monkeypatch, caplog, listens):
    """More than one answer holds: it stays, and is asked for the rest. With nobody there any more it ends, and says so."""
    n, kept = 40, bounds.result
    made = []

    def b():
        s, _ = build(close=False)
        s.run()
        tools = s.state("agent").tools
        made[:] = [f"{i:064}" for i in range(n)]
        agent, files = s.state("agent"), s.state("workspace")
        agent.uncertain = [A.Unknown("workspace", {"op": "write", "path": c}, "d" * 64, c) for c in made]
        files.record = [T.Kept(T.Job(tools["workspace"].dual, f"k{c}", {"op": "write"}), T.St.UNCERTAIN, P.uncertain(c), c) for c in made]
        s.executors["agent"].data, s.executors["workspace"].data = Agent.initial(agent), Files.initial(files)
        s.got = {}
        s.u.send(s.e, P.Call(0, {"op": "close"}))
        return s

    def drive(s):
        monkeypatch.setattr(bounds, "result", lambda cfg=None: 4_000)
        try:
            s.run()
            s.got |= replies(s.u)
            if not listens:
                if s.e.dual not in s.u.endpoints and s.e in s.u.endpoints:
                    assert s.named("std.agent") == ["agent"]
                    s.u.give(s.e, via=s.e)
                return s.run()
            while s.got[max(s.got)]["ok"].get("more"):
                assert s.named("std.agent") == ["agent"], "it has more to tell"
                s.u.send(s.e, P.Call(max(s.got) + 1, {"op": "unresolved"}))
                s.run()
                s.got |= replies(s.u)
            s.run()
        finally:
            monkeypatch.setattr(bounds, "result", kept)

    def holds(s):
        assert s.named("std.agent") == []
        told = [u["call_id"] for k in sorted(s.got) for u in s.got[k]["ok"].get("uncertain", [])]
        given = [c for k in sorted(s.got) for r in s.got[k]["ok"].get("resolvers", []) for c in r["calls"]]
        assert told == given == made[:len(told)] and len(told) == len(set(told))
        assert (len(told) == n and len(s.got) > 2) if listens else len(told) < n
        if not listens:
            assert any("nobody is there to tell of" in r.getMessage() for r in caplog.records)
    if listens:
        crash_everywhere(b, drive, holds)
    else:
        s = b()
        drive(s)
        holds(s)


def test_only_who_got_the_last_answer_gets_the_rest_of_it(monkeypatch):
    """Another endpoint of the Agent asks for the unknown effects, and closes it: it is given nothing, and takes nothing away."""
    s, _ = build(close=False)
    s.run()
    mine, its = s.channel()
    v = s.outside("v", [mine])
    s.executors["agent"].endpoints.add(its)
    made = [f"{i:064}" for i in range(40)]
    agent, files = s.state("agent"), s.state("workspace")
    agent.uncertain = [A.Unknown("workspace", {"op": "write", "path": c}, "d" * 64, c) for c in made]
    files.record = [T.Kept(T.Job(agent.tools["workspace"].dual, f"k{c}", {"op": "write"}), T.St.UNCERTAIN, P.uncertain(c), c) for c in made]
    s.executors["agent"].data, s.executors["workspace"].data = Agent.initial(agent), Files.initial(files)
    monkeypatch.setattr(bounds, "result", lambda cfg=None: 4_000)
    v.send(mine, P.Call(0, {"op": "unresolved"}))
    s.run()
    s.u.send(s.e, P.Call(0, {"op": "close"}))
    s.run()
    v.send(mine, P.Call(1, {"op": "unresolved"}))
    v.send(mine, P.Call(2, {"op": "close"}))
    s.run()
    assert replies(v) == {0: P.refused("not_yours"), 1: P.refused("not_yours"), 2: P.refused("closed")}
    got = replies(s.u)
    while got[max(got)]["ok"].get("more"):
        s.u.send(s.e, P.Call(max(got) + 1, {"op": "unresolved"}))
        s.run()
        got |= replies(s.u)
    assert [c for k in sorted(got) for r in got[k]["ok"].get("resolvers", []) for c in r["calls"]] == made
    assert s.named("std.agent") == []


# ---- N09, N10: channels and growth -------------------------------------------------------------------------------

def test_n09_needs_names_everything_the_state_names(caplog):
    """The scan is the safety net: over the scenarios, and Stop at every step, it never found an endpoint the
    rule (``needs``) had left out. Every other test of this file would log it too."""
    for text in ("hello", "two", "child", "boom"):
        s, d = build(text)
        d(s)
    assert not [r for r in caplog.records if "not in needs()" in r.getMessage()]


@pytest.fixture(autouse=True)
def nothing_forgotten(caplog):
    yield
    assert not [r for p in ("setup", "call") for r in caplog.get_records(p) if "not in needs()" in r.getMessage()]


def test_n09_a_channel_whose_other_end_came_back_is_kept_while_something_is_owed(monkeypatch):
    """An effect of unknown outcome keeps its channel: whoever asked may still say what happened."""
    s = one_tool()
    s.u.send(s.a, P.Call(0, {"op": "write", "path": "boom"}))
    s.run()
    s.u.read(P.Reply)
    s.u.give(s.a, via=s.a)
    s.run()
    assert {s.a, s.a.dual} <= s.executors["t"].endpoints and len(s.state("t").record) == 1
    s = one_tool()
    s.u.send(s.a, P.Call(0, {"op": "write", "path": "a"}))
    s.run()
    s.u.read(P.Reply)
    s.u.give(s.a, via=s.a)
    s.run()
    assert s.executors["t"].endpoints == set() and s.state("t").record == [] and s.state("t").low == {}
    judged(s)


def test_n10_a_long_conversation_keeps_nothing_but_its_transcript():
    s, d = build(close=False)
    size = {}
    for k in range(60):
        s.u.send(s.e, P.Call(k, {"op": "message", "text": ("two", "hello", "child")[k % 3]}))
        s.run()
        assert replies(s.u)[k]["ok"]["text"].startswith("done")
        if k in (29, 59):
            size[k] = {n: (bounds.size({**s.state(n).to_value(), "events": None}), len(e.endpoints))
                       for n, e in s.executors.items() if codec.decode_typed(e.data) is not None}
    assert set(size[29]) == set(size[59]), "executors are left over"
    for n in set(size[29]) - {"model"}:     # it keeps its last few requests, and each holds the conversation
        (b0, e0), (b1, e1) = size[29][n], size[59][n]
        assert e1 == e0 and b1 <= b0 + 600, (n, size[29][n], size[59][n])
    for n in ("model", "workspace", "ui", "agents"):
        assert len(s.state(n).record) <= 9, "settled results go with the releases"


def test_a_late_call_does_not_hide_that_the_effect_is_unknown():
    """The Worker of right 5 finishes after right 6 has told ``uncertain``: both are kept, and the later right's
    counts. On the real Engine: ``test_fencing_a_call_whose_right_ended``."""
    row = {"results": []}
    for said in (["uncertain", [6, 0]], ["done", [5, 1]], ["done", [5, 1]], ["uncertain", [6, 0]]):
        effects.Ledger._result(row, *said)
    assert row["results"] == [["done", 5, 1], ["uncertain", 6, 0]]
    effects.Ledger._result(row, "done", [6, 1])
    assert row["results"][-1] == ["done", 6, 1], "the same right may still know better"
