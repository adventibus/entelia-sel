"""SEL's reference Model against model.md, in one process without a server or a model service: one test per handler row
(M1–M13), the state functions ``serve`` (here ``serving``) and ``stopping`` with a Worker lost after each of their
commits, every backend fault of §II.6 under ``read`` and ``idempotent``, and the protocol of Part I (describe, the
retry bound, ``wait_s``, ``Stop`` through the management end). The backends are fakes and the scripted driver."""

from __future__ import annotations

import pytest
import entelia_model
from entelia.testing.system import crash_everywhere
from entelia_model import Model, ModelState, Retry, targets
from entelia_model.protocol import result
from entelia_std import effects, runtime
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from inprocess import Bench, judged, steps, taken_within_a_tick

SENT: list = []                 # what reached a fake backend, in order: (text, call_id); it outlives any Worker
PLAN: dict = {}                 # text → the outcomes of its next attempts, in order; then ``ok``
NOW = {"s": None}               # the system whose step counter is the Worker's clock (ms)


class Fake:
    """A backend whose failures are its plan's (§II.6)."""
    effect = "read"

    def __init__(self, cfg, conn) -> None:
        pass

    def infer(self, model, request):
        text = request["messages"][-1].get("text", "")
        what = PLAN.get(text, []).pop(0) if PLAN.get(text) else "ok"
        if what != "notsent":
            SENT.append((text, effects.current_call_id()))
        if what == "notsent":
            raise targets.NotSent("refused to connect")
        if what == "429":
            raise targets.Rejected("rate_limited")
        if what == "lost":
            raise targets.Lost("HTTP 503")
        if what == "unreadable":
            raise targets.Unreadable("200, and no JSON")
        if what == "boom":
            raise ValueError("a driver's own mistake")
        if what == "badstop":
            return {"text": "x", "calls": [], "stop": "maybe"}
        if what.startswith("rejected:") or what in ("too_long", "unauthorized", "unknown_model"):
            raise targets.Rejected(what)
        return result(f"{model}: {text}", usage={"input_tokens": 3, "output_tokens": 2}, model="m-served")


class Acting(Fake):
    effect = "nonrepeatable"


@pytest.fixture(autouse=True)
def fakes(effect_ledger, monkeypatch):
    SENT.clear()
    PLAN.clear()
    runtime.configure({**effect_ledger, "model_drivers": {"ref-fake": f"{__name__}:Fake", "ref-acting": f"{__name__}:Acting"},
                       "model_services": {"plain": {}, "idem": {"effect": "idempotent"}}})
    import entelia_model
    monkeypatch.setattr(entelia_model, "now_ms", lambda: NOW["s"].time if NOW["s"] is not None else 0)
    yield effect_ledger
    NOW["s"] = None


def bench(service: str = "plain", driver: str = "ref-fake", **fields) -> Bench:
    b = Bench(Model, lambda own: ModelState(target={"driver": driver, "service": service}, model="m", manage=own.m,
                                            retry_s=fields.pop("retry_s", 30), **fields), callers="abm")
    NOW["s"] = b.s
    return b


def infer(text: str = "hi", **more) -> dict:
    return {"op": "infer", "messages": [{"role": "user", "text": text}], **more}


def one(b: Bench, who, key, req) -> dict:
    return b.ask(who, (key, req))[key]


def rows(fakes) -> list:
    return list(Ledger(fakes["effect_ledger"], fakes["system_namespace"]).rows())


# ---- M1–M13 ------------------------------------------------------------------------------------------------


def test_m1_an_inference_is_answered_with_usage_model_and_parts():
    b = bench()
    out = one(b, "a", 1, infer())
    # one text part: ``parts`` would say nothing ``text`` does not, so it is not written (model.md §4.1)
    assert out == P.ok({"text": "m: hi", "calls": [], "stop": "end", "usage": {"input_tokens": 3, "output_tokens": 2},
                        "model": "m-served"})
    assert b.kept() == [(1, "done")] and len(b.commits) == 1
    judged(b.s)


def test_m1_the_scripted_driver_names_its_script_and_reads_text_parts():
    b = Bench(Model, lambda own: ModelState())
    out = one(b, "a", 1, {"op": "infer", "messages": [{"role": "user", "parts": [{"type": "text", "text": "a"},
                                                                                 {"type": "text", "text": "b"}]}]})
    assert out["ok"]["text"] == "ab" and out["ok"]["model"] == "echo" and out["ok"]["usage"] is None


@pytest.mark.parametrize("service", ["plain", "idem"])
def test_m2_a_request_out_of_form_is_refused_by_the_handler_with_nothing_sent_or_reserved(service, fakes):
    b = bench(service, limits={"tools": False})
    bad = {1: ({"op": "infer", "messages": []}, "bad_request"), 2: (infer(wait_s=0), "bad_request"),
           3: (infer(wait_s=31), "bad_request"), 4: (infer(wait_s=True), "bad_request"),
           5: ({"op": "infer", "messages": [{"role": "robot"}]}, "bad_message"),
           6: ({"op": "infer", "messages": [{"role": "user", "text": "x", "parts": []}]}, "bad_message"),
           7: ({"op": "infer", "messages": [{"role": "user", "parts": [{"type": "image", "data": "…"}]}]}, "unsupported: image"),
           8: ({"op": "infer", "messages": [{"role": "user", "parts": [{"type": "video"}]}]}, "bad_message"),
           9: ({**infer(), "tools": [{"description": "no name"}]}, "bad_tool"),
           10: ({**infer(), "tools": [{"name": "t"}]}, "unsupported: tools"),
           11: ({"op": "infer", "messages": [{"role": "tool", "id": "c", "content": 1, "error": "yes"}]}, "bad_message")}
    assert b.ask("a", *((k, r) for k, (r, _) in bad.items())) == {k: P.refused(why) for k, (_, why) in bad.items()}
    assert SENT == [] and b.state.record == [] and rows(fakes) == []
    assert "ok" in one(b, "a", 20, infer(wait_s=30)) and "ok" in one(b, "a", 21, {"op": "infer", "messages": [
        {"role": "tool", "id": "c", "content": "failed", "error": True}]})


def test_m3_describe_says_what_was_fixed_at_creation_the_same_on_every_worker():
    make = lambda own: ModelState(target={"driver": "ref-fake", "service": "plain"}, model="m", retry_s=90,  # noqa: E731
                                  limits={"context_tokens": 1000, "tools": False}, options={"maxTokens": 5})
    b = Bench(Model, make)
    NOW["s"] = b.s
    out = one(b, "a", 1, {"op": "describe"})["ok"]
    assert {k: v for k, v in out.items() if k not in ("effects", "ops")} == {
        "model": "m", "context_tokens": 1000, "output_tokens": None, "input_parts": ["text"], "tools": False,
        "streaming": True, "options": {"maxTokens": 5}, "retry_s": 90, "fallback": False,
        "timed": {"adopt_ms": 60_000}}      # tool.md change 3: the adoption setting, every Tool's
    assert out["effects"]["class"] == "read" and out["effects"]["repeat_safe"] == ["infer"] and out["effects"]["reconcile"] is False
    assert out["effects"]["supersedable"] == [] and list(out["ops"]) == ["infer"]
    runtime.configure({**runtime.config(), "model_timeout_s": 1, "claude_effort": "high"})      # another Worker
    assert one(b, "b", 1, {"op": "describe"})["ok"] == out

    def revision(**fields):
        s = ModelState(**{"model": "m", "limits": {"context_tokens": 1000, "tools": False}, "options": {"maxTokens": 5}, **fields})
        return Model().revision(s, "infer")
    assert revision() == out["ops"]["infer"]["revision"]
    assert len({revision(), revision(model="n"), revision(options={}), revision(limits={}), revision(effect="idempotent")}) == 5
    assert revision(retry_s=5, fallback=True) == revision()            # not what the operation takes


def test_m3_describe_of_a_non_read_class_publishes_no_repeat_safety_and_the_deadline_fence():
    b = bench("idem", effect_deadline_ms=60_000, effect="idempotent")
    eff = one(b, "a", 1, {"op": "describe"})["ok"]["effects"]
    assert eff["class"] == "idempotent" and eff["repeat_safe"] == [] and eff["fences"] == ["deadline"]
    assert eff["effect_deadline_ms"] == 60_000


def test_m4_m5_settlement_of_a_read_model_and_unknown_operations():
    b = bench()
    got = b.ask("a", (1, {"op": "check_effect", "call_id": "c", "disposition": "happened"}), (2, {"op": "unsettled"}),
                (3, {"op": "reconcile", "call_id": "c"}), (4, {"op": "chat"}))
    assert got == {1: P.refused("unknown_call"), 2: P.refused("unknown_call"), 3: P.refused("unknown_op"), 4: P.refused("unknown_op")}
    i = bench("idem", effect="idempotent")
    assert one(i, "a", 1, {"op": "reconcile", "call_id": "c"}) == P.refused("unknown_op")
    assert one(i, "a", 2, {"op": "unsettled"}) == P.ok({"calls": []})


def test_m7_a_reply_to_nothing_is_read_and_counted_and_not_answered():
    b = bench()
    b.send("a", P.Reply(3, {"op": "x"}, P.ok()))
    b.s.run()
    assert b.state.strays == 1 and b.me.read(P.Reply) == []


def test_m8_m9_stop_through_a_calling_end_and_withdraw_are_read_with_no_effect():
    b = bench()
    PLAN["slow"] = ["429"]
    b.send("a", P.Stop(), (1, infer("slow")), P.Withdraw(key=1))
    b.send("m", P.Withdraw(key=7))
    b.s.run()
    assert not b.state.stopping and b.state.strays == 3
    assert b.me.read(P.Reply) and SENT == [("slow", None), ("slow", None)]    # still served, and answered
    b.give_back("a")
    assert b.own["a"] not in b.s.incoming                                 # nothing left unread: closed
    n = Bench(Model, lambda own: ModelState())                            # made with no management end
    n.send("a", P.Stop())
    n.s.run()
    assert not n.state.stopping and n.state.strays == 1 and "ok" in one(n, "a", 1, infer())


def test_m11_through_the_management_end_only_describe():
    b = bench()
    got = b.ask("m", (1, infer()), (2, {"op": "describe"}))
    assert got[1] == P.refused("not_permitted") and got[2]["ok"]["model"] == "m" and SENT == []


def test_m8a_stop_through_the_management_end_gives_every_end_back_and_ends():
    b = bench()
    assert "ok" in one(b, "a", 1, infer())
    b.send("m", P.Stop())
    b.s.run()
    assert b.s.named("std.model") == []                                   # terminated
    assert {b.own[n] for n in "abm"} <= b.me.endpoints                    # every end given back over itself
    judged(b.s)


def stopping_with_calls(service="plain", effect="read"):
    """A Model that accepted ``Stop`` while it had answered key 1 and had read nothing else."""
    def make(own):
        job = Job(own.a, 1, infer())
        return ModelState(target={"driver": "ref-fake", "service": service}, model="m", manage=own.m, effect=effect,
                          stopping=True, record=[Kept(job, St.DONE, P.ok(result("m: hi")))])
    b = Bench(Model, make, callers="abm")
    NOW["s"] = b.s
    return b


def test_m12_m13_after_stop_a_repeat_is_answered_from_the_record_and_anything_new_is_ending():
    b = stopping_with_calls()
    b.send("a", (1, infer()), (2, infer()), (3, {"op": "describe"}), (4, {"op": "resolver", "calls": ["c"], "rights": ["check"]}))
    b.send("m", (1, {"op": "describe"}), (2, infer()))
    b.s.run()
    by_a = {m.key: m.out for m in b.me.read(P.Reply, b.out["a"])}
    by_m = {m.key: m.out for m in b.me.read(P.Reply, b.out["m"])}
    assert by_a == {1: P.ok(result("m: hi")), 2: P.refused("ending"), 3: P.refused("ending"), 4: P.refused("ending")}
    assert by_m == {1: P.refused("ending"), 2: P.refused("not_permitted")}
    assert SENT == [] and b.s.named("std.model") == []                    # nothing left unread at the give-back
    judged(b.s)


def test_m12_after_stop_a_non_read_model_still_serves_settlement(fakes):
    b = bench("idem", effect="idempotent")
    PLAN["x"] = ["unreadable"]
    out = one(b, "a", 1, infer("x"))
    cid = P.uncertain_call(out)
    assert cid and b.kept() == [(1, "uncertain")]
    b.s.executors["it"].data = __import__("entelia").codec.typed(Model.type, ModelState.from_value(
        {**b.state.to_value(), "stopping": True}).to_value())
    got = b.ask("a", (2, {"op": "check_effect", "call_id": cid, "disposition": "happened"}), (3, {"op": "unsettled"}), (4, infer()))
    assert got[2]["ok"]["allowed"] is True and [c["call_id"] for c in got[3]["ok"]["calls"]] == [cid]
    assert got[4] == P.refused("ending") and b.s.named("std.model") == []
    assert Ledger(fakes["effect_ledger"], fakes["system_namespace"]).row(cid)["resolution"] is None   # stays for the operator


# ---- serve: the retry bound, no head-of-line blocking ------------------------------------------------------


def test_a_call_waiting_out_a_passing_failure_never_holds_up_the_others():
    b = bench()
    PLAN["slow"] = ["429", "429"]
    b.send("a", (1, infer("slow")), (2, infer("fast")))
    b.s.activate("it")
    r = b.state.retrying
    assert [(x.key, x.since, x.next, x.last) for x in r] == [(1, 0, 1000, "rate_limited")]
    assert {m.key: m.out["ok"]["text"] for m in b.me.read(P.Reply)} == {2: "m: fast"}      # served while 1 waits
    b.s.run()
    assert [m.out["ok"]["text"] for m in b.me.read(P.Reply)] == ["m: slow"] and b.state.retrying == []
    assert sorted(t for t, _ in SENT) == ["fast", "slow", "slow", "slow"]
    judged(b.s)


@pytest.mark.parametrize("failure,why", [("429", "rate_limited"), ("lost", "unavailable"), ("notsent", "unavailable")])
def test_past_the_retry_bound_a_read_call_is_refused_by_its_last_failure(failure, why):
    b = bench(retry_s=5)
    PLAN["down"] = [failure] * 100
    assert one(b, "a", 1, infer("down")) == P.refused(why)
    tried = len([1 for t, _ in SENT if t == "down"]) if failure != "notsent" else 100 - len(PLAN["down"])
    assert 3 <= tried <= 6 and b.state.retrying == [] and b.kept() == [(1, "done")]
    assert one(b, "a", 1, infer("down")) == P.refused(why)              # recorded: the same answer, nothing sent
    judged(b.s)


def test_wait_s_shortens_the_bound_for_its_request_and_is_part_of_its_identity():
    b = bench(retry_s=600)
    PLAN["down"] = ["lost"] * 100
    assert one(b, "a", 1, infer("down", wait_s=2)) == P.refused("unavailable")
    assert b.s.time < 10_000
    assert one(b, "a", 1, infer("down", wait_s=3)) == P.refused("conflict")


def test_a_retry_wakes_by_itself_and_new_input_waits_a_tick_at_most():
    """README §8a: ``SERVE`` rests with ``RetryLater(min(next − now, tick))``: each attempt is made at its ``next`` with no
    other traffic, and a call that arrives while a later attempt waits is answered within a tick."""
    b = bench(retry_s=600)
    PLAN["down"] = ["lost"] * 100
    b.send("a", (1, infer("down")))
    b.s.run()                               # attempts within a tick are made by their wakes; then it rests a tick at most
    [r] = b.state.retrying
    assert r.next > b.s.time and b.s.executors["it"].not_before - b.s.rested_at["it"] <= entelia_model.TICK_MS
    assert P.outcome(taken_within_a_tick(b, "b", (2, infer("hi")), entelia_model.TICK_MS)) == "ok"
    [r2] = b.state.retrying
    sent = len(SENT)
    b.s.time = r2.next                      # nothing arrives: woken by its own time
    b.s.run()
    assert len(SENT) > sent and b.state.retrying[0].since == r.since


def test_the_bound_counts_from_the_committed_since_on_every_worker():
    """A Worker lost after the ``Retry`` commit: the next one keeps ``since`` and ``next``, and does not restart the bound."""
    b = bench(retry_s=5)
    PLAN["down"] = ["lost"] * 100
    b.send("a", (1, infer("down")))
    b.s.activate("it")
    [r] = b.state.retrying
    b.s.time = 4_000
    runtime.configure({**runtime.config(), "model_timeout_s": 1})        # another Worker, another configuration
    b.s.activate("it")                                                    # SERVE: the retry is due, enters RETRY
    b.s.activate("it")                                                    # RETRY: tries again
    [r2] = b.state.retrying
    assert (r2.since, r2.next) == (r.since, 4_000 + 4_000)
    b.s.time = 5_000
    b.s.activate("it")                                                    # not due yet: passed over
    assert b.state.retrying == [r2]
    b.s.time = 8_000
    b.s.activate("it")
    b.s.activate("it")
    assert b.state.retrying == [] and [m.out for m in b.me.read(P.Reply)] == [P.refused("unavailable")]


def test_a_waiting_call_whose_caller_gave_its_end_back_is_answered_at_once_and_the_channel_closes():
    b = bench(retry_s=600)
    PLAN["down"] = ["429"] * 100
    b.send("a", (1, infer("down")))
    b.s.activate("it")
    b.give_back("a")
    assert b.state.retrying == [] and b.own["a"] not in b.s.incoming and b.s.time < 5_000


def test_the_class_grows_before_the_first_serving_and_the_ttl_comes_with_it(fakes):
    class Dedup(Fake):
        effect = "deduplicated"
        dedup = {"ttl_ms": 30_000, "equal": "key and body", "failed": "the key returns the first result"}
    globals()["Dedup"] = Dedup
    runtime.configure({**runtime.config(), "model_drivers": {**runtime.config()["model_drivers"], "ref-dedup": f"{__name__}:Dedup"}})
    b = bench(driver="ref-dedup")
    assert "ok" in one(b, "a", 1, infer())
    assert (b.state.effect, b.state.dedup_ttl_ms) == ("deduplicated", 30_000)
    assert rows(fakes)[0]["limits"] == {"dedup_ttl_ms": 30_000}
    runtime.configure({**runtime.config(), "model_drivers": {**runtime.config()["model_drivers"], "ref-dedup": f"{__name__}:Fake"}})
    assert "ok" in one(b, "a", 2, infer()) and (b.state.effect, b.state.dedup_ttl_ms) == ("deduplicated", 30_000)
    assert one(b, "a", 3, {"op": "describe"})["ok"]["effects"]["dedup_ttl_ms"] == 30_000


# ---- backend faults (§II.6), under read and idempotent -----------------------------------------------------


@pytest.mark.parametrize("fault,read,other", [
    ("too_long", P.refused("too_long"), P.refused("too_long")),
    ("unauthorized", P.refused("unauthorized"), P.refused("unauthorized")),
    ("unknown_model", P.refused("unknown_model"), P.refused("unknown_model")),
    ("rejected: 422", P.refused("rejected: 422"), P.refused("rejected: 422")),
    ("unreadable", P.refused("bad_response"), "uncertain"),
    ("boom", P.refused("bad_response"), "uncertain"),
    ("badstop", P.refused("bad_response"), "uncertain"),
])
def test_a_backend_fault_is_answered_by_its_kind(fault, read, other, fakes):
    b = bench()
    PLAN["x"] = [fault, "ok"]
    assert one(b, "a", 1, infer("x")) == read and len(SENT) == 1          # never retried
    i = bench("idem")
    PLAN["x"] = [fault, "ok"]
    out = one(i, "a", 1, infer("x"))
    assert i.state.effect == "idempotent" and len(SENT) == 2
    if other == "uncertain":
        cid = P.uncertain_call(out)
        assert cid and i.kept() == [(1, "uncertain")] and fakes and Ledger(
            fakes["effect_ledger"], fakes["system_namespace"]).row(cid)["results"][-1][0] == "uncertain"
    else:
        assert out == other and i.kept() == [(1, "done")]


@pytest.mark.parametrize("last,why", [("lost", None), ("429", "rate_limited"), ("notsent", "unavailable")])
def test_an_idempotent_call_past_the_bound_is_uncertain_once_an_attempt_may_have_landed(last, why, fakes):
    i = bench("idem", retry_s=5)
    PLAN["x"] = [last] * 100
    out = one(i, "a", 1, infer("x"))
    if why is None:
        assert P.uncertain_call(out) and i.kept() == [(1, "uncertain")]
        assert len({c for _, c in SENT}) == 1 and None not in {c for _, c in SENT}      # the same call each time
    else:
        assert out == P.refused(why) and i.kept() == [(1, "done")]
    PLAN["y"] = ["lost", "429", "429"] + ["429"] * 100                    # landed once: never refused after
    assert P.uncertain_call(one(i, "a", 2, infer("y")))


def test_a_nonrepeatable_model_answers_at_once_and_never_retries(fakes):
    b = bench(driver="ref-acting")
    PLAN["x"] = ["429"]
    PLAN["y"] = ["lost"]
    got = b.ask("a", (1, infer("x")), (2, infer("y")))
    assert got[1] == P.refused("rate_limited") and P.uncertain_call(got[2]) and len(SENT) == 2


# ---- stopping ---------------------------------------------------------------------------------------------


def test_stopping_answers_a_waiting_call_ending_without_an_attempt_and_one_read_before_stop():
    b = bench(retry_s=600)
    PLAN["down"] = ["429"] * 100
    b.send("a", (1, infer("down")))
    b.s.activate("it")
    assert b.state.retrying
    b.send("b", (1, infer("read before stop")))
    b.send("m", P.Stop())
    b.s.activate("it")                                                    # the handlers: M1, then M8a
    assert b.state.stopping
    b.s.run()
    got = {(m.key, m.out.get("refused") or m.out["ok"]["text"]) for m in b.me.read(P.Reply)}
    assert got == {(1, "ending"), (1, "m: read before stop")}
    assert [t for t, _ in SENT].count("down") == 1 and b.s.named("std.model") == []
    judged(b.s)


def test_stopping_a_waiting_call_that_may_have_landed_is_uncertain_never_ending(fakes):
    b = bench("idem", retry_s=600)
    PLAN["x"] = ["lost"] * 100
    b.send("a", (1, infer("x")))
    b.s.activate("it")
    b.send("m", P.Stop())
    b.s.run()
    [m] = b.me.read(P.Reply)
    assert P.uncertain_call(m.out) and b.s.named("std.model") == []
    assert Ledger(fakes["effect_ledger"], fakes["system_namespace"]).row(P.uncertain_call(m.out))["resolution"] is None


# ---- a Worker lost after every commit ---------------------------------------------------------------------


@pytest.mark.parametrize("service", ["plain", "idem"])
def test_a_worker_lost_after_every_commit_of_serve_and_stopping(service, fakes):
    """One answer per key; the bound never restarted; for ``idempotent``, every attempt the same call."""
    def build():
        SENT.clear()
        PLAN.clear()
        PLAN["flaky"] = ["429", "lost" if service == "plain" else "429"]
        PLAN["bad"] = ["unauthorized"]
        b = bench(service, retry_s=600)
        b.s.b, b.s.got, b.s.stopped = b, {}, False
        b.send("a", (1, infer("flaky")), (2, infer("ok")), (3, {"op": "describe"}), (4, infer("bad")),
               (5, {"op": "infer", "messages": []}))
        return b.s

    def drive(s):
        NOW["s"] = s
        s.run()
        s.got |= {(m.key, m.req["op"]): m.out for m in s.b.me.read(P.Reply)}
        if not s.stopped:
            s.stopped = True
            s.b.send("m", P.Stop())
        s.run()
        s.got |= {(m.key, m.req["op"]): m.out for m in s.b.me.read(P.Reply)}

    def holds(s):
        got = s.got
        assert got[(1, "infer")]["ok"]["text"] == "m: flaky" and got[(2, "infer")]["ok"]["text"] == "m: ok"
        assert got[(3, "describe")]["ok"]["model"] == "m" and got[(4, "infer")] == P.refused("unauthorized")
        assert got[(5, "infer")] == P.refused("bad_request") and len(got) == 5
        assert s.named("std.model") == []
        if service == "idem":
            assert len({c for t, c in SENT if t == "flaky"}) == 1
        judged(s)
    assert crash_everywhere(build, drive, holds) >= 6


# ---- the control states (§II.5): SERVE attempts once, RETRY retries, ENDING ends -------------------------------------


def test_serve_attempts_a_call_once_and_retry_is_entered_only_with_a_due_retry():
    b = bench(retry_s=600)
    PLAN["slow"] = ["429"]
    b.send("a", (1, infer("slow")))
    b.s.activate("it")
    [r] = b.state.retrying
    assert SENT == [("slow", None)] and b.state.step == "SERVE" and r.next == r.since + 1000
    b.s.activate("it")                                                    # not due: SERVE rests, nothing sent again
    assert SENT == [("slow", None)] and b.state.step == "SERVE"
    b.s.time = r.next
    b.s.activate("it")                                                    # due: SERVE enters RETRY, which attempts
    assert b.state.step == "RETRY" and SENT == [("slow", None)]
    b.s.activate("it")
    assert b.state.step == "SERVE" and b.state.retrying == [] and [m.out["ok"]["text"] for m in b.me.read(P.Reply)] == ["m: slow"]
    assert steps(b.s) == ["SERVE", "RETRY", "SERVE"]
    judged(b.s)


def test_retry_pauses_grow_and_are_at_most_a_minute():
    b = bench(retry_s=600)
    PLAN["down"] = ["lost"] * 1000
    b.send("a", (1, infer("down")))
    b.s.activate("it")
    pauses = []
    while b.state.retrying:
        [r] = b.state.retrying
        b.s.time = r.next
        b.s.activate("it")                  # SERVE → RETRY
        b.s.activate("it")                  # RETRY: attempted, ``next`` committed
        if b.state.retrying:
            pauses.append(b.state.retrying[0].next - b.s.time)
    assert pauses == sorted(pauses) and max(pauses) == 60_000 and pauses[0] >= 1000
    assert [m.out for m in b.me.read(P.Reply)] == [P.refused("unavailable")]


def test_ending_answers_waiting_calls_then_gives_every_end_back_and_ended_terminates():
    b = bench(retry_s=600)
    PLAN["down"] = ["429"] * 100
    b.send("a", (1, infer("down")))
    b.s.activate("it")
    b.send("m", P.Stop())
    b.s.run()
    assert steps(b.s) == ["SERVE", "ENDING", "ENDED"] and b.s.named("std.model") == []
    assert [m.out for m in b.me.read(P.Reply)] == [P.refused("ending")] and [t for t, _ in SENT] == ["down"]
    judged(b.s)
