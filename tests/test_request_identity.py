"""Construction acceptance for request identity (request-identity.md revision 3, §8): lanes, R1–R10
and the gateway, on the program alone. Every test that needs the construction is marked ``LANES``
(``xfail(strict=True)``) until it is built; the markers go with the construction. Unmarked tests
are guards that hold today and must keep holding. The defect evidence is elsewhere:
``test_baseline_regressions.py`` (today's API) and ``test_contract_regressions.py`` (checkers)."""

from __future__ import annotations

import json

import pytest
from entelia_session.session import SessionState, UserSession
from entelia_std import authz, runtime

from test_contract_regressions import settle_user

LANES = pytest.mark.xfail(strict=True, reason="construction: lanes are not built (request-identity.md rev. 3)")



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


def reserve(lane: str = LANE, who: str = "alice", at: int = 0) -> bytes:
    """R2: ``at`` is the ``next_seq`` the client last read."""
    return req("reserve", who=who, lane=lane, at=at)


def close(lane: str = LANE, who: str = "alice") -> bytes:
    return req("close", who=who, lane=lane)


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


@LANES
def test_the_user_executor_refuses_an_unsequenced_request(worker):
    """Approved 2026-12-16 (R6): unsequenced requests are refused at the User executor too (and at
    the gateway): they could never be retired, so they would grow the record without limit."""
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(None, "k1")])
    assert s.requests == {}


@LANES
def test_one_seq_is_one_request_whatever_key_it_carries(worker):
    """R1, R3: the identity is (session, seq); a ``key`` is a label. The same seq with an equal
    request is a retry and makes no second entry."""
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(3, "a"), ask(3, "b")])
    assert len(by_seq(s, 3)) == 1


@LANES
def test_one_seq_with_other_content_is_a_conflict_whatever_key_it_carries(worker):
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(3, "a", text="hi"), ask(3, "b", text="bye")])
    entries = by_seq(s, 3)
    assert len(entries) == 1 and entries[0]["text"] == "hi" and s.conflicts


@LANES
def test_a_hundred_clients_retrying_one_request_make_one_entry(worker):
    """Concurrent retries of one request by many clients of the session, all read in one commit."""
    s, _ = settle_user(UserSession(), session(), [reserve(), *(ask(5, f"c{i}") for i in range(100))])
    assert len(s.requests) == 1 and len(by_seq(s, 5)) == 1


@LANES
def test_the_same_key_on_two_numbers_is_two_requests(worker):
    """R1: a key is no identity, so two numbers are two requests even under one key (today the second
    is taken for a conflict of the first and is never run)."""
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(1, "k", text="a"), ask(2, "k", text="b")])
    assert len(by_seq(s, 1)) == 1 and len(by_seq(s, 2)) == 1 and not s.conflicts


@LANES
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
    s, _ = settle_user(UserSession(), session(), [reserve(), reserve(OTHER, who="bob", at=1024),
                                                 ask(5000, "far"), ask(1024, "bobs", who="alice")])
    assert by_seq(s, 5000) == [] and by_seq(s, 1024) == [] and lane_of(s, OTHER).get("from") == 1024


@LANES
def test_one_lanes_release_leaves_the_same_users_other_lane_alone(worker):
    s, _ = settle_user(UserSession(), session(), [reserve(), reserve(OTHER, at=1024), ask(0, "a", op="respond", prompt="p"),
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


@LANES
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



@LANES
def test_a_stale_reserve_is_refused_and_a_delayed_one_after_its_lane_finished_makes_no_lane(worker):
    """R2: ``at`` fences a reserve. A second client that read ``next_seq = 0`` before the first lane
    was granted is refused; a reserve of the first lane arriving after that lane was released to
    ``to`` and dropped creates nothing."""
    s, _ = settle_user(UserSession(), session(), [reserve(), reserve(OTHER)])  # OTHER at 0: stale
    assert lane_of(s).get("from") == 0 and lane_of(s, OTHER) == {}
    s, _ = settle_user(UserSession(), s, [release(1024)])  # finished, then dropped by later commits
    s, _ = settle_user(UserSession(), s, [reserve()])  # delayed: at 0, but next_seq is 1024
    assert lane_of(s) == {} and s.requests == {}


@LANES
def test_a_closed_lane_refuses_a_late_request_and_its_entries_still_settle(worker):
    """R10: close fences a lost client's lane; nobody takes it over."""
    s, _ = settle_user(UserSession(), session(), [reserve(), ask(0, "a", op="respond", prompt="p")])
    s, _ = settle_user(UserSession(), s, [close(), ask(1, "late", text="from the lost client")])
    assert lane_of(s).get("open") is False and by_seq(s, 1) == [] and len(by_seq(s, 0)) == 1
    s, _ = settle_user(UserSession(), s, [release(1)])
    assert by_seq(s, 0) == []
