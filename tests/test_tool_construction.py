"""The Tools' construction (SEL4; programs.md §5, §17), each in one process without a server: one record entry per
call, what each effect class does when a Worker dies after any commit, who may settle an unknown effect,
Interaction's prompts, and the Workspace's scopes."""

from __future__ import annotations

import itertools
import types
import urllib.error
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from entelia import errors
from entelia.testing.system import Crash, crash_everywhere
from entelia_interaction import InteractionState, UserInteraction
from entelia_std import effects, effects_admin, jcs, runtime, tool
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from entelia_std.tool import UNRESOLVED, ToolService, ToolState
from entelia_workspace import Scope, Workspace, WorkspaceState
from inprocess import Bench, judged

N = itertools.count()  # a ledger for each run of a scenario
RAN: list = []  # what the Tools below did outside, in order: it outlives any Worker


class Once(ToolService[ToolState]):
    type = "t.once"
    effect = "nonrepeatable"
    OPS = frozenset({"do", "note"})
    LOCAL = frozenset({"note"})

    def invoke(self, s, job):
        RAN.append(job.key)
        if job.req.get("text") == "dies":
            raise OSError("no telling")
        return P.UNCERTAIN if job.req.get("text") == "cannot tell" else P.ok({"n": len(RAN)})

    def local(self, ctx, job):
        return P.ok({"noted": job.req["text"]})

    def gone(self, s, row):
        return True


class Again(Once):
    type = "t.again"
    effect = "idempotent"


@pytest.fixture(autouse=True)
def fresh():
    RAN.clear()


def bench(program=Once, **kw) -> Bench:
    return Bench(program, lambda own: program.State(), **kw)


def do(text: str = "x") -> dict:
    return {"op": "do", "text": text}


# ---- one entry per call --------------------------------------------------------------------------------------


@pytest.mark.parametrize("program, intents", [(Once, True), (Again, False)])
def test_a_call_is_done_once_answered_from_the_record_and_judged(program, intents, effect_ledger):
    b = bench(program)
    assert b.ask("a", (1, do())) == {1: P.ok({"n": 1})}
    assert len(b.commits) == 1 + intents  # the intent alone first, or everything in the commit that reads the call
    assert b.ask("a", (1, do())) == {1: P.ok({"n": 1})}
    assert b.ask("b", (1, do())) == {1: P.ok({"n": 2})}  # the same key through another channel is another call
    assert RAN == [1, 1] and b.kept() == [(1, "done"), (1, "done")]
    judged(b.s)
    assert b.ask("a", (1, do("y"))) == {1: P.refused("conflict")} and RAN == [1, 1]


@pytest.mark.parametrize("program", [Once, Again])
def test_a_worker_that_dies_after_any_commit(program, effect_ledger):
    """H_NR: what may have run is never run again, and is told ``uncertain``; the other classes run again."""
    def build():
        RAN.clear()
        path = Path(f"{effect_ledger['effect_ledger']}.{next(N)}")
        effects_admin.create(path, effect_ledger["system_namespace"])
        runtime.configure({**runtime.config(), "effect_ledger": str(path)})
        b = bench(program)
        b.s.b, b.s.got = b, {}
        b.send("a", (1, do()), (2, {"op": "note", "text": "n"}), (3, do()))
        return b.s

    def drive(s):
        s.run()
        s.got |= {m.key: m.out for m in s.b.me.read(P.Reply)}

    def holds(s):
        assert s.got[2] == P.ok({"noted": "n"}) and set(s.got) == {1, 2, 3}
        for k in (1, 3):
            if program is Once:
                assert RAN.count(k) <= 1 and (P.outcome(s.got[k]) == "ok") == (RAN.count(k) == 1 and s.got[k] != P.UNCERTAIN), (RAN, s.got)
            else:
                assert "ok" in s.got[k]
        judged(s)
    assert crash_everywhere(build, drive, holds) >= 1


def test_refusals_that_record_nothing(effect_ledger):
    """An operation it has not, and more unknown effects than it keeps room for."""
    unknown = [Kept(Job(None, k, do()), St.UNCERTAIN, P.UNCERTAIN, f"c{k}") for k in range(100, 100 + UNRESOLVED)]  # not the keys asked
    b = Bench(Once, lambda own: ToolState(record=[Kept(Job(own.a, k.job.key, do()), k.st, k.out, k.call_id) for k in unknown]))  # all a's
    assert b.ask("a", (1, {"op": "other"}), (2, do())) == {1: P.refused("unknown_op"), 2: P.refused("unresolved_effects")}
    assert RAN == [] and len(b.state.record) == UNRESOLVED


def test_unknown_effects_of_one_caller_stop_only_that_caller(effect_ledger):
    """``UNRESOLVED`` counts per calling end: a session full of unknown outcomes does not stop the others."""
    b = Bench(Once, lambda own: ToolState(record=[Kept(Job(own.a, k, do()), St.UNCERTAIN, P.UNCERTAIN, f"c{k}") for k in range(100, 100 + UNRESOLVED)]))
    assert b.ask("a", (1, do())) == {1: P.refused("unresolved_effects")} and RAN == []
    assert b.ask("b", (1, do())) == {1: P.ok({"n": 1})} and RAN == [1]


# ---- when an invocation may start ----------------------------------------------------------------------------


def activation(**kw):
    """The activation as the runtime sees it, beside the real one."""
    return lambda: SimpleNamespace(**{"executor": "it", "right": 7, "n": 1, "ended": False, "lease_ms": 3000, "lease_left_ms": 3000,
                                      "budget_left": {"commits": 9, "activation_messages": 99, "activation_bytes": 1 << 30},
                                      "outcome": unknown, "report": lambda *a: None, **kw})


def unknown(x, n):
    raise errors.Unavailable("no Engine")


@pytest.mark.parametrize("short", [{"lease_left_ms": 900}, {"ended": True},
                                   {"budget_left": {"commits": 1, "activation_messages": 99, "activation_bytes": 1 << 30}}])
def test_no_intent_in_an_activation_that_could_not_go_on_to_invoke(short, monkeypatch, effect_ledger):
    """The call waits for the next one, instead of becoming ``uncertain`` with nothing started."""
    b = bench()
    b.send("a", (1, do()))
    monkeypatch.setattr(runtime, "current", activation(**short))
    b.s.activate("it")
    assert b.commits == [] and RAN == []
    monkeypatch.setattr(runtime, "current", activation())
    assert b.ask("a") == {1: P.ok({"n": 1})} and RAN == [1]


def test_no_invocation_once_the_lease_has_run_down_after_the_intent(monkeypatch, effect_ledger):
    b = bench()
    b.send("a", (1, do()))
    real, left = runtime.activation_live, iter([3000])

    def live():  # enough at the intent, too little at the invocation
        monkeypatch.setattr(runtime, "current", activation(lease_left_ms=next(left, 100)))
        real()
    monkeypatch.setattr(runtime, "activation_live", live)
    b.s.activate("it")
    assert b.kept() == [(1, "intent")] and RAN == []
    monkeypatch.undo()
    runtime.configure({**runtime.config(), **effect_ledger})
    [out] = b.ask("a").values()
    assert P.outcome(out) == "uncertain" and RAN == []
    row = Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"]).row(P.uncertain_call(out))
    assert row["never_started"]


@pytest.mark.parametrize("text", ["dies", "cannot tell"])
def test_an_invocation_that_started_and_says_nothing_is_uncertain_and_never_repeated(text, effect_ledger):
    b = bench()
    [out] = b.ask("a", (1, do(text))).values()
    assert P.uncertain_call(out) and b.kept() == [(1, "uncertain")]
    assert b.ask("a", (1, do(text))) == {1: out} and RAN == [1]
    b.send("a", P.Release(2))
    b.s.run()
    assert b.kept() == [(1, "uncertain")]  # T0: no release ends the responsibility for it
    judged(b.s)


def test_a_deduplicated_call_that_keeps_failing_is_uncertain(monkeypatch, effect_ledger):
    """Its key protects only itself: called a failure, it would be made again as another call."""
    monkeypatch.setattr(tool.time, "sleep", lambda s: None)
    tried = []

    def invoke(self, s, job):
        tried.append(job.key)
        raise RuntimeError("sent, and no answer came")
    b = bench(types.new_class("T", (ToolService[ToolState],), {}, lambda ns: ns.update(
        {"type": "t.t", "OPS": frozenset({"do"}), "effect": "deduplicated", "dedup_ttl_ms": 60_000, "invoke": invoke})))
    [out] = b.ask("a", (1, do("pay"))).values()
    assert P.uncertain_call(out) and b.kept() == [(1, "uncertain")] and len(tried) == runtime.FAILURES
    row = Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"]).row(P.uncertain_call(out))
    assert row["resolution"] is None and row["results"][-1][0] == "uncertain"


@pytest.mark.parametrize("effect", ["read", "idempotent"])
def test_a_request_that_fails_is_answered_after_some_attempts_and_the_next_is_served(effect, monkeypatch, effect_ledger):
    """Directive F.2 #6: a defect is tried a bounded number of times, then answered. A backend this
    Worker cannot reach, and a failure that passes (a provider's 429), are never answered for, and for the Worker
    they are no defect of the program: ``Transient``, tried again later, with the right given back meanwhile."""
    monkeypatch.setattr(tool.time, "sleep", lambda s: None)
    tried = Counter()
    limited = iter([urllib.error.HTTPError("https://model", 429, "Too Many Requests", {}, None)] * 5)

    def invoke(self, s, job):
        what = job.req["text"]
        tried[what] += 1
        if what == "bad":
            raise ValueError("not a pdf")
        if what == "elsewhere":
            raise runtime.NotHere("no such storage here")
        if what == "busy" and (e := next(limited, None)) is not None:
            raise e
        return P.ok({"text": what})
    b = bench(types.new_class("T", (ToolService[ToolState],), {}, lambda ns: ns.update(
        {"type": "t.t", "OPS": frozenset({"do"}), "effect": effect, "invoke": invoke})))
    got = b.ask("a", (1, do("bad")), (2, do("good")))
    # README §2: a read that cannot be done changed nothing; an attempt of an effect may have landed (tool.md II.9 #1)
    assert got[1] == (P.refused("unavailable") if effect == "read" else P.uncertain(next(k.call_id for k in b.state.record if k.job.key == 1))) and got[2] == P.ok({"text": "good"})
    assert tried["bad"] == runtime.FAILURES
    b.send("a", (3, do("busy")))
    for _ in range(5):
        with pytest.raises(errors.Transient, match="429"):
            b.s.run()
    assert b.ask("a") == {3: P.ok({"text": "busy"})}
    b.send("a", (4, do("elsewhere")))
    for _ in range(5):
        with pytest.raises(errors.Transient):
            b.s.run()
    assert b.me.read(P.Reply) == []
    assert runtime.transient(urllib.error.HTTPError("u", 503, "x", {}, None))
    assert not runtime.transient(urllib.error.HTTPError("u", 400, "x", {}, None))
    assert not runtime.transient(ValueError("not a pdf"))


# ---- what goes with a key, and with a channel ----------------------------------------------------------------


def test_a_release_drops_the_results_below_it_and_waits_for_a_call_it_covers(effect_ledger):
    """T0′: for that channel only; a released key is refused and not recorded; ``low`` never falls."""
    b = bench(Again)
    nine = b.ask("a", *((k, do()) for k in range(10)))[9]
    b.ask("b", (3, do()))
    b.send("a", P.Release(8))
    b.s.run()
    assert sorted(b.kept()) == [(3, "done"), (8, "done"), (9, "done")]
    assert b.ask("a", (3, do()), (9, do())) == {3: P.refused("released"), 9: nine}
    b.send("a", P.Release(4))
    b.s.run()
    assert b.state.low == {b.own["a"]: 8}
    b.send("a", (11, do()), (12, do()))
    b.s.crash_at = len(b.s.journal) + 1
    with pytest.raises(Crash):
        b.s.run()
    assert len(b.state.work) == 1  # read, and not served yet
    b.send("a", P.Release(13))
    assert all("ok" in out for out in b.ask("a").values()) and b.state.low == {b.own["a"]: 13}
    assert b.kept() == [(3, "done")]
    judged(b.s, played=("[caller/",))  # the test released keys it had no answer to


def test_a_returned_channel_takes_its_results_and_leaves_what_is_unsettled(effect_ledger, monkeypatch):
    """T0″. An unknown effect keeps its channel, whose holder may say what happened, until an operator has."""
    b = bench()
    monkeypatch.setattr(tool, "now_ms", lambda: 1_000_000 + b.s.time)
    b.ask("a", (1, do()), (2, do("cannot tell")))
    b.ask("b", (1, do()))
    b.give_back("b")
    assert b.own["b"] not in b.s.incoming and len(b.state.record) == 2
    b.give_back("a")
    assert b.own["a"] in b.s.incoming and sorted(b.kept()) == [(1, "done"), (2, "uncertain")]
    ledger = Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"])
    ledger.resolve(next(k.call_id for k in b.state.record if k.st is St.UNCERTAIN), {"resolution_id": "r", "disposition": "happened", "by": "operator", "at": 1})
    b.s.time = b.state.adopt_next - 1_000_000  # nothing arrives: it looks again by its own time (README §8a)
    b.s.run()
    assert b.state.record == [] and b.state.low == {} and b.own["a"] not in b.s.incoming


# ---- who may settle an unknown effect ------------------------------------------------------------------------


def resolver(b: Bench, who, key: int, calls: list, rights: list) -> dict:
    return b.ask(who, (key, {"op": "resolver", "calls": calls, "rights": rights}))[key]


def settle(call: str, what: str = "not_happened", id_: str = "r1") -> dict:
    """A decision as ``check`` allows it: ``not_happened`` on the evidence looked at while the call is fenced."""
    return {"op": "record_resolution", "call_id": call, "resolution": {"resolution_id": id_, "disposition": what, "by": "alice",
                                                                       **({"evidence": "looked"} if what == "not_happened" else {})}}


def check(call: str) -> dict:
    return {"op": "check_effect", "call_id": call, "disposition": "not_happened", "evidence": "looked"}


def test_the_holder_of_a_resolver_may_do_only_that(effect_ledger):
    b = bench()
    outs = b.ask("a", (1, do("cannot tell")), (2, do("cannot tell")))
    one, two = (P.uncertain_call(outs[k]) for k in (1, 2))
    assert resolver(b, "b", 1, [one], ["check"]) == P.refused("unknown_call")  # a name is no permission
    assert resolver(b, "a", 3, [one], ["own"]) == P.refused("bad_request")
    full = P.ep(P.ok_end(resolver(b, "a", 4, [one], ["check", "settle"])))
    assert resolver(b, "a", 5, [one], ["check"]) == P.refused("already_given")
    got = b.ask(full, (1, do()), (2, check(two)), (3, check(one)))
    assert got[1] == P.refused("not_permitted") and got[2] == P.refused("unknown_call") and got[3]["ok"]["allowed"]
    less = P.ep(P.ok_end(resolver(b, full, 4, [one], ["check"])))
    assert b.ask(less, (1, settle(one))) == {1: P.refused("not_permitted")}
    assert resolver(b, less, 2, [one], ["settle"]) == P.refused("not_permitted")  # never wider than what it has
    assert resolver(b, full, 5, [one, two], ["check"]) == P.refused("unknown_call")
    b.give_back("a")  # whoever called is gone: the resolver still holds
    assert b.ask(full, (6, settle(one))) == {6: P.ok({"recorded": "r1"})}
    assert b.state.resolvers == {} and {full.dual, less.dual} <= b.me.endpoints  # used up: given back
    assert {(1, "done"), (2, "uncertain")} <= {*b.kept()} and sorted(RAN) == [1, 2]
    judged(b.s)


def test_a_resolver_is_made_once_with_a_crash_after_every_commit(effect_ledger):
    def build():
        b = bench()
        b.s.b, b.s.got = b, {}
        b.call = P.uncertain_call(b.ask("a", (1, do("cannot tell")))[1])
        for _ in range(2):  # sent twice, as a caller that lost the answer does
            b.send("a", (2, {"op": "resolver", "calls": [b.call], "rights": ["settle"]}))
        return b.s

    def drive(s):
        s.run()
        s.got.setdefault("ends", []).extend(P.ok_end(m.out) for m in s.b.me.read(P.Reply))

    def holds(s):
        assert len(s.got["ends"]) == 2 and s.got["ends"][0] == s.got["ends"][1] and len(s.state("it").resolvers) == 1
    with pytest.MonkeyPatch.context() as m:
        m.setattr(effects.Call, "reserve", lambda self: 1)  # each run of the scenario is a system of its own
        m.setattr(effects.Call, "unfenced", lambda self: None)
        crash_everywhere(build, drive, holds)


# ---- Interaction ---------------------------------------------------------------------------------------------


def asking(**kw) -> Bench:
    return Bench(UserInteraction, lambda own: InteractionState(parent=own.p), "abp", **kw)


ASK = {"op": "ask", "question": "ok?"}


def test_interaction_asks_once_and_answers_through_iota():
    b = asking()
    assert b.ask("a", (1, ASK)) == {} and b.kept() == [(1, "intent")]
    assert b.ask("a", (1, ASK)) == {}  # asked again while pending: its one answer comes with the resolution (H4)
    [iota] = b.state.questions
    assert [m.question for m in b.me.read(P.Prompt)] == ["ok?"]
    b.send(iota.dual, P.Respond(P.ref(iota)["chan"], 5, "yes", "alice"))
    assert b.ask("a") == {1: P.ok({"answer": "yes", "by": "alice"})}
    assert [(m.request, m.answer) for m in b.me.read(P.Resolved)] == [(5, "yes")]
    judged(b.s, played=("std.session",))


def test_interaction_refuses_without_a_parent_and_records_nothing():
    b = Bench(UserInteraction, lambda own: InteractionState())
    assert b.ask("a", (1, ASK)) == {1: P.refused("bad_request")} and b.state.record == []


APPROVAL = {"tool": "t", "binding": "tools#1", "operation": "run", "revision": "3", "input": {"a": [1]},
            "input_digest": "sha256:" + jcs.sha256({"a": [1]}), "scope": None, "expires": {"uses": 1}}
STEP = {"tool": "t", "reason": "because", "binding": "tools#1", "operation": "run", "revision": "3", "scope": None,
        "range": {"a": {"is": [1]}}}
GOOD = [{}, {"kind": "approve", "about": APPROVAL, "conversation": "alloc.1.2.3"},
        {"kind": "plan", "about": {"plan": [STEP], "expires": {"uses": 2, "until": "turn:4"}}},
        {"kind": "authorize", "about": {"service": "mcp", "url": "https://idp.example/consent"}}]
BAD = [{"kind": "other"}, {"kind": "question", "about": {"tool": "t", "input": {}}}, {"kind": "approve"},
       {"kind": "approve", "about": {"tool": "t", "input": {}}}, {"kind": "approve", "about": {**APPROVAL, "cut": True}},
       {"kind": "plan", "about": {"plan": []}}, {"kind": "plan", "about": {"plan": [{"tool": "t", "reason": "because"}]}},
       {"kind": "authorize", "about": {"service": "mcp", "url": "javascript:alert(1)"}}, {"conversation": 3}]


@pytest.mark.parametrize("what", GOOD)
def test_a_question_says_what_it_is(what):
    b = asking()
    b.ask("a", (1, {**ASK, **what}))
    [told] = b.me.read(P.Prompt)
    assert (told.kind, told.about, told.conversation) == (what.get("kind", "question"), what.get("about"), what.get("conversation"))


@pytest.mark.parametrize("what", BAD)
def test_only_in_a_kinds_own_fields(what):
    b = asking()
    assert b.ask("a", (1, {**ASK, **what})) == {1: P.refused("bad_request")} and b.state.record == []


# ---- the Workspace's scopes ----------------------------------------------------------------------------------


def workspace(mode: str = "r") -> Bench:
    return Bench(Workspace, lambda own: WorkspaceState(resource="r", scopes=[Scope(own.a, "/users/alice", mode)]))


def test_workspace_scopes_narrow_only(effect_ledger):
    b = workspace()
    out = b.ask("a", (1, {"op": "narrow", "prefix": "/users/alice/docs", "mode": "r"}), (2, {"op": "narrow", "prefix": "/users"}),
                (3, {"op": "narrow", "prefix": "/users/alice/x", "mode": "rw"}), (4, {"op": "derive"}))
    assert [P.outcome(out[k]) for k in (1, 2, 3, 4)] == ["ok", "refused", "refused", "ok"]
    assert sorted((k.prefix, k.mode) for k in b.state.scopes) == [("/users/alice", "r"), ("/users/alice", "r"), ("/users/alice/docs", "r")]
    assert b.ask("b", (9, {"op": "read", "path": "/x"})) == {9: P.refused("no_scope")}  # an end with no scope
    b.give_back(P.ep(P.ok_end(out[1])))
    assert len(b.state.scopes) == 2  # it goes with its channel
    judged(b.s)


def test_a_used_key_with_another_request_is_a_conflict(effect_ledger):
    b = workspace()
    b.ask("a", (1, {"op": "narrow", "prefix": "/users/alice/a"}))
    assert b.ask("a", (1, {"op": "narrow", "prefix": "/users/alice/b"})) == {1: P.refused("conflict")} and len(b.state.scopes) == 2
