"""SEL's reference Model against model.md, in one process without a server or a model service: one test per handler row
(M1–M13), the state functions ``SERVE``, ``RETRY`` and ``ENDING`` with a Worker lost after each of their commits, every
backend fault of §II.5.1 under ``read`` and ``idempotent``, and the protocol of Part I (describe, the retry bound,
``wait_s``, ``Stop`` through the management end, attempts counted in committed state, the budget). The retries are woken
by a ``std.wait`` that ``RETRY`` keeps (§II.9 changes 1–6). The backends are fakes and the scripted driver."""

from __future__ import annotations

import pytest
import entelia_model
from entelia import codec
from entelia.errors import ActivationOver
from entelia.testing.system import crash_everywhere
from entelia.wire import Comp, Endpoint, Init, Spawn, Xfer
from entelia_model import Model, ModelState, Try, targets
from entelia_model.protocol import result
from entelia_std import bounds, effects, runtime, timing
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from inprocess import Bench, judged, steps

SENT: list = []                 # what reached a fake backend, in order: (text, call_id); it outlives any Worker
PLAN: dict = {}                 # text → the outcomes of its next attempts, in order; then ``ok``
NOW = {"s": None}               # the system whose step counter is the Worker's clock (ms)
COUNTED: list = []              # at each backend call: the attempts the committed state counted for it


class Fake:
    """A backend whose failures are its plan's (§II.6)."""
    effect = "read"

    def __init__(self, cfg, conn) -> None:
        pass

    def infer(self, model, request):
        text = request["messages"][-1].get("text", "")
        what = PLAN.get(text, []).pop(0) if PLAN.get(text) else "ok"
        if NOW["s"] is not None and "it" in NOW["s"].executors:
            COUNTED.append([t.attempts for t in NOW["s"].state("it").trying])
        if what != "notsent":
            SENT.append((text, effects.current_call_id()))
        if what == "die":
            raise ActivationOver("the Worker is lost during the call")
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
        if what == "rejected" or what in ("too_long", "unauthorized", "unknown_model"):
            raise targets.Rejected(what, **({"status": 422} if what == "rejected" else {}))
        usage = None if what == "nousage" else {"input_tokens": 3, "output_tokens": 2}
        return result(f"{model}: {text}", usage=usage, model="m-served")


class Acting(Fake):
    effect = "nonrepeatable"


class Streaming(Fake):
    def infer_stream(self, model, request, on_delta):
        on_delta("partial")
        return self.infer(model, request)


@pytest.fixture(autouse=True)
def fakes(effect_ledger, monkeypatch):
    SENT.clear()
    PLAN.clear()
    COUNTED.clear()
    runtime.configure({**effect_ledger, "model_drivers": {"ref-fake": f"{__name__}:Fake", "ref-acting": f"{__name__}:Acting",
                                                          "ref-stream": f"{__name__}:Streaming"},
                       "model_services": {"plain": {}, "idem": {"effect": "idempotent"}}})
    monkeypatch.setattr(timing, "clock", lambda: NOW["s"].time if NOW["s"] is not None else 0)
    yield effect_ledger
    NOW["s"] = None


def bench(service: str = "plain", driver: str = "ref-fake", **fields) -> Bench:
    b = Bench(Model, lambda own: ModelState(target={"driver": driver, "service": service}, model="m", manage=own.m,
                                            retry_s=fields.pop("retry_s", 30), **fields), callers="abm")
    NOW["s"] = b.s
    return b


def infer(text: str = "hi", **more) -> dict:
    return {"op": "infer", "messages": [{"role": "user", "text": text}], **more}


def run(s) -> None:
    """``run``, and while only sleeping Waits are left, the clock moved to the earliest one's time: the retries play out
    by their Waits, with no other traffic."""
    s.run()
    for _ in range(200):
        sleeping = [n for n in s.named("std.wait") if s.sleeping(n)]
        if not sleeping:
            return
        s.time = max(s.time, min(s.state(n).until_ms for n in sleeping))
        s.run()
    raise AssertionError("the Waits never end")


def one(b: Bench, who, key, req) -> dict:
    b.send(who, (key, req))
    run(b.s)
    return {m.key: m.out for m in b.me.read(P.Reply, b.out[who])}[key]


def rows(fakes) -> list:
    return list(Ledger(fakes["effect_ledger"], fakes["system_namespace"]).rows())


# ---- M1–M13 ------------------------------------------------------------------------------------------------


def test_m1_an_inference_is_answered_with_usage_model_and_parts():
    b = bench()
    out = one(b, "a", 1, infer())
    # one text part: ``parts`` would say nothing ``text`` does not, so it is not written (model.md §4.1)
    assert out == P.ok({"text": "m: hi", "calls": [], "stop": "end", "usage": {"input_tokens": 3, "output_tokens": 2},
                        "model": "m-served"})
    assert b.kept() == [(1, "done")] and len(b.commits) == 2      # the attempt counted, then the answer (§II.5 SERVE)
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
           7: ({"op": "infer", "messages": [{"role": "user", "parts": [{"type": "image", "data": "…"}]}]}, P.why("unsupported", what="image")),
           8: ({"op": "infer", "messages": [{"role": "user", "parts": [{"type": "video"}]}]}, "bad_message"),
           9: ({**infer(), "tools": [{"description": "no name"}]}, "bad_tool"),
           10: ({**infer(), "tools": [{"name": "t"}]}, P.why("unsupported", what="tools")),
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
        "streaming": True, "options": {"maxTokens": 5}, "retry_s": 90, "max_attempts": 16, "budget": None,
        "spent": {"tokens": 0, "priced": "0"}, "fallback": False,
        "timed": {"retry_s": 90, "adopt_ms": 60_000},      # change 2 and tool.md change 3: the retry bound and adoption
        "sizes": {"request_bytes": min(bounds.message(), bounds.state() * 2 // 3) - bounds.SMALL - bounds.result(),
                  "result_bytes": bounds.result()}}  # tool.md change 10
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
    run(b.s)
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
    r = b.state.trying
    assert [(x.key, x.attempts, x.since, x.next, x.last) for x in r] == [(1, 1, 0, 1000, "rate_limited")]
    assert {m.key: m.out["ok"]["text"] for m in b.me.read(P.Reply)} == {2: "m: fast"}      # served while 1 waits
    run(b.s)
    assert [m.out["ok"]["text"] for m in b.me.read(P.Reply)] == ["m: slow"] and b.state.trying == []
    assert sorted(t for t, _ in SENT) == ["fast", "slow", "slow", "slow"]
    judged(b.s)


@pytest.mark.parametrize("failure,why", [("429", "rate_limited"), ("lost", "unavailable"), ("notsent", "unavailable")])
def test_past_the_retry_bound_a_read_call_is_refused_by_its_last_failure(failure, why):
    b = bench(retry_s=5)
    PLAN["down"] = [failure] * 100
    assert one(b, "a", 1, infer("down")) == P.refused(why)
    tried = len([1 for t, _ in SENT if t == "down"]) if failure != "notsent" else 100 - len(PLAN["down"])
    assert 3 <= tried <= 6 and b.state.trying == [] and b.kept() == [(1, "done")]
    assert one(b, "a", 1, infer("down")) == P.refused(why)              # recorded: the same answer, nothing sent
    judged(b.s)


def test_wait_s_shortens_the_bound_for_its_request_and_is_part_of_its_identity():
    b = bench(retry_s=600)
    PLAN["down"] = ["lost"] * 100
    assert one(b, "a", 1, infer("down", wait_s=2)) == P.refused("unavailable")
    assert b.s.time < 10_000
    assert one(b, "a", 1, infer("down", wait_s=3)) == P.refused("conflict")


def test_the_bound_counts_from_the_committed_since_on_every_worker():
    """A Worker lost after the ``Try`` commit: the next one keeps ``since`` and ``next``, and does not restart the bound."""
    b = bench(retry_s=5)
    PLAN["down"] = ["lost"] * 100
    b.send("a", (1, infer("down")))
    b.s.activate("it")                                                    # SERVE: one attempt; RETRY is to keep its Wait
    [r] = b.state.trying
    b.s.time = 4_000
    runtime.configure({**runtime.config(), "model_timeout_s": 1})        # another Worker, another configuration
    b.s.activate("it")                                                    # RETRY: the attempt is due: tries again
    [r2] = b.state.trying
    assert (r2.since, r2.next, r2.attempts) == (r.since, 4_000 + 4_000, 2)
    b.s.time = 5_000
    b.s.activate("it")                                                    # not due yet: passed over
    assert b.state.trying == [r2]
    b.s.time = 8_000
    b.s.activate("it")                                                    # SERVE: due, enters RETRY
    b.s.activate("it")                                                    # RETRY: past the bound
    assert b.state.trying == [] and [m.out for m in b.me.read(P.Reply)] == [P.refused("unavailable")]


def test_a_waiting_call_whose_caller_gave_its_end_back_is_answered_at_once_and_the_channel_closes():
    b = bench(retry_s=600)
    PLAN["down"] = ["429"] * 100
    b.send("a", (1, infer("down")))
    b.s.activate("it")
    b.give_back("a")
    assert b.state.trying == [] and b.own["a"] not in b.s.incoming and b.s.time < 5_000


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
    ("rejected", P.refused("rejected", status=422), P.refused("rejected", status=422)),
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
    assert b.state.trying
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
        run(s)
        s.got |= {(m.key, m.req["op"]): m.out for m in s.b.me.read(P.Reply)}
        if not s.stopped:
            s.stopped = True
            s.b.send("m", P.Stop())
        run(s)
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


def test_serve_attempts_a_call_once_and_retry_attempts_again_and_keeps_the_wait():
    b = bench(retry_s=600)
    PLAN["slow"] = ["429"]
    b.send("a", (1, infer("slow")))
    b.s.activate("it")
    [r] = b.state.trying
    assert SENT == [("slow", None)] and r.next == r.since + 1000 and r.attempts == 1
    assert b.state.step == "RETRY" and b.state.waits == []                # SERVE never spawns: RETRY keeps the Wait
    b.s.activate("it")                                                    # RETRY: not due; the Wait for ``next``
    [w] = b.state.waits
    assert SENT == [("slow", None)] and b.state.step == "SERVE" and (w.id, w.until_ms) == ("retry:1", r.next)
    b.s.activate("it")                                                    # not due: SERVE rests, nothing sent again
    assert SENT == [("slow", None)] and b.state.step == "SERVE"
    b.s.time = r.next
    b.s.activate("it")                                                    # due: SERVE enters RETRY, which attempts
    assert b.state.step == "RETRY" and SENT == [("slow", None)]
    b.s.activate("it")
    assert b.state.step == "SERVE" and b.state.trying == [] and [m.out["ok"]["text"] for m in b.me.read(P.Reply)] == ["m: slow"]
    assert steps(b.s) == ["SERVE", "RETRY", "SERVE", "RETRY", "SERVE"]
    judged(b.s)


def test_retry_pauses_grow_and_are_at_most_a_minute():
    b = bench(retry_s=600)
    PLAN["down"] = ["lost"] * 1000
    b.send("a", (1, infer("down")))
    b.s.activate("it")
    pauses = []
    while b.state.trying:
        [r] = b.state.trying
        b.s.time = r.next
        b.s.activate("it")                  # SERVE → RETRY (the first time: RETRY, which attempts)
        b.s.activate("it")                  # RETRY: attempted, ``next`` committed (the first time: SERVE rests)
        if b.state.trying:
            pauses.append(b.state.trying[0].next - b.s.time)
    assert pauses == sorted(pauses) and max(pauses) == 60_000 and pauses[0] >= 1000
    assert len(SENT) == 16                  # at ``max_attempts`` (16), before the bound: answered at once
    assert [m.out for m in b.me.read(P.Reply)] == [P.refused("unavailable")]


def test_ending_answers_waiting_calls_then_gives_every_end_back_and_ended_terminates():
    b = bench(retry_s=600)
    PLAN["down"] = ["429"] * 100
    b.send("a", (1, infer("down")))
    b.s.activate("it")
    b.send("m", P.Stop())
    b.s.run()
    assert steps(b.s) == ["SERVE", "RETRY", "SERVE", "ENDING", "ENDED"] and b.s.named("std.model") == []
    assert [m.out for m in b.me.read(P.Reply)] == [P.refused("ending")] and [t for t, _ in SENT] == ["down"]
    judged(b.s)


# ---- model.md §II.9: its own states, the retry Wait, ending, streams, attempts and budget -------------------------


def test_model_states_are_its_own():
    """change 1: every state ``ModelState.step`` names is a function of ``Model`` itself, none inherited."""
    own = {k[1]: name for k, name in Model._table.items() if k[0] == "state"}
    assert sorted(own) == sorted(["SERVE", "RECOVER", "ADOPT", "RETRY", "ENDING", "ENDED"])
    assert all(name in vars(Model) for name in own.values()) and Model.control_field == "step"
    assert ModelState().step == "SERVE" and not hasattr(entelia_model, "TICK_MS") and not hasattr(entelia_model, "now_ms")
    for gone in ("dues", "clock_ms", "after_serving", "rest_retrying"):
        assert not hasattr(Model, gone), gone


def spawning_steps(s) -> list[str]:
    """The control state each commit of ``it`` that spawned something started from."""
    step, out = "SERVE", []
    for name, _, done in s.journal:
        if name != "it" or not done:
            continue
        if any(isinstance(x, Spawn) for x in done):
            out.append(step)
        for x in done:
            if isinstance(x, Comp) and (typed := codec.decode_typed(x.data)) is not None:
                step = typed[1].get("step", "SERVE")
    return out


def test_a_retry_is_woken_by_a_wait_with_no_other_traffic():
    """change 2: ``RETRY`` keeps a ``std.wait`` for the earliest ``Try.next``; its ``woke`` alone wakes the Model, which
    attempts again at that time, never before, and rests with no hint meanwhile."""
    b = bench(retry_s=600)
    PLAN["down"] = ["lost"]
    b.send("a", (1, infer("down")))
    b.s.run()
    [t] = b.state.trying
    [w] = b.state.waits
    assert (w.id, w.until_ms) == ("retry:1", t.next) and len(b.s.named("std.wait")) == 1 and len(SENT) == 1
    assert "it" not in b.s.rested_at                                     # no hint: the Wait wakes it
    b.s.time = t.next - 1
    b.s.run()
    assert len(SENT) == 1                                                 # never before its time
    b.s.time = t.next                                                     # nothing arrives: the Wait's time comes
    b.s.run()
    assert [m.out["ok"]["text"] for m in b.me.read(P.Reply)] == ["m: down"] and len(SENT) == 2
    assert b.state.trying == [] and b.state.waits == [] and b.s.named("std.wait") == [] and len(b.s.sent(P.Woke)) == 1
    assert "it" not in b.s.rested_at
    judged(b.s)


def test_serve_never_spawns_a_wait():
    """change 2: only ``RETRY`` (and ``ADOPT``) spawn; ``SERVE`` makes one attempt and selects."""
    b = bench(retry_s=600)
    PLAN["a"] = ["429", "lost", "429"]
    PLAN["b"] = ["lost"]
    b.send("a", (1, infer("a")), (2, infer("b")), (3, infer("c")))
    run(b.s)
    assert sorted(m.out["ok"]["text"] for m in b.me.read(P.Reply)) == ["m: a", "m: b", "m: c"]
    assert spawning_steps(b.s) and set(spawning_steps(b.s)) == {"RETRY"}
    judged(b.s)


@pytest.mark.parametrize("service,failure,why", [("plain", "429", "rate_limited"), ("plain", "lost", "unavailable"),
                                                 ("idem", "lost", None)])
def test_retry_off_answers_a_passing_failure_at_once(service, failure, why):
    """change 2: with ``retry_s: null`` a passing failure is answered at once, as if the bound had passed; no Wait."""
    b = bench(service, retry_s=None)
    PLAN["x"] = [failure, "ok"]
    out = one(b, "a", 1, infer("x"))
    assert (out == P.refused(why)) if why else P.uncertain_call(out)
    assert len(SENT) == 1 and b.state.trying == [] and b.s.named("std.wait") == [] and b.state.waits == []
    described = one(b, "a", 2, {"op": "describe"})["ok"]
    assert described["retry_s"] is None and described["timed"] == {"retry_s": None, "adopt_ms": 60_000}
    assert one(b, "a", 3, infer("y", wait_s=1)) == P.refused("bad_request")      # no wait_s is in range
    judged(b.s)


def test_a_woke_for_an_answered_retry_is_dropped():
    """change 2: the ``Try`` a Wait was kept for is answered meanwhile (its caller gave its end back); the ``woke`` that
    still comes is digested and dropped (H16): no attempt, no stray, no Wait left."""
    b = bench(retry_s=600)
    PLAN["down"] = ["429"] * 10
    b.send("a", (1, infer("down")))
    b.s.run()
    [w] = b.state.waits
    b.give_back("a")                                                      # RETRY gives the Try up; the Wait is kept
    assert b.state.trying == [] and b.state.waits == [w] and len(SENT) == 1
    b.s.time = w.until_ms
    b.s.run()
    assert b.state.waits == [] and b.s.named("std.wait") == [] and len(b.s.sent(P.Woke)) == 1
    assert b.state.strays == 0 and len(SENT) == 1
    judged(b.s)


@pytest.mark.parametrize("max_waits", [2, 1])
def test_an_earlier_retry_gets_a_new_wait_within_max_waits(max_waits):
    """change 2 (timing.md rules B3, B5): a due earlier than the tracked Wait gets its own Wait once a slice has passed
    since the last spawn; at ``max_waits`` the tracked Wait with the latest time is given back first."""
    def make(own):
        return ModelState(target={"driver": "ref-fake", "service": "plain"}, model="m", manage=own.m, retry_s=600,
                          max_waits=max_waits, work=[Job(own.a, 1, infer("far"))],
                          trying=[Try(own.a, 1, attempts=3, since=0, next=100_000)])
    b = Bench(Model, make, callers="abm")
    NOW["s"] = b.s
    b.s.run()
    [w1] = b.state.waits
    assert (w1.id, w1.until_ms) == ("retry:1", 100_000)
    b.s.time = 70_000                                                     # a slice after that spawn
    PLAN["near"] = ["429"]
    b.send("b", (1, infer("near")))
    b.s.run()
    near = next(t for t in b.state.trying if t.next != 100_000)
    assert near.next == near.since + 1000 < 100_000 and len(SENT) == 1
    assert [w.id for w in b.state.waits] == (["retry:1", "retry:2"] if max_waits == 2 else ["retry:2"])
    assert b.state.waits[-1].until_ms == near.next and len(b.s.named("std.wait")) == len(b.state.waits)
    judged(b.s)


def test_ending_gives_back_every_live_wait_then_every_end():
    """change 3: ``ENDING`` answers the waiting call, gives back the live retry Wait (which ends with no ``woke``), then
    gives every end back; ``ENDED`` terminates."""
    b = bench(retry_s=600)
    PLAN["down"] = ["429"] * 100
    b.send("a", (1, infer("down")))
    b.s.run()
    [w] = b.state.waits
    b.send("m", P.Stop())
    b.s.run()
    assert [m.out for m in b.me.read(P.Reply)] == [P.refused("ending")] and len(SENT) == 1
    assert b.s.named("std.wait") == [] and b.s.sent(P.Woke) == [] and b.s.named("std.model") == []
    assert {b.own[n] for n in "abm"} <= b.me.endpoints
    given = {x.ep: i for i, (name, _, done) in enumerate(b.s.journal) if name == "it" for x in done if isinstance(x, Xfer)}
    assert given[w.ep] < given[b.own["a"]]                                # the Wait in one commit, then every end
    assert steps(b.s)[-2:] == ["ENDING", "ENDED"]
    judged(b.s)


def test_a_retried_inference_streams_each_attempt_apart(monkeypatch):
    """change 5: each attempt's stream events carry its mark (when it started); one that does not become the answer
    ends ``abandoned``, so a display drops its text."""
    events = []

    class Recorder:
        def __init__(self, attempt):
            self.attempt = attempt

        def delta(self, text):
            events.append((self.attempt, "delta", text))

        def end(self, abandoned=False):
            events.append((self.attempt, "end", abandoned))
    monkeypatch.setattr(entelia_model, "poster", lambda stream, attempt: Recorder(attempt))
    b = bench(driver="ref-stream", retry_s=600)
    PLAN["x"] = ["lost"]
    out = one(b, "a", 1, infer("x", stream={"ref": "r", "turn": 1}))
    assert out["ok"]["text"] == "m: x"
    first, second = events[0][0], events[2][0]
    assert events == [(first, "delta", "partial"), (first, "end", True), (second, "delta", "partial"), (second, "end", False)]
    assert second - first >= 1000

    from entelia_std import stream as S
    posted = []
    p = S.Poster.__new__(S.Poster)
    p.url, p.reference, p.turn, p.attempt, p.headers, p.n = "u", "r", 1, 7, {}, 0
    p.http = type("H", (), {"post": lambda self, url, headers, json: posted.append(json), "close": lambda self: None})()
    p.delta("t")
    p.end(abandoned=True)
    assert posted == [{"ref": "r", "turn": 1, "n": 0, "attempt": 7, "delta": "t"},
                      {"ref": "r", "turn": 1, "n": 1, "attempt": 7, "end": True, "abandoned": True}]


@pytest.mark.parametrize("service", ["plain", "idem"])
def test_a_read_call_lost_with_its_worker_is_attempted_at_most_max_attempts_times(service, fakes):
    """change 6: the Worker is lost during every backend call; each attempt was committed before it, so the next
    activation counts it (possibly landed for a non-read class) and the call ends at ``max_attempts``."""
    b = bench(service, retry_s=600, max_attempts=4)
    PLAN["x"] = ["die"] * 100
    out = one(b, "a", 1, infer("x"))
    assert len(SENT) == 4 and b.state.trying == []
    if service == "plain":
        assert out == P.refused("unavailable")
    else:
        assert P.uncertain_call(out) and b.kept() == [(1, "uncertain")]
        assert len({c for _, c in SENT}) == 1                             # the same call each time
    judged(b.s)


@pytest.mark.parametrize("service", ["plain", "idem"])
def test_each_attempt_is_counted_in_a_commit_before_the_backend_call(service):
    """change 6: at each backend call the committed state already counts that attempt."""
    b = bench(service, retry_s=600)
    PLAN["x"] = ["lost", "429", "notsent", "ok"]
    assert one(b, "a", 1, infer("x"))["ok"]["text"] == "m: x"
    assert COUNTED == [[1], [2], [3], [4]]
    judged(b.s)


def test_a_spent_budget_refuses_before_sending():
    """change 6: once ``spent`` reaches the ``budget``, ``infer`` is ``refused(budget_exhausted)`` with nothing sent, a
    new call and a call waiting between attempts alike."""
    b = bench(retry_s=600, budget={"tokens": 5})
    PLAN["wait"] = ["429"]
    b.send("a", (1, infer("wait")))
    b.s.activate("it")                                                    # 1 waits between attempts
    assert [t.key for t in b.state.trying] == [1]
    b.send("a", (2, infer("spend")))
    run(b.s)
    got = {m.key: m.out for m in b.me.read(P.Reply)}
    assert got == {1: P.refused("budget_exhausted"), 2: P.ok(result("m: spend", usage={"input_tokens": 3, "output_tokens": 2},
                                                                      model="m-served"))}
    assert one(b, "a", 3, infer("more")) == P.refused("budget_exhausted")
    assert [t for t, _ in SENT] == ["wait", "spend"]
    assert one(b, "a", 4, {"op": "describe"})["ok"]["spent"] == {"tokens": 5, "priced": "0"}
    judged(b.s)


def test_spent_grows_by_each_answers_usage():
    """change 6: each answer's commit grows ``spent`` by its ``usage``, the cost at the budget's prices; an answer that
    counted nothing adds nothing; ``max_attempts`` and ``budget`` are constant and ``spent`` never shrinks."""
    budget = {"priced": "1", "price": {"input": "1000", "output": "2000"}}
    b = bench(retry_s=600, budget=budget)
    PLAN["quiet"] = ["nousage"]
    for k, text in enumerate(["a", "quiet", "b"], 1):
        assert "ok" in one(b, "a", k, infer(text))
    assert (b.state.spent.tokens, b.state.spent.priced) == (10, "0.014")    # 2 × (3 × 1000 + 2 × 2000) / 10⁶
    out = one(b, "a", 9, {"op": "describe"})["ok"]
    assert out["budget"] == budget and out["max_attempts"] == 16 and out["spent"] == {"tokens": 10, "priced": "0.014"}
    m, now = Model(), b.state
    before = ModelState.from_value({**now.to_value(), "spent": {"tokens": 11, "priced": "0.014"}})
    assert m.check(now, now) and not m.check(before, now)
    assert not m.check(now, ModelState.from_value({**now.to_value(), "max_attempts": 3}))
    assert not m.check(None, ModelState(budget={"priced": "1"})) and not m.check(None, ModelState(max_attempts=65))
    judged(b.s)


# ---- each call's recorded class (§II.4, change 7) -----------------------------------------------------------------


def services(**plain) -> None:
    """The Worker's configuration changed: the ``plain`` service now says ``plain``."""
    runtime.configure({**runtime.config(), "model_services": {**runtime.config()["model_services"], "plain": plain}})


def test_a_retry_reads_the_class_its_call_recorded_at_its_first_attempt_never_the_executors_now(fakes):
    """change 7: a call first attempted under ``read``; the configuration then says ``idempotent`` and another call
    makes the executor's class stricter. The first call's retries stay ``read`` (no ledger, never ``landed``), and past
    the bound it is ``refused(unavailable)``, never ``uncertain``; the second call is served under its own class."""
    b = bench(retry_s=5)
    PLAN["x"] = ["lost"] * 100
    b.send("a", (1, infer("x")))
    b.s.activate("it")
    [t] = b.state.trying
    assert (t.effect, t.landed, b.state.effect) == ("read", False, "read")
    services(effect="idempotent")
    b.send("b", (2, infer("y")))
    b.s.run()                                                           # 2 is served; 1 waits for its next attempt
    assert b.state.effect == "idempotent" and [x.effect for x in b.state.trying] == ["read"]
    run(b.s)
    got = {m.key: m.out for m in b.me.read(P.Reply)}
    assert got[1] == P.refused("unavailable") and got[2]["ok"]["text"] == "m: y"
    assert {c for t_, c in SENT if t_ == "x"} == {None} and None not in {c for t_, c in SENT if t_ == "y"}
    assert [r["class"] for r in rows(fakes)] == ["idempotent"]          # the ledger knows only the second call
    judged(b.s)


def test_a_lost_workers_attempt_is_judged_by_the_class_recorded_before_it(fakes):
    """change 7: the Worker is lost during a ``read`` call's first attempt; before the call is looked at again the
    configuration says ``idempotent`` and the executor's class grows. The lost attempt is counted, not taken as
    landed: the call ends ``refused(unavailable)``."""
    b = bench(retry_s=5)
    PLAN["x"] = ["die"] + ["lost"] * 100
    b.send("a", (1, infer("x")))
    b.s.activate("it")                                                  # lost during the call: ``next`` is null
    [t] = b.state.trying
    assert (t.next, t.effect) == (None, "read")
    services(effect="idempotent")
    b.send("b", (2, infer("y")))
    run(b.s)
    got = {m.key: m.out for m in b.me.read(P.Reply)}
    assert b.state.effect == "idempotent" and got[1] == P.refused("unavailable") and "ok" in got[2]
    assert {c for t_, c in SENT if t_ == "x"} == {None}
    judged(b.s)


def test_a_nonrepeatable_call_lost_with_its_worker_stays_uncertain_whatever_the_driver_says_after(fakes):
    """change 7: a call recorded ``nonrepeatable`` (its intent first), its Worker lost during the backend call; the
    driver then says ``read``. It is answered ``uncertain`` and never sent again; the class never weakens."""
    b = bench(driver="ref-acting")
    PLAN["x"] = ["die"]
    b.send("a", (1, infer("x")))
    b.s.activate("it")
    assert b.kept() == [(1, "intent")]
    runtime.configure({**runtime.config(), "model_drivers": {**runtime.config()["model_drivers"], "ref-acting": f"{__name__}:Fake"}})
    run(b.s)
    [m] = b.me.read(P.Reply)
    assert P.uncertain_call(m.out) and [t for t, _ in SENT] == ["x"] and b.state.effect == "nonrepeatable"
    assert [r["class"] for r in rows(fakes)] == ["nonrepeatable"]
    judged(b.s)


def test_a_try_keeps_its_recorded_class_and_guarantee():
    """change 7: ``Model.check`` refuses a ``Try`` whose class, guarantee or start changed, and a ``nonrepeatable`` one."""
    m, a = Model(), Endpoint(Init(1), "+")
    t = Try(a, 1, attempts=1, since=5, effect="deduplicated", dedup_ttl_ms=30_000)
    s = ModelState(effect="deduplicated", dedup_ttl_ms=30_000, work=[Job(a, 1, infer())], trying=[t])
    assert m.check(s, s)
    for change in ({"effect": "read"}, {"dedup_ttl_ms": 1}, {"since": 6}):
        assert not m.check(s, ModelState.from_value({**s.to_value(), "trying": [{**t.to_value(), **change}]}))
    assert not m.check(None, ModelState.from_value({**s.to_value(), "trying": [{**t.to_value(), "effect": "nonrepeatable"}]}))
