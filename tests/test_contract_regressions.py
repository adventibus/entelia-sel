"""Regression tests (directive F.7, G3 SEL-01 and SEL-02), against Formal 0.1.2 at
``entelia-formal`` ``v0.1.2`` (contract table: ``docs/plans/contract-table.md``). The SEL-02 checker
tests use revision-3 states of ``docs/spec/proposals/request-identity.md``, with input evidence (§7).

Each defect is tested twice, independently: once on the implementation (the program alone, through
``translate``), once on its conformance checker (a hand-made history with the forbidden transition).
A checker test never uses the implementation to build its history, so a misreading shared by both
(the T0 case: ``intent → ABSENT``, once allowed by the Tool and by ``tool_records``) fails both.

SEL-01 is fixed (a release keeps ``intent`` and ``uncertain`` entries; ``tool_records`` reports
their removal as ``[tool/unsettled-removed]``); its tests are ordinary tests now. Tests of a defect
that is still present are ``xfail(strict=True)`` (``SEL02``, ``ACK``);
construction tests live in ``test_request_identity.py`` and the baseline evidence in
``test_baseline_regressions.py`` (request-identity.md revision 3 §8): they must fail today, and they
fail the suite once the defect is fixed, until their marker is removed. ``pytest --runxfail`` runs
them as ordinary tests, which is how the defects are shown. Unmarked tests are guards: behaviour
that is right today and must stay right through the fix.
"""

from __future__ import annotations

import copy
import json

import pytest
from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_conformance import checks
from entelia_interaction import InteractionState, UserInteraction
from entelia_std import protocol as P

from test_core_construction import calls, written

SEL02 = pytest.mark.xfail(strict=True, reason="SEL-02: request identity is the key, not (session, seq)")
ACK = pytest.mark.xfail(strict=True, reason="SEL-02: I0 retirement is not grounded in a recorded acknowledgement")


# ---- shared: driving one program to quiescence --------------------------------------------------

A, B, PARENT = (Endpoint(Init(i), "+") for i in range(3))
TOOL_NAMES = {"a": A, "b": B, "parent": PARENT}


def settle_tool(program, s, **chans: Payload):
    commits = []
    while True:
        view = View(program.typed_state(s), {e: chans.get(n, Payload([])) for n, e in TOOL_NAMES.items()})
        c = translate(program, view, x=7, n=1, trace=True)
        chans = {}
        if c.kind != "step":
            return s, commits
        commits.append(c)
        s = c.states[-1]


def settle_user(program, s, inputs=()):
    commits, inputs = [], list(enumerate(inputs))
    while True:
        view = View(program.typed_state(s), {})
        c = translate(program, view, x=7, n=1, inputs=inputs, trace=True)
        inputs = []
        if c.kind != "step":
            return s, commits
        commits.append(c)
        s = c.states[-1]


def asked() -> InteractionState:
    """An Interaction service with one unsettled call: ``ask`` through ``a`` with key 1, its intent
    recorded and the prompt out, no answer yet."""
    s, _ = settle_tool(UserInteraction(), InteractionState(parent=PARENT), a=calls((1, {"op": "ask", "question": "ok?"})))
    assert [(e["key"], e["st"]) for e in s.record] == [(1, "intent")]
    return s


# ---- SEL-01, implementation: T0 never removes an unsettled entry --------------------------------

def test_a_release_keeps_an_intent_entry():
    """Formal T0 (``306f678`` spec/sel.md SEL4): "an entry intent(q) is kept or becomes done(q,r) for
    the same q, and is never removed: neither a release nor a close ends the responsibility for an
    unsettled invocation"."""
    s, _ = settle_tool(UserInteraction(), asked(), a=P.Release(2).payload())
    assert [(e["key"], e["st"]) for e in s.record] == [(1, "intent")]


def test_a_release_keeps_an_uncertain_entry():
    """``uncertain`` is SEL's record of an intent whose invocation may or may not have happened
    (T3): unresolved under T0, not a settled result, so a release does not remove it."""
    s = asked()
    s.record = [{**s.record[0], "st": "uncertain", "out": P.UNCERTAIN}]
    s, _ = settle_tool(UserInteraction(), s, a=P.Release(2).payload())
    assert [(e["key"], e["st"]) for e in s.record] == [(1, "uncertain")]


def test_a_released_key_with_an_open_intent_is_answered_from_the_record_and_never_recorded_again():
    """SEL-3 item 6: after the release, a duplicate call with the key starts nothing new; the open
    intent stays the one responsibility for it."""
    s, _ = settle_tool(UserInteraction(), asked(), a=P.Release(2).payload())
    s, commits = settle_tool(UserInteraction(), s, a=calls((1, {"op": "ask", "question": "ok?"})))
    assert [(e["key"], e["st"]) for e in s.record] == [(1, "intent")]
    assert all(type(st).__name__ != "Write" or st.ep == A for c in commits for st in c.steps)  # no second prompt


def test_a_release_removes_a_settled_entry():
    """Guard: a ``done`` entry below the end's bound goes (T0′), and its key is then refused."""
    s = asked()
    s.record = [{**s.record[0], "st": "done", "out": P.ok({"answer": "yes"})}]
    s, _ = settle_tool(UserInteraction(), s, a=P.Release(2).payload())
    assert s.record == []
    s, commits = settle_tool(UserInteraction(), s, a=calls((1, {"op": "ask", "question": "ok?"})))
    assert s.record == [] and [m.out for m in written(commits, A)] == [P.refused("released")]


# ---- SEL-01, checker: tool_records finds the removal of an unsettled entry ----------------------

def _snap(states: dict, channels: dict | None = None) -> checks.Snapshot:
    s = checks.Snapshot({"executors": {}, "channels": channels or {}})
    s.states = copy.deepcopy(states)
    return s


VIA = {"chan": {"alloc": [1, 0, 1]}, "sign": "-"}
RELEASE_2 = [{"msg": m["msg"], "count": m["count"]} for m in P.Release(2).payload().to_json()]
BUFFERED = {"alloc:1:0:1": {"+": {"owner": "c", "h": []}, "-": {"owner": "w", "h": RELEASE_2}}}
EMPTY = {"alloc:1:0:1": {"+": {"owner": "c", "h": []}, "-": {"owner": "w", "h": []}}}


def _entry(key: int, st: str) -> dict:
    out = {"intent": None, "uncertain": {"uncertain": {}}, "done": {"ok": {}}}[st]
    return {"via": VIA, "key": key, "req": {"op": "write"}, "st": st, "out": out, "x": 1}


def _release_history(st: str) -> list[checks.Snapshot]:
    """Entries 0 (``st``) and 2 (done); the caller's ``release(2)`` read; then entry 0 is gone."""
    before = _snap({"w": ("std.workspace", {"record": [_entry(0, st), _entry(2, "done")]})}, BUFFERED)
    after = _snap({"w": ("std.workspace", {"record": [_entry(2, "done")], "low": [[VIA, 2]]})}, EMPTY)
    return [before, after]


def test_the_checker_finds_an_intent_removed_by_a_release():
    assert _finds("tool/unsettled-removed", checks.tool_records(_release_history("intent")))


def test_the_checker_finds_an_uncertain_entry_removed_by_a_release():
    assert _finds("tool/unsettled-removed", checks.tool_records(_release_history("uncertain")))


def test_the_checker_accepts_a_done_entry_removed_by_a_release():
    """Guard: the checker must not reject the allowed removal."""
    assert checks.tool_records(_release_history("done")) == []


# ---- SEL-02, checker: ingress finds identity and grounding violations ---------------------------

LANE = "0123456789abcdef0123456789abcdef"
# Hand-made revision-4 states. They keep today's ``watermark`` beside the lanes, so that today's
# checker, which reads only the watermark, accepts what it should not: each defect test isolates one
# rule of request-identity.md §7 that the checker does not have.

def _user(requests: dict, lanes: dict, watermark: int = 0) -> dict:
    return {"principal": "alice", "alias": "session.a", "requests": requests, "r": None, "scoped": {}, "children": {},
            "target": {"type": "std.agent"}, "delegations": [], "calls": [], "watermark": watermark,
            "lanes": lanes, "next_seq": 1024}


def _lane(low: int = 0, by: str | None = None, owner: str = "alice") -> dict:
    return {LANE: {"owner": owner, "kind": "work", "from": 0, "low": low, "to": 1024, "by": by, "open": True, "over": False}}


def _allow(p, a):
    """alice may do everything these histories record; mallory nothing. A test that expects a
    violation for mallory has a twin that records the same thing for alice and expects none."""
    scopes = ["session:task", "session:respond", "session:release", "session:reserve", "session:lane_close"]
    return a in {"alice": scopes}.get(p, [])


def _r(seq: int | None, status: str = "done", op: str = "task", by: str = "alice", **x) -> dict:
    return {"digest": f"d{seq}", "status": status, "out": {"ok": {}} if status == "done" else None, "by": by, "op": op,
            **({"seq": seq} if seq is not None else {}), **x}


def _ingress(*states: dict, taken: dict | None = None) -> list[str]:
    """``taken``: commit index → the inputs it took (body without assertion, with ``by``), the input
    evidence of §7. Passed once the checker takes it."""
    import inspect
    h = [_snap({"u": ("std.session", s)}) for s in states]
    if "taken" in inspect.signature(checks.ingress).parameters:
        return checks.ingress(h, _allow, taken=lambda i: (taken or {}).get(i, []))
    return checks.ingress(h, _allow)


def _finds(rule: str, problems: list[str]) -> bool:
    """The checker reported a violation of ``rule`` (an ``ingress`` tag of request-identity.md §7,
    or a full ``tool/<rule>`` tag), not merely something."""
    tag = rule if "/" in rule else f"ingress/{rule}"
    return any(p.startswith(f"[{tag}]") for p in problems)


def _released(below: int, by: str = "alice") -> dict:
    return {1: [{"op": "release", "lane": LANE, "below": below, "by": by}]}


SETTLED = {"0": _r(0), "1": _r(1)}


@ACK
def test_the_checker_finds_a_retirement_without_a_recorded_acknowledgement():
    """§7 rule 6: entries go only when their lane's ``low`` rose past them. Here the lane is unchanged
    (no acknowledgement recorded), only the old watermark rose."""
    assert _finds("entry-removed", _ingress(_user(SETTLED, _lane()), _user({}, _lane(), watermark=2)))


@ACK
def test_the_checker_finds_a_release_recorded_for_someone_not_allowed_to_release():
    """§7 rule 2: a raised ``low`` names who released; mallory is neither the owner nor the principal."""
    assert _finds("release", _ingress(_user(SETTLED, _lane()), _user({}, _lane(2, "mallory"), watermark=2),
                                      taken=_released(2, "mallory")))


def test_the_checker_accepts_a_retirement_grounded_in_the_owners_release():
    """Guard: the valid history passes today and must pass after the fix."""
    assert _ingress(_user(SETTLED, _lane()), _user({}, _lane(2, "alice"), watermark=2), taken=_released(2)) == []


@SEL02
def test_the_checker_finds_an_entry_outside_every_lane():
    """§7 rule 5: every seq lies in [low, to) of a lane whose owner made the request."""
    assert _finds("placement", _ingress(_user({}, _lane()), _user({"2000": _r(2000, status="accepted")}, _lane())))


@SEL02
def test_the_checker_finds_an_unsequenced_entry():
    assert _finds("placement", _ingress(_user({}, _lane()), _user({"k": _r(None, status="accepted")}, _lane())))


def test_the_checker_finds_a_retired_seq_admitted_again_later():
    """Guard: the readmission is found even several commits after the retirement, under a new key."""
    h = [_user({"0": _r(0)}, _lane()), _user({}, _lane(1, "alice"), watermark=1), _user({}, _lane(1, "alice"), watermark=1),
         _user({"again": _r(0, status="accepted")}, _lane(1, "alice"), watermark=1)]
    assert _finds("placement", _ingress(*h))


@ACK
def test_the_checker_finds_a_forged_acknowledgement():
    """§7 rule 3, the mutation of 2026-12-16: the state records a full release by the principal
    (``low = to``, ``by = alice``), but no release input was taken. The state alone could be forged."""
    assert _finds("release", _ingress(_user({}, _lane()), _user({}, _lane(1024, "alice"))))


def test_the_checker_finds_an_entry_released_before_its_reply_was_consumed():
    """Guard, §7 rule 8: an entry goes only if it was ``done`` in the earlier state."""
    before = _user({"0": _r(0, status="dispatched")}, _lane())
    assert _finds("entry-removed", _ingress(before, _user({}, _lane(1, "alice"), watermark=1), taken=_released(1)))


@ACK
def test_the_checker_finds_a_late_result_for_a_retired_seq():
    """§7 rule 9 (ResultsGrounded, v0.1.2): a retired seq takes no new result. Today the checker
    reports only the readmitted entry (``placement``), not the result: a defect of the checker."""
    h = [_user({}, _lane(2, "alice"), watermark=2), _user({"1": _r(1)}, _lane(2, "alice"), watermark=2)]
    assert _finds("results", _ingress(*h))

