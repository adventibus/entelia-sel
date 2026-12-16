"""Regression tests (directive F.7, G3 SEL-01 and SEL-02), against Formal 0.1.2 at
``entelia-formal`` ``6ff47db`` (contract table: ``docs/plans/contract-table.md``). The SEL-02 tests
follow ``docs/spec/proposals/request-identity.md`` revision 2: lanes reserved by ``reserve``, requests
``{lane, seq}``, releases ``{lane, below}`` recorded in the lane (``low``, ``by``).

Each defect is tested twice, independently: once on the implementation (the program alone, through
``translate``), once on its conformance checker (a hand-made history with the forbidden transition).
A checker test never uses the implementation to build its history, so a misreading shared by both
(the T0 case: ``intent → ABSENT`` allowed by the Tool and by ``tool_records``) fails both.

Tests of a defect that is still present are ``xfail(strict=True)`` (``SEL01``, ``SEL02``, ``ACK``);
tests of a feature the construction adds are marked ``LANES`` and are not counted as defect tests: they must fail today, and they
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
from entelia_session.session import SessionState, UserSession
from entelia_std import authz, runtime
from entelia_std import protocol as P

from test_core_construction import calls, written

SEL01 = pytest.mark.xfail(strict=True, reason="SEL-01: T0 lets a release remove an unsettled intent/uncertain entry")
SEL02 = pytest.mark.xfail(strict=True, reason="SEL-02: request identity is the key, not (session, seq)")
LANES = pytest.mark.xfail(strict=True, reason="construction, not a defect: lanes are not built (request-identity.md rev. 2)")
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

@SEL01
def test_a_release_keeps_an_intent_entry():
    """Formal T0 (``306f678`` spec/sel.md SEL4): "an entry intent(q) is kept or becomes done(q,r) for
    the same q, and is never removed: neither a release nor a close ends the responsibility for an
    unsettled invocation"."""
    s, _ = settle_tool(UserInteraction(), asked(), a=P.Release(2).payload())
    assert [(e["key"], e["st"]) for e in s.record] == [(1, "intent")]


@SEL01
def test_a_release_keeps_an_uncertain_entry():
    """``uncertain`` is SEL's record of an intent whose invocation may or may not have happened
    (T3): unresolved under T0, not a settled result, so a release does not remove it."""
    s = asked()
    s.record = [{**s.record[0], "st": "uncertain", "out": P.UNCERTAIN}]
    s, _ = settle_tool(UserInteraction(), s, a=P.Release(2).payload())
    assert [(e["key"], e["st"]) for e in s.record] == [(1, "uncertain")]


@SEL01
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


@SEL01
def test_the_checker_finds_an_intent_removed_by_a_release():
    assert any("removed" in v for v in checks.tool_records(_release_history("intent")))


@SEL01
def test_the_checker_finds_an_uncertain_entry_removed_by_a_release():
    assert any("removed" in v for v in checks.tool_records(_release_history("uncertain")))


def test_the_checker_accepts_a_done_entry_removed_by_a_release():
    """Guard: the checker must not reject the allowed removal."""
    assert checks.tool_records(_release_history("done")) == []


# ---- SEL-02, implementation: (session, seq) is the one request identity -------------------------
# Every setup reserves its lane by an input (``reserve``), never by building ``lanes`` into the state,
# and asserts on entries. A defect test fails today because of its defect, whatever lanes do.

LANE, OTHER = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"


@pytest.fixture
def worker(tmp_path):
    (tmp_path / "key").write_text("k")
    ops = ["session:task", "session:respond", "session:release", "session:reserve"]
    runtime.configure({"assertion_key_file": str(tmp_path / "key"),
                       "policy": {"allow": {"alice": ops, "bob": ops}}})
    yield
    runtime.configure({})


def req(op: str, key: str | None = None, who: str = "alice", **x) -> bytes:
    return json.dumps({"op": op, **({"key": key} if key else {}), **x,
                       "assertion": authz.identity().mint(who, "session.cccccccc")}).encode()


def reserve(lane: str = LANE, who: str = "alice") -> bytes:
    return req("reserve", who=who, lane=lane)


def ask(seq: int | None, key: str = "k", lane: str = LANE, who: str = "alice", op: str = "task", **x) -> bytes:
    """A request in ``lane``; with ``seq=None`` an unsequenced one. A ``task`` says "hi" unless told."""
    body = {"lane": lane, **({"seq": seq} if seq is not None else {}), **x}
    if op == "task":
        body.setdefault("text", "hi")
    return req(op, key, who, **body)


def release(below: int, lane: str = LANE, who: str = "alice") -> bytes:
    return req("release", who=who, lane=lane, below=below)


def session() -> SessionState:
    return SessionState(principal="alice", session="cccccccc", alias="session.cccccccc")


def by_seq(s: SessionState, seq: int) -> list[dict]:
    """The entries for ``seq``, in either representation: today's (by key, with a ``seq`` field) or
    revision 2's (keyed by the decimal form of ``seq``)."""
    return [r for k, r in s.requests.items() if r.get("seq") == seq or ("seq" not in r and k == str(seq))]


def lane_of(s: SessionState, lane: str = LANE) -> dict:
    return (getattr(s, "lanes", None) or {}).get(lane) or {}


@SEL02
def test_the_user_executor_refuses_an_unsequenced_request(worker):
    """Approved 2026-12-16 (R6): unsequenced requests are refused at the User executor too (and at
    the gateway): they could never be retired, so they would grow the record without limit."""
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(None, "k1")])
    assert s.requests == {}


@SEL02
def test_one_seq_is_one_request_whatever_key_it_carries(worker):
    """R1, R3: the identity is (session, seq); a ``key`` is a label. The same seq with an equal
    request is a retry and makes no second entry."""
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(3, "a"), ask(3, "b")])
    assert len(by_seq(s, 3)) == 1


@SEL02
def test_one_seq_with_other_content_is_a_conflict_whatever_key_it_carries(worker):
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(3, "a", text="hi"), ask(3, "b", text="bye")])
    entries = by_seq(s, 3)
    assert len(entries) == 1 and entries[0]["text"] == "hi" and s.conflicts


@SEL02
def test_a_hundred_clients_retrying_one_request_make_one_entry(worker):
    """Concurrent retries of one request by many clients of the session, all read in one commit."""
    s, _ = settle_user(UserSession(), session(), [reserve(), *(ask(5, f"c{i}") for i in range(100))])
    assert len(s.requests) == 1 and len(by_seq(s, 5)) == 1


@SEL02
def test_the_same_key_on_two_numbers_is_two_requests(worker):
    """R1: a key is no identity, so two numbers are two requests even under one key (today the second
    is taken for a conflict of the first and is never run)."""
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(1, "k", text="a"), ask(2, "k", text="b")])
    assert len(by_seq(s, 1)) == 1 and len(by_seq(s, 2)) == 1 and not s.conflicts


@ACK
def test_a_release_is_recorded_as_the_acknowledgement_of_who_released(worker):
    """Formal I0 (``6ff47db`` SEL7.3): "a key becomes retired only in a commit that records an
    acknowledgement input not recorded in its view … authorized for the principal". R4: the lane
    records it (``low``, ``by``); the release makes no entry."""
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(0, "k0", op="respond", prompt="p"),
                                                 ask(1, "k1", op="respond", prompt="p")])
    s, _ = settle_user(UserSession(), s, [release(2)])
    assert by_seq(s, 0) == [] and by_seq(s, 1) == []
    lane = lane_of(s)
    assert lane.get("low") == 2 and lane.get("by") == "alice"


def test_a_release_by_someone_else_retires_nothing(worker):
    """Guard (R4): bob owns no lane of alice's and is not the principal."""
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(0, "k0", op="respond", prompt="p")])
    s, _ = settle_user(UserSession(), s, [release(1, who="bob")])
    assert len(by_seq(s, 0)) == 1


def test_a_retired_request_is_never_admitted_again(worker):
    """Guard (I0: a retired key takes no new entry): after the release, its seq is refused under any
    key, and nothing is recorded."""
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(0, "k0", op="respond", prompt="p"),
                                                 ask(1, "k1", op="respond", prompt="p")])
    s, _ = settle_user(UserSession(), s, [release(2)])
    s, _ = settle_user(UserSession(), s, [ask(0, "k0", op="respond", prompt="p"), ask(1, "fresh", text="x")])
    assert by_seq(s, 0) == [] and by_seq(s, 1) == []


@LANES
def test_a_repeated_reserve_returns_the_same_lane_and_another_users_id_is_refused(worker):
    s, _ = settle_user(UserSession(), session(), [reserve(), reserve(), reserve(who="bob")])
    assert lane_of(s).get("owner") == "alice" and lane_of(s).get("to", 0) - lane_of(s).get("from", 0) == 1024
    assert len(s.lanes) == 1


@LANES
def test_a_number_outside_the_requesters_lane_is_refused(worker):
    s, _ = settle_user(UserSession(), session(), [reserve(), reserve(OTHER, who="bob"),
                                                 ask(5000, "far"), ask(1024, "bobs", who="alice")])
    assert by_seq(s, 5000) == [] and by_seq(s, 1024) == [] and lane_of(s, OTHER).get("from") == 1024


@LANES
def test_one_lanes_release_leaves_the_same_users_other_lane_alone(worker):
    s, _ = settle_user(UserSession(), session(), [reserve(), reserve(OTHER), ask(0, "a", op="respond", prompt="p"),
                                                 ask(1024, "b", lane=OTHER, op="respond", prompt="p")])
    s, _ = settle_user(UserSession(), s, [release(1024)])
    assert by_seq(s, 0) == [] and len(by_seq(s, 1024)) == 1 and lane_of(s, OTHER).get("low") == 1024


@LANES
def test_a_release_past_the_lane_or_over_an_unsettled_entry_changes_nothing(worker):
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(0, "t", text="work")])  # accepted, not done
    s, _ = settle_user(UserSession(), s, [release(1), release(2000)])
    assert len(by_seq(s, 0)) == 1 and lane_of(s).get("low") == 0


# ---- SEL-02, gateway ---------------------------------------------------------------------------

def _gateway(submitted: list, lanes: dict | None = None):
    from entelia_session import gateway as gw
    g = object.__new__(gw.Gateway)
    g.session_state = lambda sid, principal: ({"generation": 0}, {"principal": "alice", "requests": {}, "conflicts": [],
                                                                  "delegations": [], "lanes": lanes or {}, "next_seq": 1024})
    g.allowed = lambda principal, op: True
    g.policy = type("Policy", (), {"allow": staticmethod(lambda p, a: True)})()
    g.identity = type("Identity", (), {"mint": staticmethod(lambda p, a, **k: "assertion")})()
    g.submit = lambda alias, body: (submitted.append(body), 202)[1]
    return g


ALICES = {LANE: {"owner": "alice", "from": 0, "low": 4, "to": 1024}}


@SEL02
def test_the_gateway_refuses_an_unsequenced_request():
    submitted: list = []
    status, _ = _gateway(submitted, ALICES).post_request("alice", "cccccccc",
                                                         {"op": "task", "key": "k1", "lane": LANE, "generation": 0, "text": "hi"})
    assert status == 400 and submitted == []


@LANES
def test_the_gateway_refuses_a_released_seq_and_a_stale_generation():
    submitted: list = []
    g = _gateway(submitted, ALICES)
    status, _ = g.post_request("alice", "cccccccc", {"op": "task", "lane": LANE, "seq": 3, "generation": 0, "text": "hi"})
    assert status == 409 and submitted == []
    status, body = g.post_request("alice", "cccccccc", {"op": "task", "lane": LANE, "seq": 5, "generation": 7, "text": "hi"})
    assert status == 409 and body.get("error") == "generation_changed" and submitted == []


# ---- SEL-02, checker: ingress finds identity and grounding violations ---------------------------
# Hand-made revision-2 states. They keep today's ``watermark`` beside the lanes, so that today's
# checker, which reads only the watermark, accepts what it should not: each defect test isolates one
# rule of request-identity.md §7 that the checker does not have.

def _user(requests: dict, lanes: dict, watermark: int = 0) -> dict:
    return {"principal": "alice", "alias": "session.a", "requests": requests, "r": None, "scoped": {}, "children": {},
            "target": {"type": "std.agent"}, "delegations": [], "calls": [], "watermark": watermark,
            "lanes": lanes, "next_seq": 1024}


def _lane(low: int = 0, by: str | None = None, owner: str = "alice") -> dict:
    return {LANE: {"owner": owner, "from": 0, "low": low, "to": 1024, "by": by, "over": False}}


def _allow(p, a):
    return a in {"alice": ["session:task", "session:respond", "session:release", "session:reserve"]}.get(p, [])


def _r(seq: int | None, status: str = "done", op: str = "task", by: str = "alice", **x) -> dict:
    return {"digest": f"d{seq}", "status": status, "out": {"ok": {}} if status == "done" else None, "by": by, "op": op,
            **({"seq": seq} if seq is not None else {}), **x}


def _ingress(*states: dict) -> list[str]:
    return checks.ingress([_snap({"u": ("std.session", s)}) for s in states], _allow)


SETTLED = {"0": _r(0), "1": _r(1)}


@ACK
def test_the_checker_finds_a_retirement_without_a_recorded_acknowledgement():
    """§7 rule 6: entries go only when their lane's ``low`` rose past them. Here the lane is unchanged
    (no acknowledgement recorded), only the old watermark rose."""
    assert _ingress(_user(SETTLED, _lane()), _user({}, _lane(), watermark=2))


@ACK
def test_the_checker_finds_a_release_recorded_for_someone_not_allowed_to_release():
    """§7 rule 2: a raised ``low`` names who released; mallory is neither the owner nor the principal."""
    assert _ingress(_user(SETTLED, _lane()), _user({}, _lane(2, "mallory"), watermark=2))


def test_the_checker_accepts_a_retirement_grounded_in_the_owners_release():
    """Guard: the valid history passes today and must pass after the fix."""
    assert _ingress(_user(SETTLED, _lane()), _user({}, _lane(2, "alice"), watermark=2)) == []


@SEL02
def test_the_checker_finds_an_entry_outside_every_lane():
    """§7 rule 5: every seq lies in [low, to) of a lane whose owner made the request."""
    assert _ingress(_user({}, _lane()), _user({"2000": _r(2000, status="accepted")}, _lane()))


@SEL02
def test_the_checker_finds_an_unsequenced_entry():
    assert _ingress(_user({}, _lane()), _user({"k": _r(None, status="accepted")}, _lane()))


def test_the_checker_finds_a_retired_seq_admitted_again_later():
    """Guard: the readmission is found even several commits after the retirement, under a new key."""
    h = [_user({"0": _r(0)}, _lane()), _user({}, _lane(1, "alice"), watermark=1), _user({}, _lane(1, "alice"), watermark=1),
         _user({"again": _r(0, status="accepted")}, _lane(1, "alice"), watermark=1)]
    assert _ingress(*h)
