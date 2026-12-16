"""Regression tests (directive F.7, G3 SEL-01 and SEL-02), against Formal 0.1.2 at
``entelia-formal`` ``v0.1.2`` (contract table: ``docs/plans/contract-table.md``). The SEL-02 checker
tests use revision-5 states of ``docs/spec/proposals/request-identity.md``, with input evidence (§7),
one mutation per rule of §7 with a valid twin; each asserts the tag of its rule.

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
# Hand-made revision-5 states (request-identity.md §2). The first ones keep the old ``watermark``
# beside the lanes: the old checker read only it and accepted what it should not, and the revision-5
# checker ignores it. Each test isolates one rule of §7 and asserts its tag.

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


def _ingress(*states: dict, taken: dict | None = None, allow=None, limits: dict | None = None) -> list[str]:
    """``taken``: commit index → the inputs it took (body without assertion, with ``by``), the input
    evidence of §7; a commit not in it took none."""
    h = [_snap({"u": ("std.session", s)}) for s in states]
    return checks.ingress(h, allow or _allow, taken=lambda i: (taken or {}).get(i, []), limits=limits)


def _finds(rule: str, problems: list[str]) -> bool:
    """The checker reported a violation of ``rule`` (an ``ingress`` tag of request-identity.md §7,
    or a full ``tool/<rule>`` tag), not merely something."""
    tag = rule if "/" in rule else f"ingress/{rule}"
    return any(p.startswith(f"[{tag}]") for p in problems)


def _released(below: int, by: str = "alice") -> dict:
    return {1: [{"op": "release", "lane": LANE, "below": below, "by": by}]}


SETTLED = {"0": _r(0), "1": _r(1)}


def test_the_checker_finds_a_retirement_without_a_recorded_acknowledgement():
    """§7 rule 6: entries go only when their lane's ``low`` rose past them. Here the lane is unchanged
    (no acknowledgement recorded), only the old watermark rose."""
    assert _finds("entry-removed", _ingress(_user(SETTLED, _lane()), _user({}, _lane(), watermark=2)))


def test_the_checker_finds_a_release_recorded_for_someone_not_allowed_to_release():
    """§7 rule 2: a raised ``low`` names who released; mallory is neither the owner nor the principal."""
    assert _finds("release", _ingress(_user(SETTLED, _lane()), _user({}, _lane(2, "mallory"), watermark=2),
                                      taken=_released(2, "mallory")))


def test_the_checker_accepts_a_retirement_grounded_in_the_owners_release():
    """Guard: the valid history passes today and must pass after the fix."""
    assert _ingress(_user(SETTLED, _lane()), _user({}, _lane(2, "alice"), watermark=2), taken=_released(2)) == []


def test_the_checker_finds_an_entry_outside_every_lane():
    """§7 rule 5: every seq lies in [low, to) of a lane whose owner made the request."""
    assert _finds("placement", _ingress(_user({}, _lane()), _user({"2000": _r(2000, status="accepted")}, _lane())))


def test_the_checker_finds_an_unsequenced_entry():
    assert _finds("placement", _ingress(_user({}, _lane()), _user({"k": _r(None, status="accepted")}, _lane())))


def test_the_checker_finds_a_retired_seq_admitted_again_later():
    """Guard: the readmission is found even several commits after the retirement, under a new key."""
    h = [_user({"0": _r(0)}, _lane()), _user({}, _lane(1, "alice"), watermark=1), _user({}, _lane(1, "alice"), watermark=1),
         _user({"again": _r(0, status="accepted")}, _lane(1, "alice"), watermark=1)]
    assert _finds("placement", _ingress(*h))


def test_the_checker_finds_a_forged_acknowledgement():
    """§7 rule 3, the mutation of 2026-12-16: the state records a full release by the principal
    (``low = to``, ``by = alice``), but no release input was taken. The state alone could be forged."""
    assert _finds("release", _ingress(_user({}, _lane()), _user({}, _lane(1024, "alice"))))


def test_the_checker_finds_an_entry_released_before_its_reply_was_consumed():
    """Guard, §7 rule 8: an entry goes only if it was ``done`` in the earlier state."""
    before = _user({"0": _r(0, status="dispatched")}, _lane())
    assert _finds("entry-removed", _ingress(before, _user({}, _lane(1, "alice"), watermark=1), taken=_released(1)))


def test_the_checker_finds_a_late_result_for_a_retired_seq():
    """§7 rule 9 (ResultsGrounded, v0.1.2): a retired seq takes no new result. Today the checker
    reports only the readmitted entry (``placement``), not the result: a defect of the checker."""
    h = [_user({}, _lane(2, "alice"), watermark=2), _user({"1": _r(1)}, _lane(2, "alice"), watermark=2)]
    assert _finds("results", _ingress(*h))



# ---- SEL-02, checker: one mutation per rule of §7, each with a valid twin ------------------------
# Fixtures follow the rules they are not testing (§8): one open control lane per owner; a user other
# than the principal acts only under a delegation granted in an earlier commit, naming its scopes.

WORK2 = "11111111111111111111111111111111"
CTRL = "cccccccccccccccccccccccccccccccc"
BOBS = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


def _ln(lane: str = LANE, at: int = 0, low: int | None = None, by: str | None = None, owner: str = "alice",
        kind: str = "work", open_: bool = True, over: bool = False) -> dict:
    return {lane: {"owner": owner, "kind": kind, "from": at, "low": at if low is None else low, "to": at + 1024,
                   "by": by, "open": open_, "over": over}}


def _u(requests: dict | None = None, *lanes: dict, next_seq: int | None = None, **x) -> dict:
    ls = {n: l for d in lanes for n, l in d.items()}
    u = {**_user(requests or {}, ls), **x}
    u["next_seq"] = next_seq if next_seq is not None else max([l["to"] for l in ls.values()], default=0)
    return u


def _in(op: str, by: str = "alice", lane: str = LANE, **x) -> dict:
    return {"op": op, "lane": lane, "by": by, **x}


def _scopes(**users: list[str]):
    """An Allow granting each user exactly the ``session:`` scopes named."""
    return lambda p, a: a in [f"session:{x}" for x in users.get(p, [])]


ALICE = ["task", "respond", "stop", "close", "end", "delegate", "release", "reserve", "lane_close"]


# rule 1, [counter]

def test_rule1_a_lane_granted_by_its_reserve_passes():
    h = [_u({}, _ln()), _u({}, _ln(), _ln(WORK2, 1024))]
    assert _ingress(*h, taken={1: [_in("reserve", lane=WORK2, at=1024)]}) == []


def test_rule1_a_lane_granted_without_a_reserve_is_found():
    assert _finds("counter", _ingress(_u({}, _ln()), _u({}, _ln(), _ln(WORK2, 1024))))


def test_rule1_next_seq_falling_is_found():
    assert _finds("counter", _ingress(_u({}, _ln(), next_seq=2048), _u({}, _ln(), next_seq=1024)))


def test_rule1_a_lane_of_the_wrong_size_is_found():
    short = _ln(WORK2, 1024)
    short[WORK2]["to"] = 2000
    assert _finds("counter", _ingress(_u({}, _ln()), _u({}, _ln(), short, next_seq=2000),
                                      taken={1: [_in("reserve", lane=WORK2, at=1024)]}))


def test_rule1_r0_two_reserves_with_one_at_grant_only_the_first():
    """R0: the first reserve moves ``next_seq``; the second, with the same ``at``, is stale."""
    h = [_u({}, _ln()), _u({}, _ln(), _ln(WORK2, 1024), _ln(BOBS, 2048))]
    assert _finds("counter", _ingress(*h, taken={1: [_in("reserve", lane=WORK2, at=1024), _in("reserve", lane=BOBS, at=1024)]}))


def test_rule1_r0_two_chained_reserves_are_both_granted():
    h = [_u({}, _ln()), _u({}, _ln(), _ln(WORK2, 1024), _ln(BOBS, 2048))]
    assert _ingress(*h, taken={1: [_in("reserve", lane=WORK2, at=1024), _in("reserve", lane=BOBS, at=2048)]}) == []


def test_rule1_a_control_lane_for_a_work_reserve_is_found():
    h = [_u({}, _ln()), _u({}, _ln(), _ln(CTRL, 1024, kind="control"))]
    assert _finds("counter", _ingress(*h, taken={1: [_in("reserve", lane=CTRL, at=1024)]}))
    assert _ingress(*h, taken={1: [_in("reserve", lane=CTRL, at=1024, kind="control")]}) == []


# rule 2, [lane]

def test_rule2_a_lane_changing_owner_is_found():
    assert _finds("lane", _ingress(_u({}, _ln()), _u({}, _ln(owner="bob"))))
    assert _ingress(_u({}, _ln()), _u({}, _ln())) == []


def test_rule2_low_falling_is_found():
    assert _finds("lane", _ingress(_u({}, _ln(low=5, by="alice")), _u({}, _ln(low=3, by="alice"))))


def test_rule2_a_closed_lane_opened_again_is_found():
    assert _finds("lane", _ingress(_u({}, _ln(open_=False)), _u({}, _ln())))


def test_rule2_over_on_an_unfinished_lane_is_found():
    assert _finds("lane", _ingress(_u({}, _ln()), _u({}, _ln(over=True))))


# rule 3, [release]

def test_rule3_low_raised_past_the_release_taken_is_found():
    h = [_u(SETTLED, _ln()), _u({}, _ln(low=2, by="alice"))]
    assert _finds("release", _ingress(*h, taken={1: [_in("release", below=1)]}))
    assert _ingress(*h, taken={1: [_in("release", below=2)]}) == []


def test_rule3_r0_a_release_in_the_commit_of_the_request_it_covers_is_found():
    """R0: the entry is not ``done`` in the commit's view, so the release is refused."""
    h = [_u({}, _ln()), _u({}, _ln(low=1, by="alice"))]
    assert _finds("release", _ingress(*h, taken={1: [_in("task", seq=0), _in("release", below=1)]}))


def test_rule3_a_release_in_the_commit_after_its_request_passes():
    h = [_u({}, _ln()), _u({"0": _r(0)}, _ln()), _u({}, _ln(low=1, by="alice"))]
    assert _ingress(*h, taken={1: [_in("task", seq=0)], 2: [_in("release", below=1)]}) == []


def test_rule3_a_release_by_a_delegate_on_anothers_lane_is_found():
    """R7: bob holds a ``release`` delegation, but the lane is alice's."""
    allow = _scopes(alice=ALICE, bob=["release"])
    h = [_u(SETTLED, _ln(), delegations=[["bob", ["release"]]]), _u({}, _ln(low=2, by="bob"), delegations=[["bob", ["release"]]])]
    assert _finds("release", _ingress(*h, taken={1: [_in("release", by="bob", below=2)]}, allow=allow))
    h2 = [_u(SETTLED, _ln(), delegations=[["bob", ["release"]]]), _u({}, _ln(low=2, by="alice"), delegations=[["bob", ["release"]]])]
    assert _ingress(*h2, taken={1: [_in("release", below=2)]}, allow=allow) == []


def test_rule3_two_releases_of_one_lane_by_owner_and_principal_pass():
    allow = _scopes(alice=ALICE, bob=["reserve", "task", "release"])
    d = [["bob", ["reserve", "task", "release"]]]
    before = _u({"1024": _r(1024, by="bob"), "1025": _r(1025, by="bob")}, _ln(), _ln(BOBS, 1024, owner="bob"), delegations=d)
    after = _u({}, _ln(), _ln(BOBS, 1024, low=1026, by="alice", owner="bob"), delegations=d)
    rel = [_in("release", by="bob", lane=BOBS, below=1025), _in("release", lane=BOBS, below=1026)]
    assert _ingress(before, after, taken={1: rel}) == []
    wrong = _u({}, _ln(), _ln(BOBS, 1024, low=1026, by="bob", owner="bob"), delegations=d)
    assert _finds("release", _ingress(before, wrong, taken={1: rel}))


# rule 4, [lane-close]

def test_rule4_a_lane_fenced_by_a_conversation_close_is_found():
    """``close {conversation}`` is a numbered control request: it fences no lane."""
    allow = _scopes(alice=ALICE)
    before = _u({}, _ln(), _ln(CTRL, 1024, kind="control"))
    close = _in("close", lane=CTRL, seq=1024, conversation="c1")
    entry = {"1024": _r(1024, op="close", conversation="c1")}
    assert _finds("lane-close", _ingress(before, _u(entry, _ln(open_=False), _ln(CTRL, 1024, kind="control")),
                                         taken={1: [close]}, allow=allow))
    assert _ingress(before, _u(entry, _ln(), _ln(CTRL, 1024, kind="control")), taken={1: [close]}, allow=allow) == []


def test_rule4_a_lane_close_fences_the_lane():
    h = [_u({}, _ln()), _u({}, _ln(open_=False))]
    assert _ingress(*h, taken={1: [_in("lane_close")]}) == []
    assert _finds("lane-close", _ingress(*h, taken={1: [_in("lane_close", by="mallory")]}))


# rule 5, [reserve] (R7, R9)

def test_rule5_a_lane_granted_to_someone_without_the_reserve_delegation_is_found():
    allow = _scopes(alice=ALICE, bob=["reserve", "task"])
    h = [_u({}, _ln(), delegations=[["bob", ["task"]]]), _u({}, _ln(), _ln(BOBS, 1024, owner="bob"), delegations=[["bob", ["task"]]])]
    assert _finds("reserve", _ingress(*h, taken={1: [_in("reserve", by="bob", lane=BOBS, at=1024)]}, allow=allow))
    d = [["bob", ["task", "reserve"]]]
    h2 = [_u({}, _ln(), delegations=d), _u({}, _ln(), _ln(BOBS, 1024, owner="bob"), delegations=d)]
    assert _ingress(*h2, taken={1: [_in("reserve", by="bob", lane=BOBS, at=1024)]}, allow=allow) == []


def test_rule5_r0_a_delegation_authorizes_nothing_in_the_commit_that_adds_it():
    """R8 under R0: authorization reads the earlier state's delegations."""
    allow = _scopes(alice=ALICE, bob=["reserve", "task"])
    d = [["bob", ["task", "reserve"]]]
    dele = _r(0, op="delegate")
    h = [_u({}, _ln()), _u({"0": dele}, _ln(), _ln(BOBS, 1024, owner="bob"), delegations=d)]
    taken = {1: [_in("delegate", seq=0), _in("reserve", by="bob", lane=BOBS, at=1024)]}
    assert _finds("reserve", _ingress(*h, taken=taken, allow=allow))
    later = [_u({}, _ln()), _u({"0": dele}, _ln(), delegations=d), _u({"0": dele}, _ln(), _ln(BOBS, 1024, owner="bob"), delegations=d)]
    assert _ingress(*later, taken={1: [_in("delegate", seq=0)], 2: [_in("reserve", by="bob", lane=BOBS, at=1024)]}, allow=allow) == []


LIMITS = {"entries": 4, "entries_headroom": 1}


def test_rule5_work_past_its_headroom_is_found():
    """R9: work stops ``entries_headroom`` below the session's entry limit."""
    three = {str(q): _r(q) for q in range(3)}
    assert _finds("reserve", _ingress(_u(three, _ln()), _u({**three, "3": _r(3, "accepted")}, _ln()),
                                      taken={1: [_in("task", seq=3)]}, limits=LIMITS))
    two = {str(q): _r(q) for q in range(2)}
    assert _ingress(_u(two, _ln()), _u({**two, "2": _r(2, "accepted")}, _ln()), taken={1: [_in("task", seq=2)]}, limits=LIMITS) == []


def test_rule5_control_uses_the_headroom_but_not_past_the_session_limit():
    three = {str(q): _r(q) for q in range(3)}
    four = {**three, "1024": _r(1024, op="respond")}
    lanes = (_ln(), _ln(CTRL, 1024, kind="control"))
    respond = lambda q: _in("respond", lane=CTRL, seq=q)  # noqa: E731
    assert _ingress(_u(three, *lanes), _u(four, *lanes), taken={1: [respond(1024)]}, limits=LIMITS) == []
    assert _finds("reserve", _ingress(_u(four, *lanes), _u({**four, "1025": _r(1025, op="respond")}, *lanes),
                                      taken={1: [respond(1025)]}, limits=LIMITS))


def test_rule5_end_at_the_limit_passes():
    four = {**{str(q): _r(q) for q in range(3)}, "1024": _r(1024, op="respond")}
    lanes = (_ln(), _ln(CTRL, 1024, kind="control"))
    allow = _scopes(alice=ALICE)
    assert _ingress(_u(four, *lanes), _u({**four, "1025": _r(1025, "accepted", op="end")}, *lanes),
                    taken={1: [_in("end", lane=CTRL, seq=1025)]}, limits=LIMITS, allow=allow) == []


def test_rule5_a_release_refused_at_the_limit_is_found():
    """R9: a release is never refused for a limit; an admissible one must be applied."""
    four = {str(q): _r(q) for q in range(4)}
    assert _finds("reserve", _ingress(_u(four, _ln()), _u(four, _ln()), taken={1: [_in("release", below=2)]}, limits=LIMITS))
    assert _ingress(_u(four, _ln()), _u({"2": four["2"], "3": four["3"]}, _ln(low=2, by="alice")),
                    taken={1: [_in("release", below=2)]}, limits=LIMITS) == []


def test_rule5_a_lane_close_refused_is_found():
    assert _finds("reserve", _ingress(_u({}, _ln()), _u({}, _ln()), taken={1: [_in("lane_close")]}))


def test_rule5_a_control_request_refused_with_room_is_found():
    lanes = (_ln(), _ln(CTRL, 1024, kind="control"))
    assert _finds("reserve", _ingress(_u({}, *lanes), _u({}, *lanes), taken={1: [_in("respond", lane=CTRL, seq=1024)]}))


def test_rule5_work_after_end_is_found_and_respond_after_end_passes():
    allow = _scopes(alice=ALICE)
    lanes = (_ln(), _ln(CTRL, 1024, kind="control"))
    ended = {"1024": _r(1024, "accepted", op="end")}
    assert _finds("reserve", _ingress(_u(ended, *lanes), _u({**ended, "0": _r(0, "accepted")}, *lanes),
                                      taken={1: [_in("task", seq=0)]}, allow=allow))
    assert _ingress(_u(ended, *lanes), _u({**ended, "1025": _r(1025, op="respond")}, *lanes),
                    taken={1: [_in("respond", lane=CTRL, seq=1025)]}, allow=allow) == []


def test_rule5_a_second_end_under_another_seq_is_found():
    allow = _scopes(alice=ALICE)
    lanes = (_ln(), _ln(CTRL, 1024, kind="control"))
    ended = {"1024": _r(1024, "accepted", op="end")}
    assert _finds("reserve", _ingress(_u(ended, *lanes), _u({**ended, "1025": _r(1025, "accepted", op="end")}, *lanes),
                                      taken={1: [_in("end", lane=CTRL, seq=1025)]}, allow=allow))


def test_rule5_a_second_open_control_lane_is_found():
    one = (_ln(), _ln(CTRL, 1024, kind="control"))
    h = [_u({}, *one), _u({}, *one, _ln(WORK2, 2048, kind="control"))]
    assert _finds("reserve", _ingress(*h, taken={1: [_in("reserve", lane=WORK2, at=2048, kind="control")]}))
    closed = (_ln(), _ln(CTRL, 1024, kind="control", open_=False))
    h2 = [_u({}, *closed), _u({}, *closed, _ln(WORK2, 2048, kind="control"))]
    assert _ingress(*h2, taken={1: [_in("reserve", lane=WORK2, at=2048, kind="control")]}) == []


# rule 6, [lane-removed]

def test_rule6_a_lane_dropped_unfinished_or_unmarked_is_found():
    assert _finds("lane-removed", _ingress(_u({}, _ln(), _ln(WORK2, 1024)), _u({}, _ln(WORK2, 1024))))
    done = _ln(low=1024, by="alice")
    assert _finds("lane-removed", _ingress(_u({}, done, _ln(WORK2, 1024)), _u({}, _ln(WORK2, 1024))))
    over = _ln(low=1024, by="alice", over=True)
    assert _ingress(_u({}, over, _ln(WORK2, 1024)), _u({}, _ln(WORK2, 1024))) == []


# rule 7, [placement]

def test_rule7_r0_a_request_in_the_commit_granting_its_lane_is_found():
    h = [_u({}, _ln()), _u({"1024": _r(1024, "accepted")}, _ln(), _ln(WORK2, 1024))]
    assert _finds("placement", _ingress(*h, taken={1: [_in("reserve", lane=WORK2, at=1024), _in("task", lane=WORK2, seq=1024)]}))
    later = [_u({}, _ln()), _u({}, _ln(), _ln(WORK2, 1024)), _u({"1024": _r(1024, "accepted")}, _ln(), _ln(WORK2, 1024))]
    assert _ingress(*later, taken={1: [_in("reserve", lane=WORK2, at=1024)], 2: [_in("task", lane=WORK2, seq=1024)]}) == []


def test_rule7_a_control_lane_holds_only_control_requests():
    lanes = (_ln(), _ln(CTRL, 1024, kind="control"))
    assert _finds("placement", _ingress(_u({}, *lanes), _u({"1024": _r(1024, "accepted")}, *lanes),
                                        taken={1: [_in("task", lane=CTRL, seq=1024)]}))
    assert _ingress(_u({}, *lanes), _u({"1024": _r(1024, op="respond")}, *lanes),
                    taken={1: [_in("respond", lane=CTRL, seq=1024)]}) == []


def test_rule7_r0_lane_close_before_a_request_refuses_it_and_after_takes_it():
    acc = {"0": _r(0, "accepted")}
    h = [_u({}, _ln()), _u(acc, _ln(open_=False))]
    assert _finds("placement", _ingress(*h, taken={1: [_in("lane_close"), _in("task", seq=0)]}))
    assert _ingress(*h, taken={1: [_in("task", seq=0), _in("lane_close")]}) == []


def test_rule7_an_entry_with_no_request_taken_is_found():
    assert _finds("placement", _ingress(_u({}, _ln()), _u({"0": _r(0, "accepted")}, _ln())))


def test_rule7_an_entry_in_anothers_lane_is_found():
    d = [["bob", ["task", "reserve"]]]
    lanes = (_ln(), _ln(BOBS, 1024, owner="bob"))
    allow = _scopes(alice=ALICE, bob=["task", "reserve"])
    assert _finds("placement", _ingress(_u({}, *lanes, delegations=d), _u({"1024": _r(1024, "accepted")}, *lanes, delegations=d),
                                        taken={1: [_in("task", lane=BOBS, seq=1024)]}, allow=allow))
    assert _ingress(_u({}, *lanes, delegations=d), _u({"1024": _r(1024, "accepted", by="bob")}, *lanes, delegations=d),
                    taken={1: [_in("task", by="bob", lane=BOBS, seq=1024)]}, allow=allow) == []


# rule 8, [entry-removed]

def test_rule8_an_entry_named_by_a_call_is_not_released():
    before = _u(SETTLED, _ln(), calls=[{"key": 0, "request": 1, "req": {"op": "task"}}])
    assert _finds("entry-removed", _ingress(before, _u({}, _ln(low=2, by="alice"), calls=before["calls"]), taken=_released(2)))


# rule 9, [results]

def test_rule9_a_changed_result_is_found():
    assert _finds("results", _ingress(_u({"0": _r(0)}, _ln()), _u({"0": {**_r(0), "out": {"ok": {"x": 1}}}}, _ln())))
    assert _ingress(_u({"0": _r(0)}, _ln()), _u({"0": _r(0)}, _ln())) == []


# rule 10, [existing]

def test_rule10_a_request_of_someone_neither_principal_nor_delegated_is_found():
    lanes = (_ln(), _ln(BOBS, 1024, owner="bob"))
    allow = _scopes(alice=ALICE, bob=["task"])
    req = {1: [_in("task", by="bob", lane=BOBS, seq=1024)]}
    after = lambda d: _u({"1024": _r(1024, "accepted", by="bob")}, *lanes, delegations=d)  # noqa: E731
    assert _finds("existing", _ingress(_u({}, *lanes), after([]), taken=req, allow=allow))
    d = [["bob", ["task"]]]
    assert _ingress(_u({}, *lanes, delegations=d), after(d), taken=req, allow=allow) == []


def test_rule10_a_delegation_without_the_principals_request_is_found():
    assert _finds("existing", _ingress(_u({}, _ln()), _u({}, _ln(), delegations=[["bob", ["task"]]])))
