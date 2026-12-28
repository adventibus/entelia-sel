"""Interaction (``std.ui``) against docs/spec/executors/interaction.md: implementation tests of Part II (every handler
row, the state functions with a Worker lost after every commit) and protocol tests of Part I (an asker and a presenter
written from Part I alone). The lifecycle with the session's User executor as presenter is in
``test_interaction_lifecycle.py``."""

from __future__ import annotations

import itertools

import pytest
from entelia.standard import RetryLater, StandardExecutor, State, handle, state
from entelia.testing.system import System, crash_everywhere
from entelia.wire import Dup, Endpoint, Init, Payload, View, Write
from entelia_interaction import InteractionState, UserInteraction, described
from entelia_std.protocol import Prompt, Show
from entelia_std import bounds, jcs
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from entelia_conformance import checks
from entelia_conformance.contracts import checked
from entelia_std import timing
from inprocess import Bench, Timed, judged, steps
from translated import translate, typed


def digest(v) -> str:
    return "sha256:" + jcs.sha256(v)


INPUT = {"app": "web", "env": "prod"}
APPROVAL = {"tool": "deploy", "binding": "deployer#1", "operation": "deploy", "revision": "7", "input": INPUT,
            "input_digest": digest(INPUT), "scope": None, "expires": {"uses": 1}}
STEP = {"tool": "write", "reason": "edit the sources", "binding": "workspace#1", "operation": "write", "revision": "2",
        "scope": {"prefix": "/src"}, "range": {"path": {"under": "/src"}, "text": {"any": "any text is written"}}}
ASK = {"op": "ask", "question": "ok?"}
APPROVE = {"op": "ask", "question": "Deploy web?", "kind": "approve", "about": APPROVAL}


BASE = 1_000_000            # the Workers' clock (``timing.clock``) at the system's time 0
CLOCK: dict = {}            # the system in use


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The Workers' clock: the system's time of the system in use, from ``BASE``."""
    CLOCK.clear()
    monkeypatch.setattr(timing, "clock", lambda: BASE + (CLOCK["s"].time if "s" in CLOCK else 0))


@pytest.fixture(autouse=True)
def no_hints(monkeypatch):
    """No activation ends with a retry hint (interaction.md §II.7: no state rests with one)."""
    real, hints = UserInteraction._run, []

    def run(self, act):
        try:
            return real(self, act)
        except RetryLater as r:
            hints.append(r.after_ms)
            raise
    monkeypatch.setattr(UserInteraction, "_run", run)
    yield
    assert hints == [], "Interaction rested with a hint"


def bench(**kw) -> Bench:
    """The service, its asker ends ``a`` and ``b``, and ``p``: the presenter's end of the parent channel. The test plays
    the asker and the presenter. ``kw``: the service's creation fields (``expiry_ms``)."""
    b = Bench(UserInteraction, lambda own: InteractionState(parent=own.p, **kw), "abp")
    CLOCK["s"] = b.s
    return b


def iota_of(b: Bench, key, via: str = "a"):
    """The service's end of the ι of the call ``key``; the presenter holds its dual."""
    [iota] = [e for e, q in b.state.questions.items() if q.key == key and q.via == b.own[via]]
    return iota


def respond(b: Bench, iota, request, answer, who: str = "alice") -> None:
    b.send(iota.dual, P.Respond(P.ref(iota)["chan"], request, answer, who))


def told(b: Bench, iota) -> list:
    """The notices on ι, in order: ``(request, answer or why)``."""
    out = []
    for m, n in b.s.incoming[iota.dual].items():
        for cls in (P.Resolved, P.NotAdmitted):
            if isinstance(x := cls.from_bytes(m), cls):
                out += [(x.request, x.answer if cls is P.Resolved else x.why)] * n
    b.s.incoming[iota.dual] = type(b.s.incoming[iota.dual])()
    return out


def replies(b: Bench, via: str = "a") -> list:
    return [(m.key, m.out) for m in b.me.read(P.Reply, b.out[via])]


def states(b: Bench) -> list[dict]:
    """The service's state after each commit."""
    out = []
    for snap in b.s.history:
        x = snap["executors"].get("it")
        if x is not None:
            out.append(P.state_of(x["data"])[1])
    return out


# ---- H1, H3, H4: asking, and asking again ---------------------------------------------------------------------


def test_h1_a_question_is_shown_once_on_its_own_iota_and_answered_freely():
    b = bench()
    assert b.ask("a", (1, ASK)) == {} and b.kept() == [(1, "intent")]
    [p] = b.me.read(Prompt)
    assert (p.question, p.kind, p.about, p.choices) == ("ok?", "question", None, None)
    assert isinstance(P.Prompt.from_value(p.to_value()), P.Prompt)  # no choices: the shared Prompt still reads it
    respond(b, iota_of(b, 1), 5, ["any", {"value": 1}])
    assert b.ask("a") == {1: P.ok({"answer": ["any", {"value": 1}], "by": "alice"})}
    judged(b.s)


def test_h4_a_repeat_of_a_pending_ask_gets_exactly_one_reply():
    b = bench()
    b.ask("a", (1, ASK))
    assert replies(b) == []
    b.ask("a", (1, ASK), (1, ASK))
    assert replies(b) == [] and len(b.state.questions) == 1 and b.state.work == []
    respond(b, iota_of(b, 1), 5, "yes")
    b.s.run()
    assert replies(b) == [(1, P.ok({"answer": "yes", "by": "alice"}))]
    assert len(b.s.sent(P.Prompt)) == 1


def test_h4_a_repeat_while_pending_then_withdrawn_gets_the_one_uncertain():
    b = bench()
    b.ask("a", (1, ASK))
    b.ask("a", (1, ASK))
    b.send("a", P.Withdraw(key=1))
    b.s.run()
    assert replies(b) == [(1, P.UNCERTAIN)]


def test_h3_a_repeat_after_the_resolution_and_another_request_under_the_key():
    b = bench()
    b.ask("a", (1, ASK))
    assert b.ask("a", (1, {**ASK, "question": "other?"})) == {1: P.refused("conflict")}  # pending: conflict, no second prompt
    respond(b, iota_of(b, 1), 5, "yes")
    one = P.ok({"answer": "yes", "by": "alice"})
    assert b.ask("a") == {1: one}
    assert b.ask("a", (1, ASK)) == {1: one}
    assert b.ask("a", (1, {**ASK, "question": "other?"})) == {1: P.refused("conflict")}
    assert len(b.s.sent(P.Prompt)) == 1


def test_one_asker_cannot_withdraw_or_repeat_anothers_call():
    b = bench()
    b.ask("a", (1, ASK))
    assert b.ask("b", (1, ASK)) == {}  # b's own call under its own key 1: a second question
    b.send("b", P.Withdraw(key=1))
    b.s.run()
    assert replies(b, "b") == [(1, P.UNCERTAIN)] and replies(b, "a") == []
    assert [k.st.value for k in b.state.record] == ["intent", "uncertain"]


# ---- typed choices, bad_answer, too_long ----------------------------------------------------------------------


def test_an_approval_takes_only_one_of_its_choices():
    b = bench()
    b.ask("a", (1, APPROVE))
    [p] = b.me.read(Prompt)
    assert (p.kind, p.about, p.choices) == ("approve", APPROVAL, None)  # the kind's default choices
    iota = iota_of(b, 1)
    respond(b, iota, 1, "yes")
    b.s.run()
    respond(b, iota, 2, {"choice": "maybe"})
    b.s.run()
    respond(b, iota, 3, {"choice": "approve", "why": "x"})
    b.s.run()
    assert told(b, iota) == [(1, "bad_answer"), (2, "bad_answer"), (3, "bad_answer")] and replies(b) == []
    respond(b, iota, 4, {"choice": "approve", "note": "go"})
    b.s.run()
    assert told(b, iota) == [(4, {"choice": "approve", "note": "go"})]
    assert replies(b) == [(1, P.ok({"answer": {"choice": "approve", "note": "go"}, "by": "alice"}))]
    judged(b.s)


def test_a_question_with_its_own_choices_shows_them_and_takes_only_them():
    b = bench()
    b.ask("a", (1, {**ASK, "choices": ["red", "green"]}))
    [p] = b.me.read(Prompt)
    assert p.choices == ["red", "green"]
    iota = iota_of(b, 1)
    respond(b, iota, 1, "red")
    respond(b, iota, 2, {"choice": "green", "note": "n" * 1025})
    b.s.run()
    respond(b, iota, 3, {"choice": "green", "note": "é" * 512})
    b.s.run()
    assert told(b, iota) == [(1, "bad_answer"), (2, "bad_answer"), (3, {"choice": "green", "note": "é" * 512})]


def test_authorize_answers_done_or_deny():
    b = bench()
    b.ask("a", (1, {"op": "ask", "question": "Open it", "kind": "authorize",
                    "about": {"service": "mcp", "url": "https://idp.example/c"}}))
    iota = iota_of(b, 1)
    respond(b, iota, 1, {"choice": "approve"})
    b.s.run()
    respond(b, iota, 2, {"choice": "done"})
    b.s.run()
    assert told(b, iota) == [(1, "bad_answer"), (2, {"choice": "done"})]


def test_an_answer_larger_than_a_question_is_too_long_and_the_question_stays_pending():
    b = bench()
    b.ask("a", (1, ASK))
    iota = iota_of(b, 1)
    respond(b, iota, 1, "x" * (bounds.prompt() + 1))
    b.s.run()
    assert told(b, iota) == [(1, "too_long")] and b.kept() == [(1, "intent")]
    respond(b, iota, 2, "short")
    b.s.run()
    assert told(b, iota) == [(2, "short")]


@pytest.mark.parametrize("choices", [[], ["a"] * 2, [str(n) for n in range(9)], ["x" * 65], [""], [1], "approve"])
def test_bad_choices_are_refused(choices):
    b = bench()
    assert b.ask("a", (1, {**ASK, "choices": choices})) == {1: P.refused("bad_request")} and b.state.record == []


# ---- approvals and plans (§4.5) -------------------------------------------------------------------------------


BAD_APPROVALS = {
    "wrong digest": {**APPROVAL, "input_digest": digest({"app": "web", "env": "dev"})},
    "digest not sha256": {**APPROVAL, "input_digest": "md5:" + "0" * 64},
    "cut": {**APPROVAL, "cut": True},
    "no binding": {k: v for k, v in APPROVAL.items() if k != "binding"},
    "no revision": {k: v for k, v in APPROVAL.items() if k != "revision"},
    "no scope": {k: v for k, v in APPROVAL.items() if k != "scope"},
    "scope a number": {**APPROVAL, "scope": 3},
    "no uses": {**APPROVAL, "expires": {"uses": 0}},
    "a time expiry": {**APPROVAL, "expires": {"uses": 1, "seconds": 60}},
    "until not text": {**APPROVAL, "expires": {"until": 4}},
    "the old shape": {"tool": "deploy", "input": INPUT},
}


@pytest.mark.parametrize("about", BAD_APPROVALS.values(), ids=BAD_APPROVALS.keys())
def test_an_approval_not_bound_to_its_whole_call_is_refused(about):
    b = bench()
    assert b.ask("a", (1, {**APPROVE, "about": about})) == {1: P.refused("bad_request")}
    assert b.state.record == [] and b.s.sent(Prompt) == []


def test_an_approval_with_no_expires_is_one_use():
    b = bench()
    about = {k: v for k, v in APPROVAL.items() if k != "expires"}
    b.ask("a", (1, {**APPROVE, "about": about}))
    assert [p.about for p in b.me.read(Prompt)] == [about]


def test_an_approval_of_a_carried_number_is_digested_as_the_json_number_it_is():
    """README §6: the JCS form of the request as JSON; a number the codec carries (``{"$number": "0.5"}``) is the
    number 0.5 there, as the asker computes it (the Agent's ``harness.input_digest``), never the object that carries it."""
    from entelia_std import decimals
    inp = decimals.loads('{"factor": 0.5, "unit": 1.0}')
    b = bench()
    about = {**APPROVAL, "input": inp, "input_digest": "sha256:" + jcs.sha256({"factor": 0.5, "unit": 1.0})}
    b.ask("a", (1, {**APPROVE, "about": about}))
    assert [p.about for p in b.me.read(Prompt)] == [about]
    carrier = {**APPROVAL, "input": inp, "input_digest": "sha256:" + jcs.sha256(inp)}   # the carrier object's JCS
    assert bench().ask("a", (1, {**APPROVE, "about": carrier})) == {1: P.refused("bad_request")}


def test_a_plan_shows_every_step_with_its_range():
    b = bench()
    about = {"plan": [STEP, {**STEP, "range": {"path": {"one_of": ["/src/a", "/src/b"]}, "text": {"is": "x"}}}],
             "expires": {"uses": 5, "until": "turn:3"}}
    b.ask("a", (1, {"op": "ask", "question": "Plan", "kind": "plan", "about": about}))
    [p] = b.me.read(Prompt)
    assert p.about == about and p.kind == "plan"


BAD_RANGES = {"a bare any": {"text": "any"}, "any with no reason": {"text": {"any": ""}}, "any as true": {"text": {"any": True}},
              "two bounds": {"text": {"is": 1, "under": "/"}}, "an unknown bound": {"text": {"all": 1}},
              "one_of too long": {"text": {"one_of": list(range(17))}}, "one_of empty": {"text": {"one_of": []}},
              "under not a path": {"path": {"under": 3}}}


@pytest.mark.parametrize("range_", BAD_RANGES.values(), ids=BAD_RANGES.keys())
def test_a_plan_range_with_an_open_field_and_no_reason_is_refused(range_):
    b = bench()
    about = {"plan": [{**STEP, "range": range_}]}
    assert b.ask("a", (1, {"op": "ask", "question": "Plan", "kind": "plan", "about": about})) == {1: P.refused("bad_request")}


@pytest.mark.parametrize("about", [{"plan": [{k: v for k, v in STEP.items() if k != "range"}]},
                                   {"plan": [{"tool": "t", "reason": "r"}]}, {"plan": [STEP] * 21},
                                   {"plan": [{**STEP, "input_digest": "x"}]}, {"plan": [STEP], "expires": {"uses": 0}}],
                         ids=["no range", "the old shape", "21 steps", "an unknown field", "no uses"])
def test_a_plan_step_missing_what_it_binds_is_refused(about):
    b = bench()
    assert b.ask("a", (1, {"op": "ask", "question": "Plan", "kind": "plan", "about": about})) == {1: P.refused("bad_request")}


# ---- refusals at the ask ------------------------------------------------------------------------------------------


def test_refusals_at_the_ask_show_nothing():
    b = bench()
    out = b.ask("a", (1, {**ASK, "extra": 1}), (2, {"op": "ask"}), (3, {**ASK, "responders": "bob"}),
                (4, {**ASK, "question": "q" * (bounds.prompt() + 1)}), (5, {"op": "nope"}))
    assert out == {1: P.refused("bad_request"), 2: P.refused("bad_request"), 3: P.refused("bad_request"),
                   4: P.refused("too_long"), 5: P.refused("unknown_op")}
    assert b.state.record == [] and b.s.sent(Prompt) == []


def test_with_no_presenter_ask_and_notify_are_bad_requests():
    b = Bench(UserInteraction, lambda own: InteractionState())
    assert b.ask("a", (1, ASK), (2, {"op": "notify", "text": "hi"})) == {1: P.refused("bad_request"), 2: P.refused("bad_request")}


# ---- notify and describe --------------------------------------------------------------------------------------------


def test_notify_is_shown_once_on_the_parent_end_and_a_repeat_gets_the_recorded_ok():
    b = bench()
    note = {"op": "notify", "text": "deployed", "observers": ["alice"], "conversation": "alloc.1.2.3"}
    assert b.ask("a", (1, note)) == {1: P.ok()}
    assert [(m.text, m.observers, m.conversation) for m in b.me.read(Show, b.out["p"])] == [("deployed", ["alice"], "alloc.1.2.3")]
    assert b.ask("a", (1, note)) == {1: P.ok()} and b.me.read(Show) == []
    assert b.state.questions == {} and b.kept() == [(1, "done")]
    assert b.ask("a", (2, {"op": "notify", "text": 3}), (3, {"op": "notify", "text": "x", "to": "y"})) == \
        {2: P.refused("bad_request"), 3: P.refused("bad_request")}
    b.send("a", P.Release(4))
    b.s.run()
    assert b.state.record == []
    judged(b.s)


def test_describe_says_the_services_constants():
    b = bench()
    assert b.ask("a", (1, {"op": "describe"})) == {1: P.ok(described())}
    d = described()
    assert d["kinds"] == ["question", "approve", "plan", "authorize"] and d["max_question_bytes"] == bounds.prompt()
    assert d["choices"] is d["notify"] is True and set(d["ops"]) == {"ask", "notify", "describe"}
    # change 7: v0.1 changed what ask takes and does and what describe says, so their revisions are new; notify's is not
    assert {op: x["revision"] for op, x in d["ops"].items()} == {"ask": "2", "notify": "1", "describe": "2"}


# ---- withdraw (H6–H9) -----------------------------------------------------------------------------------------------


def test_h6_a_shown_question_withdrawn_is_uncertain_and_iota_goes_back():
    b = bench()
    b.ask("a", (1, ASK))
    iota = iota_of(b, 1)
    b.send("a", P.Withdraw(key=1))
    b.s.run()
    assert replies(b) == [(1, P.UNCERTAIN)] and b.kept() == [(1, "uncertain")]
    assert {iota, iota.dual} <= b.me.endpoints  # the presenter holds both ends with nothing unread: withdrawn


def test_h7_a_question_withdrawn_before_it_was_shown_never_is():
    b = bench()
    b.send("a", (1, ASK), P.Withdraw(key=1))
    b.s.run()
    got = replies(b)
    assert got in ([(1, P.refused("withdrawn"))], [(1, P.UNCERTAIN)])  # read before or after it was shown
    if got == [(1, P.refused("withdrawn"))]:
        assert b.s.sent(Prompt) == [] and b.state.record == []


def test_h9_a_withdraw_of_an_unknown_key_changes_nothing():
    b = bench()
    b.send("a", P.Withdraw(key=77))
    b.s.run()
    assert b.state.strays == 0 and b.state.record == [] and replies(b) == []


def test_h6_a_withdraw_after_the_answer_leaves_the_answer():
    b = bench()
    b.ask("a", (1, ASK))
    iota = iota_of(b, 1)
    respond(b, iota, 1, "yes")
    b.send("a", P.Withdraw(key=1))
    b.s.run()
    assert replies(b) == [(1, P.ok({"answer": "yes", "by": "alice"}))] and told(b, iota) == [(1, "yes")]


# ---- respond (H11–H13) ----------------------------------------------------------------------------------------------


def test_h12_a_responder_outside_the_question_is_not_admitted_and_another_may_answer():
    b = bench()
    b.ask("a", (1, {**ASK, "responders": ["alice"]}))
    iota = iota_of(b, 1)
    respond(b, iota, 1, "no", who="bob")
    b.s.run()
    respond(b, iota, 2, "yes")
    b.s.run()
    assert told(b, iota) == [(1, "not_responder"), (2, "yes")]


def test_h12a_many_responses_at_once_get_one_notice_at_a_time():
    """A presenter that does not wait: each response on ι is taken only once the notice for the one before is written,
    so at most one notice is ever owed per ι."""
    b = bench()
    b.ask("a", (1, {**ASK, "choices": ["yes", "no"]}))
    iota = iota_of(b, 1)
    for n, a in enumerate(["maybe", 7, {"choice": "yes"}, {"choice": "no"}]):
        respond(b, iota, n, a)
    b.s.run()
    [(_, out)] = replies(b)  # messages on one channel are read in any order: one of the two good answers resolves it
    resolution = out["ok"]["answer"]
    notices = dict(told(b, iota))
    assert sorted(notices) == [0, 1, 2, 3] and resolution in ({"choice": "yes"}, {"choice": "no"})
    assert all(notices[n] in ("bad_answer", resolution) for n in (0, 1)) and notices[2] == notices[3] == resolution
    assert all(len([n for n in x.get("notices", []) if n["iota"] == P.ref(iota)]) <= 1 for x in states(b))


def test_h13_a_response_naming_another_channel_or_with_no_key_is_a_stray():
    b = bench()
    b.ask("a", (1, ASK))
    iota = iota_of(b, 1)
    b.send(iota.dual, P.Respond({"init": 99}, 1, "yes", "alice"))
    b.send(iota.dual, P.Respond(P.ref(iota)["chan"], None, "yes", "alice"))
    b.send("a", P.Respond(P.ref(iota)["chan"], 1, "yes", "alice"))
    b.s.run()
    assert b.state.strays == 3 and b.kept() == [(1, "intent")] and told(b, iota) == []


def test_h12_a_response_naming_iota_by_an_endpoint_reference_is_refused_bad_request():
    """interaction.md §4.4: ι is named by its channel name; an endpoint reference of ι is told ``bad_request``, not
    counted as a stray, and the question stays pending."""
    b = bench()
    b.ask("a", (1, ASK))
    iota = iota_of(b, 1)
    for n, sign in enumerate("+-", 1):
        b.send(iota.dual, P.Respond({**P.ref(iota), "sign": sign}, n, "yes", "alice"))
        b.s.run()
    assert b.state.strays == 0 and b.kept() == [(1, "intent")]
    assert told(b, iota) == [(1, "bad_request"), (2, "bad_request")]
    judged(b.s)


def test_a_response_after_its_call_was_released_is_told_unknown_prompt():
    b = bench()
    b.ask("a", (1, ASK))
    iota = iota_of(b, 1)
    respond(b, iota, 1, "yes")
    b.s.run()
    told(b, iota)
    b.send("a", P.Release(2))
    b.s.run()
    respond(b, iota, 2, "again")
    b.s.run()
    assert told(b, iota) == [(2, "unknown_prompt")]


# ---- strays (H16–H19) ------------------------------------------------------------------------------------------------


def test_h16_a_stop_from_another_end_is_counted_and_the_end_can_be_closed():
    b = bench()
    b.send("b", P.Stop())
    b.s.run()
    assert b.state.strays == 1 and not b.state.stopping
    b.give_back("b")
    assert b.own["b"] not in b.s.executors["it"].endpoints and b.out["b"] not in b.s.executors["it"].endpoints


def test_h17_h18_h19_replies_other_messages_and_bytes_are_counted_and_never_block_closing():
    b = bench()
    b.send("b", P.Reply(3, {"op": "x"}, P.ok()), P.Prompt("stray?"), Show("stray"), P.Env(), P.Resolved(), b"\xff\x00")
    b.s.run()
    assert b.state.strays == 6 and replies(b, "b") == []
    b.give_back("b")
    assert b.out["b"] not in b.s.executors["it"].endpoints


def test_a_call_written_on_iota_is_no_question():
    b = bench()
    b.ask("a", (1, ASK))
    iota = iota_of(b, 1)
    b.send(iota.dual, P.Call(9, ASK))
    b.s.run()
    assert b.state.strays == 1 and len(b.state.questions) == 1


# ---- stop (H14, H15, H1a) and the end ---------------------------------------------------------------------------------


def one_commit(s: InteractionState, unread: dict):
    """The first commit of the service on a view of ``s`` with ``unread`` messages by end: its steps and state."""
    p = UserInteraction()
    view = View(typed(p, s), {e: sum((m.payload() for m in ms), Payload()) for e, ms in unread.items()})
    c = translate(p, view, x=1, n=0)
    return c.steps, c.states[-1]


def writes(steps, cls) -> list:
    return [x for st in steps if isinstance(st, Write) for m, n in st.value.items() if isinstance(x := cls.from_bytes(m), cls)]


PARENT, ASKER = Endpoint(Init(1), "+"), Endpoint(Init(2), "+")


def test_h14_an_ask_read_and_not_shown_when_stop_is_read_is_refused_ending():
    s = InteractionState(parent=PARENT, work=[Job(ASKER, 8, ASK)])
    steps, after = one_commit(s, {PARENT: [P.Stop()], ASKER: []})
    assert after.stopping and after.work == [] and after.answers == []          # SERVE's K sends it in the same commit
    assert [(m.key, m.out) for m in writes(steps, P.Reply)] == [(8, P.refused("ending"))]
    assert not [st for st in steps if isinstance(st, Dup)] and writes(steps, Prompt) == []


def test_h1a_calls_read_while_stopping_are_refused_ending_and_a_resolved_key_keeps_its_answer():
    one = P.ok({"answer": "yes", "by": "alice"})
    s = InteractionState(parent=PARENT, stopping=True, record=[Kept(Job(ASKER, 1, ASK), St.DONE, one)])
    steps, _ = one_commit(s, {ASKER: [P.Call(1, ASK), P.Call(3, ASK), P.Call(4, {"op": "notify", "text": "n"}),
                                          P.Call(5, {"op": "describe"})]})
    assert {m.key: m.out for m in writes(steps, P.Reply)} == {1: one, 3: P.refused("ending"), 4: P.refused("ending"),
                                                              5: P.refused("ending")}
    assert not [st for st in steps if isinstance(st, Dup)] and writes(steps, Prompt) == [] and writes(steps, Show) == []


def test_after_stop_a_resolved_key_keeps_its_answer_and_a_pending_question_is_uncertain():
    b = bench()
    b.ask("a", (1, ASK))
    respond(b, iota_of(b, 1), 1, "yes")
    one = P.ok({"answer": "yes", "by": "alice"})
    assert b.ask("a") == {1: one}
    b.ask("a", (2, ASK))
    b.send("p", P.Stop(), P.Stop())  # the second: H15
    b.send("a", (1, ASK))
    b.s.run()
    assert sorted(replies(b), key=lambda kv: kv[0]) == [(1, one), (2, P.UNCERTAIN)]
    assert len(b.s.sent(Prompt)) == 2 and "it" not in b.s.executors


def test_a_stopped_service_withdraws_its_pending_question_and_ends():
    b = bench()
    b.ask("a", (1, ASK))
    iota = iota_of(b, 1)
    b.send("p", P.Stop())
    b.s.run()
    assert replies(b) == [(1, P.UNCERTAIN)] and "it" not in b.s.executors
    assert {iota, iota.dual, b.own["p"], b.own["a"]} <= b.me.endpoints


def test_a_response_read_before_the_stop_withdraws_it_resolves_it():
    b = bench()
    b.ask("a", (1, ASK))
    respond(b, iota_of(b, 1), 1, "yes")
    b.send("p", P.Stop())
    b.s.run()
    assert replies(b) == [(1, P.ok({"answer": "yes", "by": "alice"}))] and "it" not in b.s.executors


# ---- the Worker lost after every commit (§5.1 item 10, C0–C4) ----------------------------------------------------------


def test_every_commit_is_recoverable():
    def build():
        b = bench()
        b.s.bench, b.s.stage, b.s.sent_at, b.s.got, b.s.notes = b, 0, -1, [], []
        return b.s

    def stage(b: Bench, n: int) -> None:
        if n == 0:
            b.send("a", (1, APPROVE), (2, ASK))
        elif n == 1:                        # one response at a time per prompt (§4.6): the next after its notice
            respond(b, iota_of(b, 1), 1, "yes")
            b.send("a", P.Withdraw(key=2))
        elif n == 2:
            respond(b, iota_of(b, 1), 2, {"choice": "approve"})
        elif n == 3:
            b.send("a", (3, {"op": "notify", "text": "done"}), (4, {"op": "describe"}), (1, APPROVE))
        elif n == 4:
            b.send("p", P.Stop())

    def drive(s):
        b = s.bench
        while s.stage < 5:
            if s.sent_at < s.stage:
                stage(b, s.stage)
                s.sent_at = s.stage
            s.run()
            s.got += replies(b)
            s.stage += 1

    def holds(s):
        b = s.bench
        approved = P.ok({"answer": {"choice": "approve"}, "by": "alice"})
        assert sorted(s.got, key=lambda kv: (kv[0], str(kv[1]))) == [(1, approved), (1, approved), (2, P.UNCERTAIN),
                                                                     (3, P.ok()), (4, P.ok(described()))]
        assert len(s.sent(Prompt)) == 2 and len(s.sent(Show)) == 1
        assert sorted((m.request, m.why) for m in s.sent(P.NotAdmitted)) == [(1, "bad_answer")]
        assert [(m.request, m.answer) for m in s.sent(P.Resolved)] == [(2, {"choice": "approve"})]
        assert "it" not in s.executors
        judged(s)

    assert crash_everywhere(build, drive, holds) > 8


# ---- Part I alone: a presenter written from §4.6, an asker that checks §4.5 -----------------------------------------


class PresenterState(State):
    parent: Endpoint | None = None
    fold_above: int = 1 << 20   # the display shows an input whole only up to this size; above it, folded
    prompts: dict[Endpoint, dict] = {}  # ι → what it was shown, and whether its response was written
    shows: list[str] = []
    outcomes: list[list] = []   # [question, answer | why | "withdrawn"]


class Presenter(StandardExecutor[PresenterState]):
    """§4.6 and nothing else: keeps ι while its prompt is pending; one ``respond`` at a time; ``approve`` only for an
    input shown whole, else ``deny``; ``resolved`` is the only resolution; ι back with nothing unread is a withdrawal."""

    type = "test.presenter"

    @handle(Prompt)
    def prompt(self, ctx, m: Prompt) -> None:
        whole = m.kind != "approve" or bounds.size(m.about["input"]) <= ctx.state.fold_above
        ctx.state.prompts[ctx.via] = {"question": m.question, "kind": m.kind, "whole": whole, "sent": False}

    @handle(Show)
    def show(self, ctx, m: Show) -> None:
        ctx.state.shows.append(m.text)

    @handle(P.Resolved)
    def resolved(self, ctx, m: P.Resolved) -> None:
        p = ctx.state.prompts.pop(ctx.via)
        ctx.state.outcomes.append([p["question"], m.answer])

    @handle(P.NotAdmitted)
    def not_admitted(self, ctx, m: P.NotAdmitted) -> None:
        ctx.state.prompts[ctx.via]["sent"] = False  # the next response may be written
        ctx.state.outcomes.append([ctx.state.prompts[ctx.via]["question"], m.why])

    @handle(P.Respond)
    def own(self, ctx, m: P.Respond) -> None:  # its own response, read back on ι given back: withdrawn
        pass

    @state
    def present(self, ctx) -> None:
        s = ctx.state
        for iota, p in list(s.prompts.items()):
            if ctx.owns(iota.dual) and not ctx.view.unread(iota) and not ctx.view.unread(iota.dual):
                del s.prompts[iota]
                s.outcomes.append([p["question"], "withdrawn"])
                ctx.close(iota)
            elif not p["sent"]:
                answer = "yes" if p["kind"] == "question" else {"choice": "approve" if p["whole"] else "deny"}
                ctx.send(iota, P.Respond(P.ref(iota)["chan"], len(s.outcomes), answer, "alice"))
                p["sent"] = True
        for e in ctx.view.endpoints:  # a settled prompt: dropped by giving ι back
            if e != s.parent and e not in s.prompts and not ctx.owns(e.dual) and not ctx.view.unread(e):
                ctx.transfer(e, via=e)


def covers(out: dict, about: dict, call: dict, used: int = 0, turn: str = "turn:1") -> bool:
    """§4.5, steps 0–4, as an asker checks them before it sends ``call`` under the approval ``about``."""
    expires = about.get("expires", {})
    return "ok" in out and isinstance(out["ok"]["answer"], dict) and out["ok"]["answer"].get("choice") == "approve" \
        and (call["binding"], call["operation"], call["revision"]) == (about["binding"], about["operation"], about["revision"]) \
        and digest(call["request"]) == about["input_digest"] and call["scope"] == about["scope"] \
        and used < expires.get("uses", 1) and expires.get("until", turn) == turn


def in_range(request: dict, range_: dict) -> bool:
    """§4.5, a plan step: every field of the request named by the range, and within it; no other field."""
    def within(v, b):
        (how, x), = b.items()
        return how == "any" or how == "is" and v == x or how == "one_of" and v in x \
            or how == "under" and isinstance(v, str) and (v == x or v.startswith(x.rstrip("/") + "/"))
    fields = {f: v for f, v in request.items() if f != "op"}
    return set(fields) == set(range_) and all(within(v, range_[f]) for f, v in fields.items())


def presented(fold_above: int = 1 << 20, presenter=Presenter):
    """The service, the presenter above as its parent, and an asker the test plays."""
    s = Timed([UserInteraction, presenter])
    s.keep = True
    CLOCK["s"] = s
    parent, p_end = s.channel()
    ask, ui_end = s.channel()
    s.add("ui", UserInteraction, InteractionState(parent=parent), [parent, ui_end])
    s.add("presenter", presenter, PresenterState(parent=p_end, fold_above=fold_above), [p_end])
    return s, s.outside("asker", [ask]), ask


def test_part1_a_presenter_from_4_6_replaces_the_user_executor_and_an_asker_checks_4_5():
    s, asker, ask = presented()
    call = {"binding": "deployer#1", "operation": "deploy", "revision": "7", "request": INPUT, "scope": None}
    asker.send(ask, P.Call(1, APPROVE))
    asker.send(ask, P.Call(2, ASK))
    asker.send(ask, P.Call(3, {"op": "notify", "text": "starting"}))
    s.run()
    got = {m.key: m.out for m in asker.read(P.Reply)}
    assert got[2] == P.ok({"answer": "yes", "by": "alice"}) and got[3] == P.ok()
    assert covers(got[1], APPROVAL, call)
    for changed in ({"binding": "deployer#2"}, {"revision": "8"}, {"request": {**INPUT, "env": "dev"}}, {"scope": {"p": 1}}):
        assert not covers(got[1], APPROVAL, {**call, **changed})  # asked again, never sent under this approval
    assert not covers(got[1], APPROVAL, call, used=1) and not covers(got[1], {**APPROVAL, "expires": {"until": "turn:1"}}, call, turn="turn:2")
    assert s.state("presenter").shows == ["starting"]
    h = [checks.Snapshot(x) for x in s.history]  # judged() without its rule for services: the presenter owes no answers
    assert [b for b in checked(h, s.records, lambda principal, action: False)[0] if "asker" not in b] == []


def test_part1_an_input_not_shown_whole_is_only_ever_denied():
    s, asker, ask = presented(fold_above=8)
    asker.send(ask, P.Call(1, APPROVE))
    s.run()
    [out] = [m.out for m in asker.read(P.Reply)]
    assert out == P.ok({"answer": {"choice": "deny"}, "by": "alice"}) and not covers(out, APPROVAL, {
        "binding": "deployer#1", "operation": "deploy", "revision": "7", "request": INPUT, "scope": None})


class Waiting(Presenter):
    """A person who does not answer: the presenter only takes ι back as withdrawn."""

    @state
    def present(self, ctx) -> None:
        s = ctx.state
        for iota, p in list(s.prompts.items()):
            if ctx.owns(iota.dual) and not ctx.view.unread(iota) and not ctx.view.unread(iota.dual):
                del s.prompts[iota]
                s.outcomes.append([p["question"], "withdrawn"])
                ctx.close(iota)


def test_part1_a_withdrawn_question_reaches_the_presenter_and_the_asker_gets_uncertain():
    s, asker, ask = presented(presenter=Waiting)
    asker.send(ask, P.Call(1, ASK))
    s.run()
    assert len(s.state("presenter").prompts) == 1
    asker.send(ask, P.Withdraw(key=1))
    s.run()
    assert [m.out for m in asker.read(P.Reply)] == [P.UNCERTAIN]
    assert s.state("presenter").outcomes == [["ok?", "withdrawn"]] and s.state("presenter").prompts == {}


def test_part1_a_plan_steps_range_decides_which_calls_it_covers():
    rng = STEP["range"]
    assert in_range({"op": "write", "path": "/src/a.py", "text": "x"}, rng)
    assert not in_range({"op": "write", "path": "/etc/passwd", "text": "x"}, rng)
    assert not in_range({"op": "write", "path": "/src/a.py", "text": "x", "mode": "append"}, rng)  # a field not named
    assert not in_range({"op": "write", "path": "/srcx/a.py", "text": "x"}, rng)


# ---- the control states (interaction.md Part II): SERVE, NOTIFY, WITHDRAW -------------------------------------------


def test_a_response_is_answered_in_serve_and_its_notice_written_on_iota_by_resolve():
    """change 4: the state that writes resolutions is ``RESOLVE`` (``NOTIFY`` was named like the ``notify`` operation)."""
    b = bench(expiry_ms=None)
    b.ask("a", (1, ASK))
    iota = iota_of(b, 1)
    respond(b, iota, 5, "yes")
    assert b.ask("a") == {1: P.ok({"answer": "yes", "by": "alice"})}
    assert steps(b.s) == ["SERVE", "RESOLVE", "SERVE"] and told(b, iota) == [(5, "yes")]
    judged(b.s)


def test_a_withdraw_is_settled_in_withdraw_and_the_question_given_back_there():
    b = bench()
    b.ask("a", (1, ASK))
    assert steps(b.s) == ["SERVE", "WAKE", "SERVE"]          # a question is shown by SERVE itself; WAKE keeps its Wait
    b.send("a", P.Withdraw(key=1))
    b.s.run()
    assert replies(b) == [(1, P.UNCERTAIN)] and steps(b.s) == ["SERVE", "WAKE", "SERVE", "WITHDRAW", "SERVE"]
    judged(b.s)


# ---- v0.1 (interaction.md Part II §9) ---------------------------------------------------------------------------------


ORDER: list[str] = []       # the handlers offered, in order, in the first activation of a ``Permuted`` service
OFFER: list[str] = []       # the order a ``Permuted`` service is offered its messages in: by tag


def tag(m: bytes) -> str:
    return next((name for name, cls in (("call", P.Call), ("withdraw", P.Withdraw), ("stop", P.Stop))
                 if isinstance(cls.from_bytes(m), cls)), "other")


class Permuted(UserInteraction):
    """The service as a Worker that offers the messages of an activation in the order ``OFFER`` names (the SDK rotates
    them by the right's id, so it reaches only some orders: the contract holds for every one)."""

    def handle_messages(self, run) -> bool:
        waiting = [(p, m) for p, h in run.activation.view.endpoints.items() for m, count in h.items() for _ in range(count)]
        waiting.sort(key=lambda pm: OFFER.index(tag(pm[1])) if tag(pm[1]) in OFFER else len(OFFER))
        for via, m in waiting:
            ORDER.append(tag(m))
            did = self._offer(run, via, m)
            if did == "entered":
                return True
            if did == "full":
                return False
        return False


def offered(order: tuple, *sends: tuple) -> Bench:
    """A service to which ``sends`` (``(who, message)``) are written before it runs, offered in ``order``."""
    OFFER[:], ORDER[:] = list(order), []
    b = Bench(Permuted, lambda own: InteractionState(parent=own.p), "abp")
    CLOCK["s"] = b.s
    for who, m in sends:
        b.send(who, m)
    b.s.run()
    assert tuple(ORDER[:len(order)]) == order       # the first activation offered them so
    return b


@pytest.mark.parametrize("order", [("call", "withdraw"), ("withdraw", "call")])
def test_an_ask_and_its_withdraw_in_one_activation_show_nothing_in_either_order(order):
    """change 1 (H1w): read in one activation, an ``ask`` and its ``withdraw`` are ``refused(withdrawn)`` whatever the
    order they are offered in: no ι, no prompt; the ``withdraw`` is consumed."""
    b = offered(order, ("a", P.Call(9, ASK)), ("a", P.Withdraw(key=9)))
    assert replies(b) == [(9, P.refused("withdrawn"))]
    assert b.state.questions == {} and b.state.record == [] and b.s.sent(Prompt) == []
    assert not [st for _, _, sts in b.s.journal for st in sts if isinstance(st, Dup)]
    assert not b.s.incoming[b.own["a"]]                     # nothing left unread: the withdraw was consumed
    judged(b.s)


@pytest.mark.parametrize("order", list(itertools.permutations(("call", "withdraw", "stop"))))
def test_withdrawn_beats_ending_before_a_question_is_shown(order):
    """change 1 (H14): an ``ask``, its ``withdraw`` and ``Stop`` read in one activation, in every order: the ``ask`` is
    ``refused(withdrawn)``, nothing is shown, and the service ends."""
    b = offered(order, ("a", P.Call(9, ASK)), ("a", P.Withdraw(key=9)), ("p", P.Stop()))
    assert replies(b) == [(9, P.refused("withdrawn"))] and b.s.sent(Prompt) == []
    assert "it" not in b.s.executors


def test_the_sdk_offers_an_ask_and_its_withdraw_in_both_orders():
    """The scenario above as the SDK offers it (rotated by the right's id): either rotation, one outcome."""
    for rotation in (0, 1):
        b = Bench(UserInteraction, lambda own: InteractionState(parent=own.p), "abp")
        CLOCK["s"] = b.s
        b.s._right = 1000 + rotation - 1
        b.send("a", P.Call(9, ASK), P.Withdraw(key=9))
        b.s.run()
        assert replies(b) == [(9, P.refused("withdrawn"))] and b.s.sent(Prompt) == []


def test_a_multiple_choice_question_takes_only_distinct_entries_of_its_choices():
    """change 2: ``select: "many"`` (a ``question`` with ``choices`` only) is shown with the prompt and admits
    ``{choices: [...], note?}``, one or more distinct entries of ``choices``."""
    b = bench()
    many = {**ASK, "choices": ["red", "green", "blue"], "select": "many"}
    for k, bad in enumerate([{**ASK, "select": "many"}, {**APPROVE, "select": "many"}, {**many, "select": "all"},
                             {**ASK, "choices": ["x"], "select": None}], 10):
        assert b.ask("a", (k, bad)) == {k: P.refused("bad_request")}, bad
    b.ask("a", (1, many), (2, {**ASK, "choices": ["red", "green"], "select": "one"}))
    p1, p2 = sorted(b.me.read(Prompt), key=lambda p: p.select or "")
    assert (p1.select, p1.choices) == ("many", ["red", "green", "blue"]) and p2.select == "one"
    iota = iota_of(b, 1)
    for n, answer in enumerate([{"choice": "red"}, {"choices": []}, {"choices": ["red", "red"]}, {"choices": ["pink"]},
                                {"choices": "red"}, {"choices": ["red"], "why": "x"}], 1):
        respond(b, iota, n, answer)
        b.s.run()
    assert told(b, iota) == [(n, "bad_answer") for n in range(1, 7)] and replies(b) == []
    respond(b, iota, 7, {"choices": ["blue", "red"], "note": "both"})
    respond(b, iota_of(b, 2), 1, {"choices": ["red"]})
    b.s.run()
    assert told(b, iota) == [(7, {"choices": ["blue", "red"], "note": "both"})]
    assert told(b, iota_of(b, 2)) == [(1, "bad_answer")]
    assert replies(b) == [(1, P.ok({"answer": {"choices": ["blue", "red"], "note": "both"}, "by": "alice"}))]
    d = b.ask("a", (3, {"op": "describe"}))[3]["ok"]
    assert d["select"] == ["one", "many"] and d["expiry"] == {"default_ms": 600_000, "max_ms": 30 * 24 * 3_600_000}
    judged(b.s)


def presenter_got(b: Bench, iota) -> list:
    """What the presenter's end of ι has been sent, in order: the class names."""
    out = []
    for m, n in b.s.incoming[iota.dual].items():
        for cls in (P.Expired, P.Resolved, P.NotAdmitted, Prompt):
            if isinstance(x := cls.from_bytes(m), cls):
                out += [type(x).__name__] * n
    return out


def test_an_unanswered_question_expires_at_its_time_woken_by_a_wait():
    """change 3: shown with ``expires_at``; ``WAKE`` spawns a Wait for it; with no other traffic, its ``woke`` wakes the
    service, which writes ``expired {iota}`` on ι, gives ι back, and answers ``refused(expired)`` (recorded ``DONE``)."""
    b = bench()
    b.ask("a", (1, {**ASK, "expiry_ms": 5_000}))
    [p] = b.me.read(Prompt)
    iota = iota_of(b, 1)
    [w] = b.state.waits
    assert p.expires_at == b.state.questions[iota].expires_at == w.until_ms and w.id == 1
    assert BASE < p.expires_at - 5_000 <= BASE + b.s.time and len(b.s.named("std.wait")) == 1
    assert replies(b) == [] and "it" not in b.s.waited      # it rests with no hint
    b.s.time = w.until_ms - BASE - 1
    b.s.run()
    assert replies(b) == [] and b.kept() == [(1, "intent")]   # never before its time
    b.s.time = w.until_ms - BASE            # nothing else arrives: the Wait's time comes
    b.s.run()
    assert replies(b) == [(1, P.refused("expired"))] and b.kept() == [(1, "done")]
    assert presenter_got(b, iota) == ["Expired"] and iota in b.me.endpoints     # (the prompt read above) expired, then ι back
    assert [m.iota for m in b.s.sent(P.Expired)] == [P.ref(iota)["chan"]]
    assert b.state.waits == [] and b.s.named("std.wait") == [] and len(b.s.sent(P.Woke)) == 1
    assert b.ask("a", (1, {**ASK, "expiry_ms": 5_000})) == {1: P.refused("expired")}       # a repeat: the recorded answer
    judged(b.s)


def test_a_response_written_before_the_expiry_is_read_wins():
    """§7: a response already written is read first, even after ``expires_at``: the answer wins over the expiry."""
    b = bench()
    b.ask("a", (1, {**ASK, "expiry_ms": 5_000}))
    iota, [w] = iota_of(b, 1), b.state.waits
    respond(b, iota, 1, "yes")              # written before the time, read after it
    b.s.time = w.until_ms - BASE + 10
    b.s.run()
    assert replies(b) == [(1, P.ok({"answer": "yes", "by": "alice"}))] and b.s.sent(P.Expired) == []
    assert told(b, iota) == [(1, "yes")]
    judged(b.s)


def test_a_resolved_question_gives_its_wait_back():
    """change 3: a question settled first leaves the expiries; once the slice since the spawn has passed (rule B5),
    ``WAKE`` gives its Wait back: the Wait ends with no ``woke``."""
    b = bench()
    b.ask("a", (1, ASK))
    [w] = b.state.waits
    assert w.until_ms == b.state.questions[iota_of(b, 1)].expires_at
    b.s.time += timing.SLICE_MS + 1         # a person answers after a minute
    respond(b, iota_of(b, 1), 1, "yes")
    b.s.run()
    assert replies(b) == [(1, P.ok({"answer": "yes", "by": "alice"}))]
    assert b.state.waits == [] and b.s.named("std.wait") == [] and b.s.sent(P.Woke) == []
    assert "WAKE" in steps(b.s)[2:]
    judged(b.s)


def test_an_earlier_expiry_gets_a_second_wait_and_never_more_than_two():
    """rules B3, B5: a Wait for the earliest due; a new one only for an earlier due, at most one per slice (within it,
    the newest tracked Wait is moved earlier instead); at the bound the latest is given back first."""
    b = bench()
    b.ask("a", (1, {**ASK, "expiry_ms": 3_600_000}))
    [w1] = b.state.waits
    b.ask("a", (2, {**ASK, "expiry_ms": 7_200_000}))         # later: covered by the tracked Wait
    assert b.state.waits == [w1]
    b.ask("a", (3, {**ASK, "expiry_ms": 600_000}))           # earlier, within the slice: w1 moved to it, none spawned
    q3 = b.state.questions[iota_of(b, 3)].expires_at
    assert b.state.waits == [timing.WaitRec(w1.id, w1.ep, q3)] and len(b.s.named("std.wait")) == 1
    assert [m.until_ms for m in b.s.sent(P.Earlier)] == [q3]
    b.s.time += timing.SLICE_MS + 1
    b.ask("a", (4, {**ASK, "expiry_ms": 1_800_000}))         # later than the moved Wait: covered
    assert [w.until_ms for w in b.state.waits] == [q3]
    b.ask("a", (5, {**ASK, "expiry_ms": 300_000}))           # earlier, after the slice: a second Wait
    w1_, w2 = b.state.waits
    assert w1_.id == w1.id and w2.until_ms == b.state.questions[iota_of(b, 5)].expires_at and w2.id == 2
    b.s.time += timing.SLICE_MS + 1
    b.ask("a", (6, {**ASK, "expiry_ms": 120_000}))           # earlier again, at the bound: the latest (w1) given back
    assert [w.id for w in b.state.waits] == [2, 3] and b.state.waits[1].until_ms == b.state.questions[iota_of(b, 6)].expires_at
    assert all(len(x.get("waits", [])) <= 2 for x in states(b))
    assert len(b.s.named("std.wait")) <= 3                   # live: the bound and those cancelled within the slice
    b.s.time += timing.SLICE_MS + 1
    b.s.run()
    assert len(b.s.named("std.wait")) == 2
    judged(b.s)


def spawns(b: Bench) -> int:
    return len([x for n, _, st in b.s.journal if n == "it" for x in st if type(x).__name__ == "Spawn"])


def test_an_earlier_due_within_the_slice_is_met_by_the_long_wait_moved_earlier():
    """The owner's scenario (timing.md rule B3): at t a question expiring in an hour, its Wait for t + 1 h; at t + 5 s a
    question expiring in 10 s. No second Wait within the slice: the tracked one gets ``earlier`` and reads it at its
    next slice, so the expiry is written by its due + one slice, never at t + 1 h."""
    b = bench()
    b.ask("a", (1, {**ASK, "expiry_ms": 3_600_000}))
    [w] = b.state.waits
    b.s.time += 5_000
    b.ask("a", (2, {**ASK, "expiry_ms": 10_000}))
    due = b.state.questions[iota_of(b, 2)].expires_at
    assert b.state.waits == [timing.WaitRec(w.id, w.ep, due)] and spawns(b) == 1 and len(b.s.named("std.wait")) == 1
    [name] = b.s.named("std.wait")
    b.s.time = due - BASE                   # the due: the Wait still sleeps out the slice it was told in (the worst case)
    b.s.run()
    assert replies(b) == []
    b.s.time = b.s.mail_at[name] + timing.SLICE_MS          # its next slice: it reads ``earlier``, its time has passed
    b.s.run()
    assert replies(b) == [(2, P.refused("expired"))] and b.kept() == [(1, "intent"), (2, "done")]
    assert b.s.time <= due - BASE + timing.SLICE_MS and len(b.s.sent(P.Woke)) == 1    # by the due + one slice
    assert spawns(b) == 2 and [x.until_ms for x in b.state.waits] == [b.state.questions[iota_of(b, 1)].expires_at]
    judged(b.s)


def test_with_a_short_slice_the_waits_and_their_gate_follow_the_workers_setting():
    """timing.md §III.3: a Worker's ``timing.slice_ms`` of 2 s: the Wait is spawned with it, an ``earlier`` is read by
    its due + 2 s, and a second Wait for an earlier due is spawned once 2 s have passed since the first."""
    from entelia_std import runtime
    kept = dict(runtime.config())
    runtime.configure({**kept, "timing": {"slice_ms": 2_000}})
    try:
        b = bench()
        b.ask("a", (1, {**ASK, "expiry_ms": 3_600_000}))
        [w] = b.state.waits
        [name] = b.s.named("std.wait")
        assert b.s.state(name).slice_ms == 2_000
        b.s.time += 500
        b.ask("a", (2, {**ASK, "expiry_ms": 1_000}))           # within the slice: w moved earlier
        due = b.state.questions[iota_of(b, 2)].expires_at
        assert b.state.waits == [timing.WaitRec(w.id, w.ep, due)] and spawns(b) == 1
        b.s.time = b.s.mail_at[name] + 2_000
        b.s.run()
        assert replies(b) == [(2, P.refused("expired"))] and b.s.time <= due - BASE + 2_000
        b.s.time += 2_001
        b.ask("a", (3, {**ASK, "expiry_ms": 1_000}))           # the slice passed: a Wait of its own, at once
        assert spawns(b) == 3 and min(x.until_ms for x in b.state.waits) == b.state.questions[iota_of(b, 3)].expires_at
        judged(b.s)
    finally:
        runtime.configure(kept)


def test_a_wait_moved_earlier_while_it_answers_for_its_old_time_is_harmless():
    """A retarget racing the Wait's own answer (the Interaction's Worker clock 5 s behind the Wait's): the ``woke`` it
    sends for its old time drops the record (rule B4), the expiry not yet come is checked again, and a new Wait is
    spawned for it at once (none tracked)."""
    b = bench()
    b.ask("a", (1, {**ASK, "expiry_ms": 20_000}))
    [w] = b.state.waits
    [name] = b.s.named("std.wait")
    b.s.time = w.until_ms - BASE
    b.s.activate(name)                      # its time came: ``ANSWER`` entered, ``woke`` not sent yet
    assert b.s.state(name).step == "ANSWER"
    b.s.time -= 5_000                       # the Interaction's clock
    b.send("a", (2, {**ASK, "expiry_ms": 1_000}))
    for _ in range(10):                     # the Interaction alone, until it has moved the Wait
        if b.s.sent(P.Earlier):
            break
        b.s.activate("it")
    due = b.state.questions[iota_of(b, 2)].expires_at
    assert due < w.until_ms and len(b.s.sent(P.Earlier)) == 1 and b.s.state(name).step == "ANSWER"
    assert b.state.waits == [timing.WaitRec(w.id, w.ep, due)]
    b.s.run()
    assert replies(b) == [] and len(b.s.sent(P.Woke)) == 1      # woke for its old time: nothing expired yet
    [w2] = b.state.waits
    assert w2.until_ms == due and w2.id != w.id and spawns(b) == 2
    b.s.time = due - BASE
    b.s.run()
    assert replies(b) == [(2, P.refused("expired"))] and b.kept() == [(1, "intent"), (2, "done")]
    judged(b.s)


def test_a_stale_woke_changes_nothing():
    """H17: a ``woke`` that matches no tracked Wait is a stray; a late one, for a question already resolved, only drops
    its record: nothing expires."""
    b = bench()
    b.ask("a", (1, {**ASK, "expiry_ms": 5_000}))
    [w] = b.state.waits
    b.send("b", P.Woke(id=w.id))            # its id, over an end that is no Wait's
    b.send("b", P.Woke(id=99))
    b.s.run()
    assert b.state.strays == 2 and b.state.waits == [w] and replies(b) == [] and b.kept() == [(1, "intent")]
    respond(b, iota_of(b, 1), 1, "yes")     # within the slice: the Wait stays tracked
    b.s.run()
    assert b.state.waits == [w] and replies(b) == [(1, P.ok({"answer": "yes", "by": "alice"}))]
    b.s.time = w.until_ms - BASE
    b.s.run()                               # its ``woke`` now: a wake, never a decision
    assert b.state.waits == [] and b.state.strays == 2 and b.s.sent(P.Expired) == [] and b.kept() == [(1, "done")]
    judged(b.s)


def test_expiry_off():
    """``expiry_ms: null`` at creation: a question never expires unless it says so; a question's own ``null`` overrides
    the service's setting; an ``expiry_ms`` out of range is ``bad_request``."""
    b = bench(expiry_ms=None)
    b.ask("a", (1, ASK))
    [p] = b.me.read(Prompt)
    assert p.expires_at is None and b.state.waits == [] and "WAKE" not in steps(b.s)
    assert "expires_at" not in p.to_value() and "select" not in p.to_value()        # written only when set
    b.ask("a", (2, {**ASK, "expiry_ms": 5_000}))
    assert [w.until_ms for w in b.state.waits] == [b.state.questions[iota_of(b, 2)].expires_at]
    d = bench()
    d.ask("a", (1, {**ASK, "expiry_ms": None}))
    assert d.state.waits == [] and d.state.questions[iota_of(d, 1)].expires_at is None
    for k, ms in enumerate([999, 30 * 24 * 3_600_000 + 1, -1, "5000", True], 10):
        assert d.ask("a", (k, {**ASK, "expiry_ms": ms})) == {k: P.refused("bad_request")}, ms
    assert d.ask("a", (20, {"op": "describe"}))[20]["ok"]["expiry"]["default_ms"] == 600_000
    assert b.ask("a", (20, {"op": "describe"}))[20]["ok"]["expiry"]["default_ms"] is None


def test_stop_withdraws_every_question_and_gives_back_every_wait():
    """change 5: on ``Stop`` the pending questions are withdrawn (``uncertain``), and ``ENDING`` gives back every live
    Wait with every other end; the Waits end with no ``woke``."""
    b = bench()
    b.ask("a", (1, {**ASK, "expiry_ms": 3_600_000}))
    b.s.time += timing.SLICE_MS + 1
    b.ask("a", (2, {**ASK, "expiry_ms": 5_000}))
    assert len(b.state.waits) == 2 and len(b.s.named("std.wait")) == 2
    b.send("p", P.Stop())
    b.s.run()
    assert sorted(replies(b)) == [(1, P.UNCERTAIN), (2, P.UNCERTAIN)] and "it" not in b.s.executors
    assert b.s.named("std.wait") == [] and b.s.sent(P.Woke) == []
    judged(b.s)
