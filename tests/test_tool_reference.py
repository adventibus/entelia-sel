"""SEL's reference Tool against tool.md Part II, in one process without a server: one test per handler row (H1–H15),
the state function ``serve`` with a Worker lost after each of its commits, the three facts of a recovery (what
happened, the fence, repeat safety), ``reconcile``, ``unsettled``, ``describe`` and the bound of unsettled calls."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from entelia import errors
from entelia.testing.system import Crash, crash_everywhere
from entelia.wire import Payload
from entelia_std import bounds, effects, effects_admin, runtime, timed, tool
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from entelia_std.tool import UNRESOLVED, NotSent, Rejected, ToolService, ToolState, Unknown
from inprocess import Bench, judged, steps, taken_within_a_tick

N = itertools.count()       # a ledger for each run of a scenario
RAN: list = []              # what the Tools below did outside, in order: it outlives any Worker
SAID = {"gone": True, "reconcile": "unknown", "outdated": False}     # what the backend says when asked


class Once(ToolService[ToolState]):
    type = "t.once"
    effect = "nonrepeatable"
    OPS = frozenset({"do", "note", "look"})
    LOCAL = frozenset({"note"})
    EFFECT_FREE = frozenset({"look"})
    REPEAT_SAFE = frozenset({"do"})
    SUPERSEDABLE = frozenset({"do"})

    def invoke(self, s, job):
        RAN.append(job.key)
        text = job.req.get("text")
        if text == "dies":
            raise OSError("no telling")
        if text == "unknown":
            raise Unknown("sent, no answer")
        if text == "not sent":
            raise NotSent("refused to connect")
        if text == "rejected":
            raise Rejected("busy")
        if text == "cannot tell" or job.req.get("unsure"):
            return P.UNCERTAIN
        return P.ok({"n": len(RAN), "text": "not done" if job.req.get("flaky") else text})

    def local(self, ctx, job):
        return P.ok({"noted": job.req["text"]})

    def gone(self, s, row):
        return SAID["gone"]

    def achieved(self, s, wanted, req, result):
        return wanted.get("text") == req.get("text") == result.get("text")

    def op_schema(self, op):
        return {"type": "object"} if op == "do" else None


class Again(Once):
    type = "t.again"
    effect = "idempotent"


class Dedup(Once):
    type = "t.dedup"
    effect = "deduplicated"
    dedup_ttl_ms = 60_000


class Reconciling(Once):
    type = "t.reconciling"

    def reconcile(self, s, call_id, row):
        RAN.append(("reconcile", call_id))
        return SAID["reconcile"]


class Versioned(Once):
    type = "t.versioned"
    gone = None

    def outdated(self, s, row):
        return SAID["outdated"]


class Store(ToolService[ToolState]):
    type = "t.store"
    effect = "idempotent"
    OPS = frozenset({"put", "get"})
    READS = frozenset({"get"})

    def invoke(self, s, job):
        RAN.append(job.key)
        return P.ok({"op": job.req["op"]})


class Reader(ToolService[ToolState]):
    type = "t.reader"
    effect = "read"
    OPS = frozenset({"get"})

    def invoke(self, s, job):
        RAN.append(job.key)
        if job.req.get("text") == "unknown":
            raise Unknown("no answer")
        return P.UNCERTAIN if job.req.get("text") == "cannot tell" else P.ok({})


@pytest.fixture(autouse=True)
def fresh():
    RAN.clear()
    SAID.update(gone=True, reconcile="unknown", outdated=False)


@pytest.fixture
def ledger(effect_ledger) -> Ledger:
    return Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"])


def bench(program=Once, make=None, **kw) -> Bench:
    return Bench(program, make or (lambda own: program.State()), **kw)


def do(text: str = "x", op: str = "do") -> dict:
    return {"op": op, "text": text}


def one(b: Bench, who, key, req) -> dict:
    return b.ask(who, (key, req))[key]


def check(call: str, disposition: str = "not_happened", **more) -> dict:
    return {"op": "check_effect", "call_id": call, "disposition": disposition, **more}


def decision(call: str, disposition: str = "not_happened", id_: str = "r1", **more) -> dict:
    return {"op": "record_resolution", "call_id": call,
            "resolution": {"resolution_id": id_, "disposition": disposition, "by": "alice", **more}}


def allowed(out: dict) -> dict:
    """``check_effect``'s answer without its time."""
    got = dict(out["ok"])
    assert isinstance(got.pop("at"), int)
    return got


def unsure(b: Bench, key: int, who="a", op="do") -> str:
    out = one(b, who, key, {"op": op, "text": "x", "unsure": True})
    assert P.outcome(out) == "uncertain"
    return P.uncertain_call(out)


def resolver(b: Bench, who, key, calls, rights=("check", "settle")):
    out = one(b, who, key, {"op": "resolver", "calls": list(calls), "rights": list(rights)})
    return P.ep(P.ok_end(out)) if "ok" in out else out


# ---- H1–H15: one row each ------------------------------------------------------------------------------------


def test_h1_a_call_that_is_no_call_is_read_and_counted(effect_ledger):
    b = bench()
    b.send("a", P.Call("", {"op": "do"}))   # a key of no characters is no key
    b.s.run()
    assert b.me.read(P.Reply) == [] and b.state.strays == 1 and RAN == []


def test_h2_a_call_on_a_channel_given_back_is_read_and_answered_by_nobody(effect_ledger):
    b = bench()
    b.send("a", (1, do()))
    b.give_back("a")
    assert RAN == [] and b.state.work == [] and b.state.record == [] and b.own["a"] not in b.s.incoming


def test_h3_h4_too_large_and_unknown_op_are_refused_and_record_nothing(effect_ledger):
    b = bench()
    huge = do("x" * (bounds.message() + 1))
    assert b.ask("a", (1, huge), (2, {"op": "other"})) == {1: P.refused("too_large"), 2: P.refused("unknown_op")}
    assert b.state.record == [] and RAN == []


def test_h5_a_call_with_no_room_waits_and_is_taken_once_room_is_made(effect_ledger):
    b = bench(Again)
    got = b.ask("a", *((k, do(op="note", text=str(k))) for k in range(40)))
    assert got == {k: P.ok({"noted": str(k)}) for k in range(40)}
    from entelia_conformance import checks
    waiting = [len(checks.Snapshot(h).states["it"][1].get("work", [])) for h in b.s.history]
    assert max(waiting) <= 32


def test_h5_the_same_call_twice_is_served_once_and_answered_alike(effect_ledger):
    b = bench()
    b.send("a", (1, do()), (1, do()))
    b.s.run()
    assert [m.out for m in b.me.read(P.Reply)] == [P.ok({"n": 1, "text": "x"})] * 2 and RAN == [1]


def test_h5_a_copy_of_a_call_whose_intent_is_open_waits_for_its_one_answer(effect_ledger):
    """II.9 #9: never ``uncertain`` without its name before the intent is closed."""
    def left(own):  # by a Worker that died right after the intent and its reservation
        job = Job(own.a, 1, do())
        call = effects.Call(Once(), ToolState(), job, "nonrepeatable", [1, 0])
        call.reserve()
        return ToolState(record=[Kept(job, St.INTENT, call_id=call.call_id, made=[1, 0])])
    b = bench(make=left)
    cid = b.state.record[0].call_id
    b.send("a", (1, do()))
    b.s.run()
    assert [m.out for m in b.me.read(P.Reply)] == [P.uncertain(cid)] * 2 and RAN == []


def test_h6_a_resolver_may_only_settle_and_only_its_calls(effect_ledger):
    b = bench(Reconciling)
    one_, two = unsure(b, 1), unsure(b, 2)
    only_check = resolver(b, "a", 3, [one_], ["check"])
    got = b.ask(only_check, (1, do()), (2, {"op": "describe"}), (3, check(two)), (4, {"op": "reconcile", "call_id": one_}),
                (5, decision(one_)), (6, {"op": "unsettled"}))
    assert got[1] == got[2] == got[4] == got[5] == P.refused("not_permitted") and got[3] == P.refused("unknown_call")
    assert [c["call_id"] for c in got[6]["ok"]["calls"]] == [one_]  # what it names, and nothing else


def test_h7_h11_a_released_key_is_refused_and_its_result_dropped(effect_ledger):
    b = bench(Again)
    b.ask("a", (1, do()), (2, do()))
    b.send("a", P.Release(3))
    b.s.run()
    assert b.state.low == {b.own["a"]: 3} and b.kept() == []
    assert one(b, "a", 1, do()) == P.refused("released") and b.state.record == [] and sorted(RAN) == [1, 2]


def test_h9_a_malformed_release_is_read_and_counted(effect_ledger):
    b = bench()
    b.send("a", P.Release(-1))
    b.s.run()
    assert b.state.strays == 1 and b.state.low == {}


def test_h10_a_release_waits_for_the_call_below_it(effect_ledger):
    b = bench(Again)
    b.send("a", (1, do()), P.Release(2))
    b.s.run()
    assert b.me.read(P.Reply)[0].out == P.ok({"n": 1, "text": "x"})  # told before it was let go
    assert b.state.low == {b.own["a"]: 2} and b.state.record == []


class Asking(Once):
    """It calls the other end it was given, once, for the test of H12."""
    type = "t.asking"
    LOCAL = frozenset({"note", "ask"})
    OPS = Once.OPS | {"ask"}

    def local(self, ctx, job):
        self.call(ctx, P.ep(job.req["to"]), {"op": "hello"}, "hello")
        return P.ok()

    def answered(self, ctx, key, call, out):
        pass


def test_h12_h13_a_reply_to_its_own_call_is_taken_and_any_other_is_counted(effect_ledger):
    b = bench(Asking)
    to = b.own["b"]
    assert one(b, "a", 1, {"op": "ask", "to": P.ref(to)}) == P.ok()
    [asked] = b.me.read(P.Call, b.out["b"])
    b.send("b", P.Reply(asked.key, asked.req, P.ok()), P.Reply(99, {"op": "hello"}, P.ok()))
    b.s.run()
    assert b.state.calls == {} and b.state.links[to].owed > 0 and b.state.strays == 1
    assert b.me.read(P.Reply) == []          # no answer to an answer


def test_h14_a_notice_it_does_not_accept_is_read_and_never_blocks_a_channel(effect_ledger):
    """II.8 trace 6: a ``withdraw`` and a ``Stop`` are read and counted; then a settled resolver goes back, and a
    calling end given back is closed."""
    b = bench()
    cid = unsure(b, 1)
    end = resolver(b, "a", 2, [cid])
    b.send(end, P.Stop())
    b.send("a", P.Withdraw(key=1))
    b.s.run()
    assert b.state.strays == 2
    assert one(b, end, 1, decision(cid, "happened")) == P.ok({"recorded": "r1"})
    assert b.state.resolvers == {} and end.dual in b.me.endpoints
    b.send("b", P.Withdraw(key=5))
    b.give_back("b")
    assert b.own["b"] not in b.s.incoming and b.state.strays == 3


def test_h15_bytes_of_no_message_are_read_and_counted(effect_ledger):
    b = bench()
    b.s.incoming[b.own["a"]] += Payload({b"\xa1\x61\x70\x63no!": 1})
    b.s.run()
    assert b.state.strays == 1 and b.s.incoming[b.own["a"]] == Payload()


# ---- serve: the classes, the backend's typed failures, the bound -------------------------------------------------


@pytest.mark.parametrize("program", [Once, Again, Dedup])
def test_a_worker_lost_after_every_commit_of_serve(program, effect_ledger):
    """Never invoked twice for ``nonrepeatable``; the others may be made again; every outcome the same or
    ``uncertain`` with its call's name; settlement served after every commit as before."""
    def build():
        RAN.clear()
        path = Path(f"{effect_ledger['effect_ledger']}.{next(N)}")
        effects_admin.create(path, effect_ledger["system_namespace"])
        runtime.configure({**runtime.config(), "effect_ledger": str(path)})
        b = bench(program)
        b.s.b, b.s.got = b, {}
        b.send("a", (1, do()), (2, do("note", "note")), (3, do("cannot tell")), (4, {"op": "describe"}))
        return b.s

    def drive(s):
        s.run()
        s.got |= {m.key: m.out for m in s.b.me.read(P.Reply)}
        if 3 in s.got and P.uncertain_call(s.got[3]) and 5 not in s.got:
            cid = P.uncertain_call(s.got[3])
            s.b.send("a", (5, check(cid, "happened")), (6, decision(cid, "happened")))
            s.run()
            s.got |= {m.key: m.out for m in s.b.me.read(P.Reply)}

    def holds(s):
        assert set(s.got) == {1, 2, 3, 4, 5, 6}, s.got
        assert s.got[2] == P.ok({"noted": "note"}) and s.got[4]["ok"]["effects"]["class"] == program.effect
        assert P.uncertain_call(s.got[3]) and s.got[6] == P.ok({"recorded": "r1"})
        if program is Once:
            assert RAN.count(1) <= 1 and RAN.count(3) <= 1
            assert P.uncertain_call(s.got[1]) or s.got[1] == P.ok({"n": RAN.index(1) + 1, "text": "x"}), s.got[1]
        else:
            assert "ok" in s.got[1]
        assert P.outcome(s.got[1]) in ("ok", "uncertain") and s.got[1] != P.UNCERTAIN
        judged(s)
    assert crash_everywhere(build, drive, holds) >= 4


def test_the_backends_typed_failures(effect_ledger, monkeypatch):
    """README §3: ``NotSent`` and ``Rejected`` change nothing outside; ``Unknown`` (and any other exception) may have."""
    monkeypatch.setattr(tool.time, "sleep", lambda s: None)
    b = bench()
    got = b.ask("a", (1, do("not sent")), (2, do("rejected")), (3, do("unknown")))
    assert got == {1: P.refused("unavailable"), 2: P.refused("busy"), 3: P.uncertain(next(k.call_id for k in b.state.record if k.job.key == 3))}
    assert RAN.count(3) == 1                # nonrepeatable: once
    a = bench(Again)
    a.send("a", (1, do("not sent")))
    with pytest.raises(errors.Transient, match="not sent"):
        a.s.run()                           # nothing reached it: served later, nothing recorded
    assert a.state.record == [] and a.me.read(P.Reply) == []
    out = one(bench(Again), "b", 9, do("unknown"))
    assert P.uncertain_call(out) and RAN.count(9) == runtime.FAILURES  # attempts that may have landed: never refused
    r = bench(Reader)
    assert r.ask("a", (1, {"op": "get", "text": "unknown"}), (2, {"op": "get", "text": "cannot tell"})) == \
        {1: P.refused("unavailable"), 2: P.refused("unavailable")}  # a read is never uncertain


@pytest.mark.parametrize("program", [Again, Dedup, Once])
def test_the_bound_of_unsettled_calls_holds_for_every_class_but_read(program, effect_ledger):
    """At 64 unsettled through one end: every new call that may have an effect through it is refused; an effect-free
    one, a local one, the settlement operations and other ends are still served."""
    b = bench(program)
    calls = [unsure(b, k) for k in range(UNRESOLVED)]
    got = b.ask("a", (100, do()), (101, do(op="look")), (102, do(op="note")), (103, {"op": "unsettled", "limit": 1}))
    assert got[100] == P.refused("unresolved_effects") and "ok" in got[101] and "ok" in got[102]
    assert got[103]["ok"]["calls"][0]["call_id"] == calls[0] and "next" in got[103]["ok"]
    assert "ok" in one(b, "b", 1, do())
    assert one(b, "a", 104, decision(calls[0], "happened")) == P.ok({"recorded": "r1"})
    assert "ok" in one(b, "a", 105, do())   # one below the bound again
    assert one(b, "a", 106, do("cannot tell")) and one(b, "a", 107, do()) == P.refused("unresolved_effects")


def test_while_the_ledger_cannot_be_used_nothing_is_reserved_and_reads_are_served(ledger):
    b = bench(Store)
    effects_admin.fence(ledger, "op", "backup")
    b.send("a", (1, {"op": "put"}), (2, {"op": "get"}))
    with pytest.raises(effects.Unusable):
        b.s.run()
    assert {m.key: m.out for m in b.me.read(P.Reply)} == {2: P.ok({"op": "get"})} and RAN == [2] and list(ledger.rows()) == []
    effects_admin.unfence(ledger, "op")
    assert b.ask("a") == {1: P.ok({"op": "put"})}


# ---- check_effect: every basis, every why ------------------------------------------------------------------------


def test_check_effect_bases_and_fences(effect_ledger):
    b = bench(Reconciling)
    cid = unsure(b, 1)
    stated = allowed(one(b, "a", 2, check(cid, "happened")))
    assert stated.pop("result") == {"uncertain": None}  # what the ledger kept of the outside answer goes with it
    assert stated == {"allowed": True, "basis": "statement", "fenced": "process_gone"}
    SAID["gone"] = None
    assert allowed(one(b, "a", 3, check(cid, evidence="looked"))) == {"allowed": False, "why": "may_still_complete", "fenced": None}
    SAID["gone"] = True
    assert allowed(one(b, "a", 4, check(cid))) == {"allowed": False, "why": "evidence_required", "fenced": "process_gone"}
    assert allowed(one(b, "a", 5, check(cid, evidence="looked"))) == {"allowed": True, "basis": "inspected", "fenced": "process_gone"}
    SAID["reconcile"] = "happened"
    assert allowed(one(b, "a", 6, check(cid, "happened"))) == {"allowed": True, "basis": "reconciled", "fenced": "process_gone"}
    assert allowed(one(b, "a", 7, check(cid, evidence="looked")))["why"] == "contradicted"
    look = unsure(b, 8, op="look")
    SAID.update(reconcile="unknown", gone=None)
    assert allowed(one(b, "a", 9, check(look))) == {"allowed": True, "basis": "no_effect", "fenced": None}
    assert "ok" in one(b, "a", 10, do())
    [row] = [r for r in Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"]).rows() if r["identity"]["key"] == 10]
    assert allowed(one(b, "a", 11, check(row["call_id"], "happened")))["why"] == "not_uncertain"
    assert allowed(one(b, "a", 12, check(cid, "happened", evidence="x" * 10)))["basis"] == "statement"


def test_check_effect_never_started(effect_ledger):
    """Lost after the intent's commit and before its reservation: nothing was sent."""
    def left(own):
        job = Job(own.a, 1, do())
        call = effects.Call(Once(), ToolState(), job, "nonrepeatable", [1, 0])
        return ToolState(record=[Kept(job, St.INTENT, call_id=call.call_id, made=[1, 0])])
    b = bench(make=left)
    cid = b.state.record[0].call_id
    assert allowed(one(b, "a", 2, check(cid))) == {"allowed": True, "basis": "never_started", "fenced": None} and RAN == []
    assert b.ask("a") == {} and one(b, "a", 1, do()) == P.uncertain(cid)


def test_check_effect_requests_out_of_form_are_refused(effect_ledger):
    b = bench()
    cid = unsure(b, 1)
    bad = [check(cid, "maybe"), {"op": "check_effect", "call_id": cid}, check(cid, "superseded"), check(cid, "happened", by=cid),
           check(cid, evidence="x" * 1025), check(cid, evidence=3)]
    assert b.ask("a", *((k, r) for k, r in enumerate(bad, 2))) == {k: P.refused("bad_request") for k in range(2, 2 + len(bad))}
    assert one(b, "b", 9, check(cid, "happened")) == P.refused("unknown_call")  # another end's call is as none


def test_a_version_fence_holds_only_where_the_tool_can_establish_it(effect_ledger):
    b = bench(Versioned)
    cid = unsure(b, 1)
    assert allowed(one(b, "a", 2, check(cid, evidence="looked")))["why"] == "may_still_complete"
    SAID["outdated"] = True
    assert allowed(one(b, "a", 3, check(cid, evidence="looked"))) == {"allowed": True, "basis": "inspected", "fenced": "version"}
    assert one(b, "a", 4, {"op": "describe"})["ok"]["effects"]["fences"] == ["version"]


# ---- superseded {by}: all its conditions, each broken alone --------------------------------------------------------


def test_superseded_needs_every_condition(effect_ledger):
    b = bench()
    first = unsure(b, 1)
    assert one(b, "a", 2, do()) == P.ok({"n": 2, "text": "x"})
    by = next(k.call_id for k in b.state.record if k.job.key == 2)

    def sup(k, call=first, by_=by):
        return allowed(one(b, "a", k, check(call, "superseded", by=by_)))
    assert sup(3) == {"allowed": True, "basis": "superseded", "fenced": "process_gone"}
    SAID["gone"] = None
    assert sup(4)["why"] == "may_still_complete"                         # not fenced
    SAID["gone"] = True
    assert one(b, "b", 1, do()) == P.ok({"n": 3, "text": "x"})          # the same request through another end
    assert sup(5, by_=next(k.call_id for k in b.state.record if k.job.key == 1 and k.job.via == b.own["b"]))["why"] == "not_superseding"
    assert one(b, "a", 6, do("y")) == P.ok({"n": 4, "text": "y"})       # another effect
    assert sup(7, by_=next(k.call_id for k in b.state.record if k.job.key == 6))["why"] == "not_superseding"
    assert one(b, "a", 8, {**do(), "flaky": True}) == P.ok({"n": 5, "text": "not done"})    # ok, and the effect not shown
    assert sup(9, by_=next(k.call_id for k in b.state.record if k.job.key == 8))["why"] == "not_superseding"
    later = unsure(b, 10)
    assert sup(11, call=later)["why"] == "not_superseding"               # an earlier call never covers a later one
    look = unsure(b, 12, op="look")
    assert one(b, "a", 13, do(op="look")) == P.ok({"n": 8, "text": "x"})
    assert sup(14, call=look, by_=next(k.call_id for k in b.state.record if k.job.key == 13))["why"] == "not_superseding"  # not SUPERSEDABLE
    assert sup(15, by_="no-such-call")["why"] == "not_superseding"
    assert sup(16, by_=first)["why"] == "not_superseding"
    # recorded: the call is covered, not undone, and nothing may follow
    assert one(b, "a", 17, decision(first, "superseded", id_="r2")) == P.refused("bad_request")      # no superseded_by
    assert one(b, "a", 18, decision(first, "superseded", superseded_by=by, retry="new_call_allowed")) == P.refused("bad_request")
    assert one(b, "a", 19, decision(later, "superseded", superseded_by=by)) == P.refused("disallowed: not_superseding")
    assert one(b, "a", 20, decision(first, "superseded", superseded_by=by, retry="none")) == P.ok({"recorded": "r1"})
    assert one(b, "a", 1, {"op": "do", "text": "x", "unsure": True}) == P.ok({"resolved": "superseded", "by": by})


# ---- record_resolution, reconcile ----------------------------------------------------------------------------------


def test_record_resolution_records_only_what_check_effect_allows_now(effect_ledger, ledger):
    b = bench()
    cid = unsure(b, 1)
    SAID["gone"] = None
    assert one(b, "a", 2, decision(cid, evidence="looked")) == P.refused("disallowed: may_still_complete")
    assert ledger.row(cid)["resolution"] is None and b.kept()[0] == (1, "uncertain")
    SAID["gone"] = True
    assert one(b, "a", 3, decision(cid)) == P.refused("disallowed: evidence_required")
    assert one(b, "a", 4, decision(cid, evidence="looked")) == P.ok({"recorded": "r1"})
    assert one(b, "a", 5, decision(cid, evidence="looked")) == P.ok({"recorded": "r1"})  # the same again: harmless
    assert one(b, "a", 6, decision(cid, "happened", id_="r2")) == P.refused("already_resolved")
    assert one(b, "a", 1, {"op": "do", "text": "x", "unsure": True}) == P.refused("resolved: not_happened") and b.kept()[0] == (1, "done")
    assert one(b, "a", 7, decision(cid, "maybe", id_="r3")) == P.refused("bad_request")


def test_reconcile_lets_the_tool_find_out_and_record_it_itself(effect_ledger, ledger):
    assert one(bench(), "a", 1, {"op": "reconcile", "call_id": "c"}) == P.refused("unsupported")
    b = bench(Reconciling)
    cid = unsure(b, 1)
    end = resolver(b, "a", 2, [cid], ["settle"])
    assert one(b, end, 1, {"op": "reconcile", "call_id": cid}) == P.ok({"disposition": "unknown"})
    assert ledger.row(cid)["resolution"] is None
    SAID["reconcile"] = "happened"
    assert one(b, end, 2, {"op": "reconcile", "call_id": cid}) == P.ok({"disposition": "happened"})
    kept = ledger.row(cid)["resolution"]
    assert (kept["resolution_id"], kept["basis"], kept["retry"], kept["disposition"]) == ("reconcile:" + cid, "reconciled", "none", "happened")
    assert b.state.resolvers == {} and end.dual in b.me.endpoints        # its only call settled: given back
    asked = RAN.count(("reconcile", cid))
    assert one(b, "a", 3, {"op": "reconcile", "call_id": cid}) == P.ok({"disposition": "happened"})
    assert RAN.count(("reconcile", cid)) == asked                        # answered from the ledger
    assert one(b, "a", 1, {"op": "do", "text": "x", "unsure": True}) == P.ok({"resolved": "happened"})
    assert one(b, "b", 4, {"op": "reconcile", "call_id": cid}) == P.refused("unknown_call")


@pytest.mark.parametrize("op", ["record_resolution", "reconcile"])
def test_a_worker_lost_between_the_ledger_write_and_its_commit(op, effect_ledger, ledger, monkeypatch):
    """II.5 recovery: one resolution, the same answer, the state change committed the next time."""
    b = bench(Reconciling)
    cid = unsure(b, 1)
    SAID["reconcile"] = "not_happened" if op == "reconcile" else "unknown"
    real = Ledger.resolve

    def lost(self, call_id, resolution):
        real(self, call_id, resolution)
        raise Crash()
    monkeypatch.setattr(Ledger, "resolve", lost)
    req = decision(cid, "happened") if op == "record_resolution" else {"op": "reconcile", "call_id": cid}
    b.send("a", (2, req))
    with pytest.raises(Crash):
        b.s.run()
    assert ledger.row(cid)["resolution"] is not None and b.kept()[0] == (1, "uncertain")
    monkeypatch.setattr(Ledger, "resolve", real)
    out = b.ask("a")[2]
    if op == "record_resolution":
        assert out == P.ok({"recorded": "r1"})
    else:
        assert out == P.ok({"disposition": "not_happened"}) and RAN.count(("reconcile", cid)) == 1
    assert b.kept() == [(1, "done"), (2, "done")]
    db = effects.connect(effects.ledger().path)
    assert [k for (k,) in db.execute("SELECT kind FROM log WHERE call_id = ?", (cid,))].count("resolved") == 1


def test_a_worker_lost_between_the_reconcile_hook_and_its_ledger_write(effect_ledger, ledger, monkeypatch):
    b = bench(Reconciling)
    cid = unsure(b, 1)
    SAID["reconcile"] = "happened"
    real = Ledger.resolve

    def lost(self, call_id, resolution):
        raise Crash()
    monkeypatch.setattr(Ledger, "resolve", lost)
    b.send("a", (2, {"op": "reconcile", "call_id": cid}))
    with pytest.raises(Crash):
        b.s.run()
    assert ledger.row(cid)["resolution"] is None
    monkeypatch.setattr(Ledger, "resolve", real)
    assert b.ask("a") == {2: P.ok({"disposition": "happened"})} and RAN.count(("reconcile", cid)) == 2  # asked again, same answer
    assert ledger.row(cid)["resolution"]["resolution_id"] == "reconcile:" + cid


# ---- unsettled, describe ---------------------------------------------------------------------------------------------


def test_unsettled_lists_oldest_first_in_pages(effect_ledger):
    b = bench()
    calls = [unsure(b, k) for k in range(5)]
    assert one(b, "a", 10, do()) == P.ok({"n": 6, "text": "x"})          # settled calls are never listed
    first = one(b, "a", 11, {"op": "unsettled", "limit": 2})["ok"]
    assert [c["call_id"] for c in first["calls"]] == calls[:2] and [c["key"] for c in first["calls"]] == [0, 1]
    assert all(c["op"] == "do" and isinstance(c["since"], int) for c in first["calls"])
    assert one(b, "a", 12, decision(calls[2], "happened")) == P.ok({"recorded": "r1"})
    rest = one(b, "a", 13, {"op": "unsettled", "limit": 2, "cursor": first["next"]})["ok"]
    assert [c["call_id"] for c in rest["calls"]] == calls[3:] and "next" not in rest
    assert one(b, "b", 1, {"op": "unsettled"}) == P.ok({"calls": []})    # another end's are not its own
    assert b.ask("a", (14, {"op": "unsettled", "limit": 0}), (15, {"op": "unsettled", "limit": 65}),
                 (16, {"op": "unsettled", "cursor": "x"})) == {k: P.refused("bad_request") for k in (14, 15, 16)}


def test_describe_says_what_the_tool_promises(effect_ledger):
    out = one(bench(Dedup), "a", 1, {"op": "describe"})["ok"]
    assert out["effects"] == {"class": "deduplicated", "repeat_safe": ["do"], "effect_free": ["look"], "supersedable": ["do"],
                              "fences": ["process_gone"], "reconcile": False, "unresolved_limit": 64, "retain_results": True,
                              "dedup_ttl_ms": 60_000}
    assert set(out["ops"]) == {"do", "look", "note"} and all(o["revision"].startswith("sha256:") for o in out["ops"].values())
    again = one(bench(Again), "a", 1, {"op": "describe"})["ok"]
    assert again["ops"]["do"]["revision"] != out["ops"]["do"]["revision"]  # another class, another revision
    assert one(bench(Reconciling), "a", 1, {"op": "describe"})["ok"]["effects"]["reconcile"] is True
    r = one(bench(Reader), "a", 1, {"op": "describe"})["ok"]["effects"]
    assert r["class"] == "read" and "dedup_ttl_ms" not in r and "effect_deadline_ms" not in r


def test_values_that_change_an_answers_meaning_come_from_the_state():
    """F1: a declared value is a method of the state, never of a Worker's configuration."""
    class Fixed(Once):
        type = "t.fixed"

        def effect_deadline_ms(self, s):
            return s.ledger_seq * 1000      # a stand-in for a field fixed when the executor is made
    t = Fixed()
    assert t.described(ToolState(ledger_seq=7))["effects"]["effect_deadline_ms"] == 7000
    assert "deadline" in t.fences(ToolState(ledger_seq=7))


def test_an_uncertain_answer_keeps_its_calls_name_when_cut():
    assert bounds.fit(P.uncertain("c" * 64), 10, ran=True) == P.uncertain("c" * 64)


# ---- the control states SERVE, RECOVER, ADOPT and the shared bookkeeping K (II.5) ----------------------------------


def calls_sent_by_it(b: Bench) -> list:
    from entelia.wire import Write
    return [m for name, _, ss in b.s.journal if name == "it" for s in ss if isinstance(s, Write)
            for m in s.value if isinstance(P.Call.from_bytes(m), P.Call)]


def test_an_intent_found_at_serves_start_enters_recover_before_any_call_is_served(effect_ledger):
    def left(own):  # by a Worker that died right after the intent and its reservation
        job = Job(own.a, 1, do())
        call = effects.Call(Once(), ToolState(), job, "nonrepeatable", [1, 0])
        call.reserve()
        return ToolState(record=[Kept(job, St.INTENT, call_id=call.call_id, made=[1, 0])])
    b = bench(make=left)
    cid = b.state.record[0].call_id
    b.send("a", (2, do("y")))
    b.s.run()
    assert [(m.key, m.out) for m in b.me.read(P.Reply)] == [(1, P.uncertain(cid)), (2, P.ok({"n": 1, "text": "y"}))]
    assert steps(b.s) == [tool.SERVE, tool.RECOVER, tool.SERVE] and RAN == [2]       # the intent closed, never invoked
    judged(b.s)


def test_recover_closes_each_intent_in_a_commit_of_its_own(effect_ledger):
    def left(own):
        kept = []
        for key in (1, 2):
            job = Job(own.a, key, do(str(key)))
            kept.append(Kept(job, St.INTENT, call_id=effects.Call(Once(), ToolState(), job, "nonrepeatable", [1, 0]).call_id,
                             made=[1, 0]))
        return ToolState(record=kept)
    b = bench(make=left)
    b.s.run()
    assert b.kept() == [(1, "uncertain"), (2, "uncertain")] and RAN == []
    recovering = [ss for ss in b.commits if any(type(s).__name__ == "Write" for s in ss)]
    assert len(recovering) == 2             # one reply in each


def test_an_orphan_is_adopted_after_the_operators_ledger_write_never_sooner_than_adopt_next(effect_ledger, ledger, monkeypatch):
    clock = {"now": 1_000_000}
    monkeypatch.setattr(tool, "now_ms", lambda: clock["now"])
    b = bench()
    cid = unsure(b, 1)
    b.give_back("a")                        # nobody can settle it through the protocol any more
    assert b.kept() == [(1, "uncertain")] and b.state.adopt_next == 1_000_000 + tool.ADOPT_WAIT_MS
    assert tool.ADOPT in steps(b.s) and b.own["a"] in b.s.incoming                  # looked up once; the channel stays
    ledger.resolve(cid, {"resolution_id": "op-1", "call_id": cid, "disposition": "happened", "by": "operator",
                         "at": 1, "basis": "statement", "retry": "none"})
    clock["now"] += tool.ADOPT_WAIT_MS - 1
    assert one(b, "b", 1, {"op": "describe"})["ok"] and [k.call_id for k in b.state.record if k.st is St.UNCERTAIN] == [cid]
    # not before ``adopt_next``
    clock["now"] += 1
    assert one(b, "b", 2, {"op": "describe"})["ok"]                                # the first activation after it
    assert [k for k in b.state.record if k.st is St.UNCERTAIN] == [] and b.own["a"] not in b.s.incoming   # adopted; K closed it
    judged(b.s)


def test_a_pending_lookup_wakes_by_itself_and_new_input_waits_a_tick_at_most(effect_ledger, ledger, monkeypatch):
    """README §8a: with an orphan, ``SERVE`` rests with ``RetryLater(min(adopt_next − now, tick))``: the lookup is made at
    ``adopt_next`` with no other traffic, and a call that arrives meanwhile is answered within a tick."""
    b = bench()
    monkeypatch.setattr(tool, "now_ms", lambda: 1_000_000 + b.s.time)
    cid = unsure(b, 1)
    b.give_back("a")
    assert b.state.adopt_next > 1_000_000 + b.s.time + timed.TICK_MS
    assert b.s.executors["it"].not_before - b.s.rested_at["it"] <= timed.TICK_MS
    assert taken_within_a_tick(b, "b", (1, {"op": "describe"}), timed.TICK_MS)["ok"]
    ledger.resolve(cid, {"resolution_id": "op-1", "call_id": cid, "disposition": "happened", "by": "operator",
                         "at": 1, "basis": "statement", "retry": "none"})
    b.s.time = b.state.adopt_next - 1_000_000           # nothing arrives: woken by its own time
    b.s.run()
    assert [k for k in b.state.record if k.st is St.UNCERTAIN] == [] and b.own["a"] not in b.s.incoming
    judged(b.s)


def test_the_shared_bookkeeping_starts_no_request(effect_ledger):
    b = bench(Reconciling)
    cid = unsure(b, 1)
    r = resolver(b, "a", 2, [cid])
    b.ask(r, (1, check(cid, "happened")), (2, decision(cid, "happened")))
    b.give_back("b")
    assert calls_sent_by_it(b) == []        # over every commit of the scenario

    class Calls(Once):
        type = "t.calls"

        def close_returned(self, ctx):
            if ctx.state.next_key == 0:
                self.call(ctx, next(iter(ctx.view.endpoints)), {"op": "x"}, "x")
    c = bench(Calls)
    c.send("a", (1, do()))
    with pytest.raises(AssertionError, match="starts no request"):
        c.s.run()


def test_adopt_wait_ms_is_fixed_at_creation():
    t = Once()
    assert t.check(None, ToolState()) and not t.check(None, ToolState(adopt_wait_ms=0))
    assert not t.check(ToolState(), ToolState(adopt_wait_ms=5)) and t.check(ToolState(adopt_wait_ms=5), ToolState(adopt_wait_ms=5))
