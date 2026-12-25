"""Construction acceptance for request identity (request-identity.md revision 5, §8): lanes, R0–R10
and the gateway, on the program alone. The checkers' side is in ``test_contract_regressions.py``,
and the defects it replaced are pinned in ``test_baseline_regressions.py``.

Fixtures follow §8: lanes are granted in a commit of their own before they are used (R0); approvals
go through a control lane (R9); Allow grants each principal exactly the scopes its case needs, so a
refusal a test expects comes from the rule under test, not from a missing scope."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from entelia_session.lanes import Lane
from entelia_session.state import Delegation, Phase, Request, SessionState, Stage
from entelia_session.user import UserSession
from entelia_std import authz, runtime

from translated import settle_user


LANE, OTHER, CTRL = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210", "c" * 32
WORK = ["session:task", "session:reserve", "session:release", "session:lane_close"]
CONTROL = ["session:respond", "session:stop", "session:close", "session:end"]
DELEGATING = ["session:delegate", "delegate-to:bob"]


@pytest.fixture
def worker(tmp_path):
    """alice is the principal; bob, a user of the same deployment, is allowed the same actions. He
    acts in alice's session only through a delegation she grants in an earlier commit (R7, R8), so a
    refusal of a delegated bob's input comes from ownership (R4, R10), not from authorization."""
    (tmp_path / "key").write_text("k")
    runtime.configure({"assertion_key_file": str(tmp_path / "key"),
                       "policy": {"allow": {"alice": WORK + CONTROL + DELEGATING, "bob": WORK + CONTROL}}})
    yield
    runtime.configure({})


def req(op: str, key: str | None = None, who: str = "alice", **x) -> bytes:
    return json.dumps({"op": op, **({"key": key} if key else {}), **x,
                       "assertion": authz.identity().mint(who, "session.cccccccc")}).encode()


def reserve(lane: str = LANE, who: str = "alice", at: int = 0, kind: str = "work") -> bytes:
    """R2: ``at`` is the ``next_seq`` the client last read."""
    return req("reserve", who=who, lane=lane, at=at, kind=kind)


def lane_close(lane: str = LANE, who: str = "alice") -> bytes:
    return req("lane_close", who=who, lane=lane)


def ask(seq: int | None, key: str = "k", lane: str = LANE, who: str = "alice", op: str = "task", **x) -> bytes:
    """A request in ``lane``; with ``seq=None`` an unsequenced one. A ``task`` says "hi" unless told."""
    body = {"lane": lane, **({"seq": seq} if seq is not None else {}), **x}
    if op == "task":
        body.setdefault("text", "hi")
    return req(op, key, who, **body)


def answer(seq: int, key: str = "a", prompt: str = "p") -> bytes:
    """A control request that settles at once: the answer to a prompt that does not exist."""
    return ask(seq, key, lane=CTRL, op="respond", prompt=prompt)


def release(below: int, lane: str = LANE, who: str = "alice") -> bytes:
    return req("release", who=who, lane=lane, below=below)


def session() -> SessionState:
    return SessionState(principal="alice", session="cccccccc", alias="session.cccccccc")


def delegated(s: SessionState, seq: int = 0, scope=("reserve", "release", "lane_close", "task")) -> SessionState:
    """alice delegates ``scope`` to bob with request ``seq`` on her work lane; bob may use it from
    the next commit on (R8: a delegation authorizes nothing in the commit that adds it)."""
    s, _ = settle_user(UserSession(), s, [ask(seq, "d", op="delegate", to="bob", scope=list(scope))])
    return s


def with_lanes() -> SessionState:
    """alice's work lane ``[0, 1024)`` and control lane ``[1024, 2048)``, granted in one commit (R0:
    two chained reserves)."""
    s, _ = settle_user(UserSession(), session(), [reserve(), reserve(CTRL, at=1024, kind="control")])
    return s


def by_seq(s: SessionState, seq: int) -> list[dict]:
    """The entry for ``seq`` (keyed by its decimal form, R1), as a list: empty when there is none."""
    return [s.requests[str(seq)]] if str(seq) in s.requests else []


def lane_of(s: SessionState, lane: str = LANE) -> dict:
    """The lane as it is committed; ``{}``: there is none."""
    return s.lanes[lane].to_value() if lane in s.lanes else {}


def lanes(s: SessionState) -> dict:
    return s.lanes


def next_seq(s: SessionState) -> int:
    return s.next_seq


# ---- identity (R1, R3, R6) ---------------------------------------------------------------------

def test_the_user_executor_refuses_an_unsequenced_request(worker):
    """Approved 2026-12-16 (R6): unsequenced requests are refused at the User executor too (and at
    the gateway): they could never be retired, so they would grow the record without limit."""
    s, _ = settle_user(UserSession(), with_lanes(), [ask(None, "k1")])
    assert s.requests == {}


def test_one_seq_is_one_request_whatever_key_it_carries(worker):
    """R1, R3: the identity is (session, seq); a ``key`` is a label. The same seq with an equal
    request is a retry and makes no second entry."""
    s, _ = settle_user(UserSession(), with_lanes(), [ask(3, "a"), ask(3, "b")])
    assert len(by_seq(s, 3)) == 1


def test_one_seq_with_other_content_is_a_conflict_whatever_key_it_carries(worker):
    s, _ = settle_user(UserSession(), with_lanes(), [ask(3, "a", text="hi"), ask(3, "b", text="bye")])
    entries = by_seq(s, 3)
    assert len(entries) == 1 and entries[0].text == "hi" and s.conflicts


def test_a_hundred_clients_retrying_one_request_make_one_entry(worker):
    """Concurrent retries of one request by many clients of the session, all read in one commit."""
    s, _ = settle_user(UserSession(), with_lanes(), [ask(5, f"c{i}") for i in range(100)])
    assert len(s.requests) == 1 and len(by_seq(s, 5)) == 1


def test_the_same_key_on_two_numbers_is_two_requests(worker):
    """R1: a key is no identity, so two numbers are two requests even under one key."""
    s, _ = settle_user(UserSession(), with_lanes(), [ask(1, "k", text="a"), ask(2, "k", text="b")])
    assert len(by_seq(s, 1)) == 1 and len(by_seq(s, 2)) == 1 and not s.conflicts


# ---- release (R4, I0) --------------------------------------------------------------------------

def test_a_release_is_recorded_as_the_acknowledgement_of_who_released(worker):
    """Formal I0 (``v0.1.2`` SEL7.3): "a key becomes retired only in a commit that records an
    acknowledgement input not recorded in its view … authorized for the principal". R4: the lane
    records it (``low``, ``by``); the release makes no entry."""
    s, _ = settle_user(UserSession(), with_lanes(), [answer(1024, "a0"), answer(1025, "a1", prompt="q")])
    s, _ = settle_user(UserSession(), s, [release(1026, lane=CTRL)])
    assert by_seq(s, 1024) == [] and by_seq(s, 1025) == []
    lane = lane_of(s, CTRL)
    assert lane.get("low") == 1026 and lane.get("by") == "alice"


def test_a_release_by_someone_else_retires_nothing(worker):
    """Guard (R4, R7): bob, delegated the release scope, owns no lane of alice's and is not the
    principal."""
    s, _ = settle_user(UserSession(), delegated(with_lanes(), scope=("release",)), [answer(1024)])
    s, _ = settle_user(UserSession(), s, [release(1025, lane=CTRL, who="bob")])
    assert len(by_seq(s, 1024)) == 1


def test_a_retired_request_is_never_admitted_again(worker):
    """Guard (I0: a retired key takes no new entry): after the release, its seq is refused under any
    key, and nothing is recorded."""
    s, _ = settle_user(UserSession(), with_lanes(), [answer(1024, "a0"), answer(1025, "a1", prompt="q")])
    s, _ = settle_user(UserSession(), s, [release(1026, lane=CTRL)])
    s, _ = settle_user(UserSession(), s, [answer(1024, "a0"), answer(1025, "fresh", prompt="r")])
    assert by_seq(s, 1024) == [] and by_seq(s, 1025) == []


def test_one_lanes_release_leaves_the_same_users_other_lane_alone(worker):
    """alice answers on her control lane, closes it (one open control lane per owner, R9), reserves
    another and answers there; releasing the first lane removes only its entry."""
    s, _ = settle_user(UserSession(), with_lanes(), [answer(1024), lane_close(CTRL)])
    s, _ = settle_user(UserSession(), s, [reserve(OTHER, at=2048, kind="control")])
    s, _ = settle_user(UserSession(), s, [ask(2048, "b", lane=OTHER, op="respond", prompt="p")])
    s, _ = settle_user(UserSession(), s, [release(1025, lane=CTRL)])
    assert by_seq(s, 1024) == [] and len(by_seq(s, 2048)) == 1 and lane_of(s, OTHER).get("low") == 2048


def test_a_release_past_the_lane_or_over_an_unsettled_entry_changes_nothing(worker):
    s, _ = settle_user(UserSession(), with_lanes(), [ask(0, "t", text="work")])  # accepted, not done
    s, _ = settle_user(UserSession(), s, [release(1), release(2000)])
    assert len(by_seq(s, 0)) == 1 and lane_of(s).get("low") == 0


# ---- reserve (R2) ------------------------------------------------------------------------------

def test_a_repeated_reserve_returns_the_same_lane_and_another_users_id_is_refused(worker):
    s = delegated(settle_user(UserSession(), session(), [reserve()])[0])
    s, _ = settle_user(UserSession(), s, [reserve(), reserve(who="bob", at=1024)])
    assert lane_of(s).get("owner") == "alice" and lane_of(s).get("to", 0) - lane_of(s).get("start", 0) == 1024
    assert len(lanes(s)) == 1 and next_seq(s) == 1024


def test_a_number_outside_the_requesters_lane_is_refused(worker):
    s, _ = settle_user(UserSession(), delegated(with_lanes()), [reserve(OTHER, who="bob", at=2048)])
    s, _ = settle_user(UserSession(), s, [ask(5000, "far"), ask(2048, "bobs", who="alice")])
    assert by_seq(s, 5000) == [] and by_seq(s, 2048) == [] and lane_of(s, OTHER).get("start") == 2048


def test_a_stale_reserve_is_refused_and_a_delayed_one_after_its_lane_finished_makes_no_lane(worker):
    """R2: ``at`` fences a reserve. A second client that read ``next_seq = 0`` before the first lane
    was granted is refused; a reserve of the first lane arriving after that lane was released to
    ``to`` and dropped creates nothing."""
    s, _ = settle_user(UserSession(), session(), [reserve(), reserve(OTHER)])  # OTHER at 0: stale
    assert lane_of(s).get("start") == 0 and lane_of(s, OTHER) == {}
    s, _ = settle_user(UserSession(), s, [release(1024)])  # finished, then dropped by later commits
    s, _ = settle_user(UserSession(), s, [reserve()])  # delayed: at 0, but next_seq is 1024
    assert lane_of(s) == {} and s.requests == {}


# ---- one commit, several inputs (R0) -----------------------------------------------------------

def test_two_reserves_with_one_at_grant_one_lane_and_chained_ones_two(worker):
    s, _ = settle_user(UserSession(), session(), [reserve(), reserve(OTHER)])
    assert set(lanes(s)) == {LANE} and next_seq(s) == 1024
    s, _ = settle_user(UserSession(), session(), [reserve(), reserve(OTHER, at=1024)])
    assert (lane_of(s, OTHER).get("start"), next_seq(s)) == (1024, 2048)


def test_a_request_in_the_commit_that_grants_its_lane_is_refused(worker):
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(0, "early")])
    assert lane_of(s).get("start") == 0 and by_seq(s, 0) == []


def test_a_release_in_the_commit_of_the_request_it_covers_is_refused(worker):
    """R4 reads ``done`` in the view: an answer taken in this commit is not yet released."""
    s, _ = settle_user(UserSession(), with_lanes(), [answer(1024), release(1025, lane=CTRL)])
    assert len(by_seq(s, 1024)) == 1 and lane_of(s, CTRL).get("low") == 1024


def test_a_lane_close_and_a_request_in_one_commit_follow_their_order(worker):
    s, _ = settle_user(UserSession(), with_lanes(), [lane_close(), ask(0, "after")])
    assert lane_of(s).get("open") is False and by_seq(s, 0) == []
    s, _ = settle_user(UserSession(), with_lanes(), [ask(0, "before"), lane_close()])
    assert lane_of(s).get("open") is False and len(by_seq(s, 0)) == 1


# ---- lane close (R10) and names ----------------------------------------------------------------

def test_a_closed_lane_refuses_a_late_request_and_its_entries_still_settle(worker):
    """R10: ``lane_close`` fences a lost client's lane; nobody takes it over."""
    s, _ = settle_user(UserSession(), with_lanes(), [answer(1024)])
    s, _ = settle_user(UserSession(), s, [lane_close(CTRL), answer(1025, "late", prompt="q")])
    assert lane_of(s, CTRL).get("open") is False and by_seq(s, 1025) == [] and len(by_seq(s, 1024)) == 1
    s, _ = settle_user(UserSession(), s, [release(1025, lane=CTRL)])
    assert by_seq(s, 1024) == []


def test_lane_close_and_conversation_close_are_different_operations(worker):
    """R6 names: ``lane_close`` makes no entry and closes no conversation; ``close {conversation}`` is
    a numbered control request and fences no lane."""
    s, _ = settle_user(UserSession(), with_lanes(), [lane_close()])
    assert lane_of(s).get("open") is False and s.requests == {}
    s, _ = settle_user(UserSession(), with_lanes(), [ask(1024, "c", lane=CTRL, op="close", conversation="none")])
    assert lane_of(s, CTRL).get("open") is True and len(by_seq(s, 1024)) == 1


# ---- limits (R9): never blocking control or reclamation ----------------------------------------

def test_at_the_work_lane_limit_control_and_reclamation_still_go_through(worker):
    """R9: with alice's 16 open work lanes taken, a 17th is refused; her control lane still takes an
    answer and a Stop, and a work lane is still closed and released, each without any lane of its
    own. The entry accepted before the limit keeps its responsibility."""
    ids = [f"{k:032x}" for k in range(1, 17)]
    s, _ = settle_user(UserSession(), session(), [reserve(lid, at=1024 * k) for k, lid in enumerate(ids)])
    assert len(lanes(s)) == 16 and next_seq(s) == 16 * 1024
    s, _ = settle_user(UserSession(), s, [ask(0, "kept", lane=ids[0])])
    s, _ = settle_user(UserSession(), s, [reserve(LANE, at=next_seq(s)),
                                         reserve(CTRL, at=next_seq(s), kind="control")])
    assert lane_of(s) == {} and lane_of(s, CTRL).get("kind") == "control"
    base = lane_of(s, CTRL)["start"]
    s, _ = settle_user(UserSession(), s, [ask(base, "a", lane=CTRL, op="respond", prompt="p"),
                                         ask(base + 1, "s", lane=CTRL, op="stop", conversation="none"),
                                         lane_close(ids[1]), release(1024 * 2 + 10, lane=ids[2])])
    assert len(by_seq(s, base)) == 1 and len(by_seq(s, base + 1)) == 1
    # released part-way, so the lane is not finished and stays (R5 drops a lane released to its end)
    assert lane_of(s, ids[1]).get("open") is False and lane_of(s, ids[2]).get("low") == 1024 * 2 + 10
    assert len(by_seq(s, 0)) == 1, "the entry accepted before the limit is kept"


def test_two_control_requests_for_one_target_are_two_requests(worker):
    """R9: a second Stop of one conversation under a new seq is its own request, with its own entry
    and result; neither is answered as the other."""
    s, _ = settle_user(UserSession(), with_lanes(), [ask(1024, "s1", lane=CTRL, op="stop", conversation="c"),
                                                    ask(1025, "s2", lane=CTRL, op="stop", conversation="c")])
    first, second = by_seq(s, 1024), by_seq(s, 1025)
    assert len(first) == 1 and len(second) == 1 and first[0] is not second[0]
    assert first[0].key == "s1" and second[0].key == "s2"


def test_bob_acts_in_alices_session_only_through_her_delegation(worker):
    """R7: bob's reserve in alice's session is refused until she delegates it; after, it is granted."""
    s, _ = settle_user(UserSession(), with_lanes(), [reserve(OTHER, who="bob", at=2048)])
    assert lane_of(s, OTHER) == {}
    s, _ = settle_user(UserSession(), delegated(s), [reserve(OTHER, who="bob", at=2048)])
    assert lane_of(s, OTHER).get("owner") == "bob"


def test_control_counts_toward_the_session_limit_with_headroom_work_cannot_use(worker):
    """R9 with ``entries = 8``: work stops at 6, control requests (here to prompts that do not exist)
    count and stop at 8, ``end`` passes at the limit, and a release frees room for control again.
    Nothing accepted is removed by a refusal."""
    s = replace(with_lanes(), limits={"entries": 8, "control_headroom": 2})    # committed at its creation (session.md §9)
    s, _ = settle_user(UserSession(), s, [ask(n, f"t{n}", text="work") for n in range(7)])
    assert [n for n in range(7) if by_seq(s, n)] == list(range(6)), "work stops 2 below the limit"
    s, _ = settle_user(UserSession(), s, [answer(1024 + n, f"a{n}", prompt=f"none{n}") for n in range(3)])
    assert [n for n in range(3) if by_seq(s, 1024 + n)] == [0, 1], "control stops at the limit"
    s, _ = settle_user(UserSession(), s, [ask(1027, "e", lane=CTRL, op="end")])
    assert len(by_seq(s, 1027)) == 1 and s.phase is not Phase.OPEN, "end passes at the limit"
    s, _ = settle_user(UserSession(), s, [release(1026, lane=CTRL)])
    s, _ = settle_user(UserSession(), s, [answer(1028, "again", prompt="none3")])
    assert by_seq(s, 1024) == [] and len(by_seq(s, 1028)) == 1, "a release made room"
    assert all(len(by_seq(s, n)) == 1 for n in range(6)), "accepted work is kept"


def test_after_end_a_control_lane_can_still_be_reserved_and_prompts_answered(worker):
    """R9 termination: after ``end``, a lost control lane is replaced and a prompt answered; a work
    lane and new work are refused."""
    s, _ = settle_user(UserSession(), with_lanes(), [ask(1024, "e", lane=CTRL, op="end")])
    s, _ = settle_user(UserSession(), s, [lane_close(CTRL)])
    s, _ = settle_user(UserSession(), s, [reserve(OTHER, at=next_seq(s), kind="control"),
                                         reserve("e" * 32, at=next_seq(s))])
    assert lane_of(s, OTHER).get("kind") == "control" and lane_of(s, "e" * 32) == {}
    base = lane_of(s, OTHER)["start"]
    s, _ = settle_user(UserSession(), s, [ask(base, "r", lane=OTHER, op="respond", prompt="p"),
                                         ask(0, "late", text="work")])
    assert len(by_seq(s, base)) == 1 and by_seq(s, 0) == []


def test_work_is_refused_on_a_control_lane_and_control_on_a_work_lane(worker):
    s, _ = settle_user(UserSession(), with_lanes(), [ask(1024, "w", lane=CTRL), ask(0, "c", op="respond", prompt="p")])
    assert by_seq(s, 1024) == [] and by_seq(s, 0) == []


# ---- SEL-02, gateway ---------------------------------------------------------------------------

def _gateway(submitted: list, lanes: dict | None = None, requests: dict | None = None, cfg: dict | None = None):
    """A gateway whose policy admits alice for every operation used here, and nobody else: the 400 and
    409 answers below come from the rule under test, not from Allow."""
    from entelia_session import gateway as gw
    scopes = {"alice": {f"session:{op}" for op in ["task", "file", "reserve", "release", "lane_close", *[c.split(":")[1] for c in CONTROL]]}}
    g = object.__new__(gw.Gateway)
    g.cfg = cfg or {}
    limits = (cfg or {}).get("session_limits", {})  # the session's committed limits (session.md §9)
    g.session_state = lambda sid, principal: ({"generation": 0}, replace(session(), requests=requests or {}, lanes=lanes or {}, next_seq=1024,
                                                                        limits=limits))
    g.alias_of = lambda sid: f"session.{sid}-0"
    g.admit, g.submitted = (lambda principal, alias: True), (lambda principal, alias: None)
    g.allowed = lambda principal, op: f"session:{op}" in scopes.get(principal, set())
    g.policy = type("Policy", (), {"allow": staticmethod(lambda p, a: a in scopes.get(p, set()))})()
    g.identity = type("Identity", (), {"mint": staticmethod(lambda p, a, **k: "assertion")})()
    g.submit = lambda alias, body, generation=None: (submitted.append(body), 202)[1]
    return g


ALICES = {LANE: Lane("alice", "work", 0, 4, 1024)}


def done(seq: int, lane: str = LANE, op: str = "task", **out) -> Request:
    return Request(op, "alice", "", seq, lane, status=Stage.DONE, out=out)


def test_the_gateway_refuses_an_unsequenced_request():
    submitted: list = []
    status, _ = _gateway(submitted, ALICES).post_request("alice", "cccccccc",
                                                         {"op": "task", "key": "k1", "lane": LANE, "generation": 0, "text": "hi"})
    assert status == 400 and submitted == []


def test_the_gateway_refuses_a_released_seq_and_a_stale_generation():
    submitted: list = []
    g = _gateway(submitted, ALICES)
    status, _ = g.post_request("alice", "cccccccc", {"op": "task", "lane": LANE, "seq": 3, "generation": 0, "text": "hi"})
    assert status == 409 and submitted == []
    status, body = g.post_request("alice", "cccccccc", {"op": "task", "lane": LANE, "seq": 5, "generation": 7, "text": "hi"})
    assert status == 409 and body.get("error") == "generation_changed" and submitted == []


def test_the_gateway_answers_quota_at_the_work_limit_and_lets_control_and_the_first_end_through():
    """R9 answered early (``429 quota``, nothing submitted), from the committed state and the
    session's committed ``limits``, as its User Session reads them: work stops at the headroom, control uses it, the first
    ``end`` passes even at the session limit."""
    full = {str(k): done(k, ok={}) for k in range(4, 10)}
    lanes = {**ALICES, CTRL: Lane("alice", "control", 1024, 1024, 2048)}
    submitted: list = []
    g = _gateway(submitted, lanes, full, {"session_limits": {"entries": 8, "control_headroom": 2}})
    status, body = g.post_request("alice", "cccccccc", {"op": "task", "lane": LANE, "seq": 10, "generation": 0, "text": "hi"})
    assert (status, body) == (429, {"error": "quota"}) and submitted == []
    status, _ = g.post_request("alice", "cccccccc", {"op": "stop", "lane": CTRL, "seq": 1024, "generation": 0,
                                                      "conversation": "c"})
    assert status == 202 and len(submitted) == 1  # 7 of 8: control may use the headroom
    at_limit = {**full, **{str(k): done(k, CTRL, "stop") for k in (1024, 1025)}}
    g = _gateway(submitted, lanes, at_limit, {"session_limits": {"entries": 8, "control_headroom": 2}})
    status, _ = g.post_request("alice", "cccccccc", {"op": "stop", "lane": CTRL, "seq": 1026, "generation": 0, "conversation": "c"})
    assert status == 429 and len(submitted) == 1
    status, _ = g.post_request("alice", "cccccccc", {"op": "end", "lane": CTRL, "seq": 1026, "generation": 0})
    assert status == 202 and submitted[-1]["op"] == "end"  # the first end passes whatever the counts


def test_the_gateway_answers_what_no_commit_could_hold_before_accepting_it():
    """R9, from the committed state: a request too large ``413``, one outside the data model ``400``,
    one with no room beside what the session holds ``429``; a retry of one recorded needs no room."""
    from entelia_std import bounds
    submitted: list = []
    g = _gateway(submitted, ALICES)
    ask = {"op": "file", "lane": LANE, "seq": 5, "generation": 0, "action": "write", "path": "/f"}
    status, body = g.post_request("alice", "cccccccc", {**ask, "text": "x" * (bounds.content({}) + 1)})
    assert (status, body) == (413, {"error": "too_large", "max_bytes": bounds.content({})}) and submitted == []
    for value in (0.5, "\ud800"):
        assert g.post_request("alice", "cccccccc", {**ask, "text": value})[0] == 400 and submitted == []
    held = replace(session(), requests={"6": done(6, ok={"text": ""})}, lanes=ALICES, next_seq=1024)
    fill = bounds.state({}) - bounds.state({}) // 8 - (100 << 10) - bounds.size(held.to_value())
    held.requests["6"].out = {"ok": {"text": "x" * fill}}
    g.session_state = lambda sid, principal: ({"generation": 0}, held)
    assert g.post_request("alice", "cccccccc", {**ask, "text": "x" * (200 << 10)}) == (429, {"error": "quota"}) and submitted == []
    assert g.post_request("alice", "cccccccc", {**ask, "text": "x" * (50 << 10)})[0] == 202
    assert g.post_request("alice", "cccccccc", {**ask, "seq": 6, "text": "x" * (200 << 10)})[0] == 202
    low = _gateway(submitted, ALICES, cfg={"max_request_bytes": 1 << 20})  # a deployment with a smaller Engine limit
    assert low.post_request("alice", "cccccccc", {**ask, "text": "x" * (200 << 10)})[0] == 413


def test_a_refusal_for_room_is_told_by_the_requests_status():
    lanes = {LANE: replace(ALICES[LANE], full="5")}  # the bits of 0 and 2; 0 is released since
    g = _gateway([], lanes)
    told = lambda seq: {k: v for k, v in g.get_request("alice", "cccccccc", LANE, str(seq))[1].items() if k != "generation"}  # noqa: E731
    assert told(0) == {"status": "retired"} and told(5) == {"status": "unknown"}
    lanes[LANE].low = 0
    assert told(2) == {"status": "refused", "reason": "quota"}


def test_the_gateway_answers_a_delegate_without_the_scope_forbidden_before_any_lane():
    """R7: a delegate acts only in the scope alice named; the gateway answers 403 at once rather than
    leave the client waiting on a reserve ``U`` refuses by count alone."""
    from entelia_session import gateway as gw
    x = replace(session(), delegations=[Delegation("bob", ["respond"])])
    assert not gw.Gateway.acts(x, "bob", "reserve") and gw.Gateway.acts(x, "bob", "respond")
    assert gw.Gateway.acts(x, "alice", "reserve") and not gw.Gateway.acts(x, "carol", "respond")
