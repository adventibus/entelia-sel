"""Interaction, Part I (docs/spec/executors/interaction.md), from outside only. The test's client is both the asker
(ends ``ask``, ``ask2``) and the presenter (``present``, the parent end): "a test presenter of a dozen lines" (§10).

Questions never expire unless they say so (``expiry_ms: null``), but the one test of expiry.
"""

from __future__ import annotations

import hashlib
import json
import time

import pytest

import contract_impls
from contract_forms import kind, ok, reason, refused
from contract_harness import until

IMPLS = contract_impls.of("interaction")


@pytest.fixture(params=IMPLS, ids=repr)
def ui(request, system):
    return system(request.param, expiry_ms=None)


@pytest.fixture(params=IMPLS, ids=repr)
def ui_expiring(request, system):
    return system(request.param, expiry_ms=600000)


def prompts(ui) -> list[tuple[dict, dict]]:
    """Every prompt the presenter was shown: (ι, the prompt), ι being the presenter's end it came on."""
    return [(x["on"], x["m"]) for x in ui.client_state()["inbox"] if isinstance(x["m"], dict) and x["m"].get("p") == "prompt"]


def shown(ui, n: int = 1) -> tuple[dict, dict]:
    return until(lambda: len(p := prompts(ui)) >= n and p, 60, f"prompt {n} shown")[n - 1]


def notices(ui, iota: dict, p: str) -> list[dict]:
    return [m for m in ui.messages(iota) if isinstance(m, dict) and m.get("p") == p]


def respond_msg(iota: dict, request: str, answer, principal: str = "alice") -> dict:
    """§4.4: `respond {iota, request, answer, principal}`, naming ι by its channel's name (``{"alloc": …}``), the form
    the notices echo back (GAPS.md G3)."""
    return {"p": "respond", "iota": iota["chan"], "request": request, "answer": answer, "principal": principal}


def respond(ui, iota: dict, request: str, answer, principal: str = "alice") -> None:
    ui.send(iota, respond_msg(iota, request, answer, principal))


def jcs_digest(value) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                                 ensure_ascii=False).encode()).hexdigest()


# ---- §4 ok shapes ----------------------------------------------------------------------------------------------


def test_describe_shape(ui):
    d = ok(ui.ask(ui.end("ask"), {"op": "describe"}))
    assert {"kinds", "max_question_bytes", "choices", "notify", "select", "expiry", "ops"} <= set(d)
    assert set(d["kinds"]) == {"question", "approve", "plan", "authorize"}
    assert d["select"] == ["one", "many"] and d["expiry"]["default_ms"] is None and isinstance(d["expiry"]["max_ms"], int)


def test_free_question_answered(ui):
    ask = ui.end("ask")
    k = ui.call(ask, {"op": "ask", "question": "Your name?", "conversation": "c1"})
    iota, p = shown(ui)
    assert p["question"] == "Your name?" and p["kind"] == "question" and p["conversation"] == "c1"
    assert {"responders", "observers"} <= set(p) and "choices" not in p
    assert iota not in (ui.end("present"), ask)                                    # its own identity channel
    respond(ui, iota, "r1", "Ada")
    assert ok(ui.answer(ask, k)) == {"answer": "Ada", "by": "alice"}
    res = until(lambda: notices(ui, iota, "resolved"), 30, "resolved")
    assert res[0]["request"] == "r1" and res[0]["answer"] == "Ada" and res[0]["by"] == "alice"
    respond(ui, iota, "r2", "Bob", "bob")                                         # §7: a later one gets the same
    later = until(lambda: [r for r in notices(ui, iota, "resolved") if r["request"] == "r2"], 30, "told")
    assert later[0]["answer"] == "Ada"
    assert len(ui.replies(ask, k)) == 1


def test_respond_naming_iota_by_an_end_is_a_bad_request(ui):
    """§4.4: ι is named by its channel's name; an endpoint reference of ι is told `not_admitted {why: bad_request}`
    and changes nothing (GAPS.md G3)."""
    ask = ui.end("ask")
    k = ui.call(ask, {"op": "ask", "question": "Your name?"})
    iota, _ = shown(ui)
    ui.send(iota, {"p": "respond", "iota": iota, "request": "r1", "answer": "Ada", "principal": "alice"})
    na = until(lambda: notices(ui, iota, "not_admitted"), 30, "not admitted")
    assert na[0]["why"] == "bad_request" and na[0]["request"] == "r1"
    assert ui.replies(ask, k) == []
    respond(ui, iota, "r2", "Ada")
    assert ok(ui.answer(ask, k)) == {"answer": "Ada", "by": "alice"}


def test_choices_and_admission(ui):
    ask = ui.end("ask")
    k = ui.call(ask, {"op": "ask", "question": "Ship?", "choices": ["yes", "no"], "responders": ["bob"]})
    iota, p = shown(ui)
    assert p["choices"] == ["yes", "no"] and p["responders"] == ["bob"]
    respond(ui, iota, "r1", {"choice": "yes"}, "alice")
    na = until(lambda: notices(ui, iota, "not_admitted"), 30, "not admitted")
    assert na[0]["why"] == "not_responder"
    respond(ui, iota, "r2", {"choice": "maybe"}, "bob")
    until(lambda: [n for n in notices(ui, iota, "not_admitted") if n["why"] == "bad_answer"], 30, "bad answer")
    assert ui.replies(ask, k) == []                                                # still pending
    respond(ui, iota, "r3", {"choice": "no", "note": "not today"}, "bob")
    assert ok(ui.answer(ask, k)) == {"answer": {"choice": "no", "note": "not today"}, "by": "bob"}


def test_select_many(ui):
    ask = ui.end("ask")
    k = ui.call(ask, {"op": "ask", "question": "Which?", "choices": ["a", "b", "c"], "select": "many"})
    iota, p = shown(ui)
    assert p["select"] == "many"
    respond(ui, iota, "r1", {"choices": ["a", "c"]})
    assert ok(ui.answer(ask, k))["answer"] == {"choices": ["a", "c"]}


def test_approval_bound_to_its_input(ui):
    ask = ui.end("ask")
    inp = {"op": "deploy", "app": "web"}
    about = {"tool": "deploy", "binding": "deployer#1", "operation": "deploy", "revision": "7", "input": inp,
             "input_digest": jcs_digest(inp), "scope": None, "expires": {"uses": 1}}
    k = ui.call(ask, {"op": "ask", "kind": "approve", "question": "Deploy web?", "about": about})
    iota, p = shown(ui)
    assert p["kind"] == "approve" and p["about"]["input"] == inp
    assert p.get("choices") in (None, ["approve", "deny"])                         # §4.1: the kind's default
    respond(ui, iota, "r1", {"choice": "approve"})
    assert ok(ui.answer(ask, k))["answer"] == {"choice": "approve"}
    wrong = dict(about, input_digest="sha256:" + "0" * 64)
    assert reason(ui.ask(ask, {"op": "ask", "kind": "approve", "question": "?", "about": wrong})) == "bad_request"


def test_notify(ui):
    assert ok(ui.ask(ui.end("ask"), {"op": "notify", "text": "50% done", "conversation": "c1"})) == {}
    show = until(lambda: [m for m in ui.messages(ui.end("present")) if isinstance(m, dict) and m.get("p") == "show"],
                 30, "shown")
    assert show[0]["text"] == "50% done" and show[0]["conversation"] == "c1" and "observers" in show[0]
    assert prompts(ui) == []                                                      # no ι for a notice


# ---- §5 refusals -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("req", [
    {"op": "ask", "question": "?", "kind": "gossip"},
    {"op": "ask", "question": 5},
    {"op": "ask", "question": "?", "choices": ["a", "a"]},
    {"op": "ask", "question": "?", "choices": []},
    {"op": "ask", "question": "?", "select": "many"},
    {"op": "ask", "question": "?", "kind": "approve", "about": {"tool": "x"}, "choices": ["a"], "select": "many"},
    {"op": "ask", "question": "?", "expiry_ms": 5},
    {"op": "ask", "question": "?", "kind": "authorize", "about": {"service": "s", "url": "ftp://x"}},
    {"op": "notify", "text": 3},
])
def test_bad_requests_show_nothing(ui, req):
    assert reason(ui.ask(ui.end("ask"), req)) == "bad_request"
    assert prompts(ui) == []


def test_unknown_op_and_too_long(ui):
    assert reason(ui.ask(ui.end("ask"), {"op": "shout"})) == "unknown_op"
    assert reason(ui.ask(ui.end("ask"), {"op": "ask", "question": "x" * 40000})) in ("too_long", "too_large")


# ---- §4.2, §7 withdrawal, expiry -------------------------------------------------------------------------------


def test_withdraw_after_shown_is_uncertain(ui):
    ask = ui.end("ask")
    k = ui.call(ask, {"op": "ask", "question": "Still there?"})
    iota, _ = shown(ui)
    ui.send(ui.end("ask2"), {"p": "withdraw", "key": k})                            # another end: no effect
    time.sleep(1)
    assert ui.replies(ask, k) == []
    ui.send(ask, {"p": "withdraw", "key": k})
    out = ui.answer(ask, k)
    assert kind(out) == "uncertain" and out["uncertain"] is None                   # no call_id: nothing to settle
    respond(ui, iota, "r1", "late")                                                 # a response after: reaches nobody
    time.sleep(2)
    assert len(ui.replies(ask, k)) == 1


def test_ask_and_withdraw_in_one_commit(ui):
    ask = ui.end("ask")
    ui.do(ui.send_step(ask, {"p": "call", "key": 50, "req": {"op": "ask", "question": "never"}}),
          ui.send_step(ask, {"p": "withdraw", "key": 50}))
    assert reason(ui.answer(ask, 50)) == "withdrawn"
    assert prompts(ui) == []


def test_expiry_is_not_a_denial(ui_expiring):
    ui = ui_expiring
    ask = ui.end("ask")
    k = ui.call(ask, {"op": "ask", "question": "Quick!", "choices": ["approve", "deny"], "expiry_ms": 1000})
    iota, p = shown(ui)
    assert isinstance(p["expires_at"], int)
    out = ui.answer(ask, k, timeout=120)
    assert reason(out) == "expired", out
    assert until(lambda: notices(ui, iota, "expired"), 30, "expired notice")
    respond(ui, iota, "r1", {"choice": "approve"})                                  # late: decides nothing
    time.sleep(2)
    assert len(ui.replies(ask, k)) == 1


def test_repeat_after_resolution(ui):
    ask = ui.end("ask")
    req = {"op": "ask", "question": "Again?"}
    k = ui.call(ask, req)
    iota, _ = shown(ui)
    respond(ui, iota, "r1", "yes")
    first = ui.answer(ask, k)
    ui.call(ask, req, key=k)
    assert ui.answer(ask, k, nth=2) == first
    assert len(prompts(ui)) == 1                                                     # never shown twice
    assert reason(ui.ask(ask, {"op": "ask", "question": "other"}, key=k, nth=3)) == "conflict"


# ---- §8 lifecycle: Stop, late answers ------------------------------------------------------------------------------


def test_stop_only_from_the_presenter(ui):
    ask = ui.end("ask")
    ui.send(ask, {"p": "stop"})                                                       # no effect
    k = ui.call(ask, {"op": "ask", "question": "Before the end?"})
    iota, _ = shown(ui)
    ui.send(ui.end("present"), {"p": "stop"})
    out = ui.answer(ask, k)
    assert kind(out) == "uncertain"                                                   # shown, never answered
    new = ui.answered_or_returned(ask, ui.call(ask, {"op": "ask", "question": "After?"}))
    assert new is None or refused(new, "ending"), new
    assert len(prompts(ui)) == 1
    ui.wait_gone("ui")


def test_response_read_before_the_withdrawal_resolves(ui):
    """§7, §8.1: a response already written when the withdrawal comes is read first and resolves the question."""
    ask = ui.end("ask")
    k = ui.call(ask, {"op": "ask", "question": "Race?"})
    iota, _ = shown(ui)
    ui.do(ui.send_step(iota, respond_msg(iota, "r1", "won")),
          ui.send_step(ask, {"p": "withdraw", "key": k}))
    assert ok(ui.answer(ask, k))["answer"] == "won"
