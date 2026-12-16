"""Baseline regressions (directive F.7, request-identity.md revision 3 §8): the SEL-02 defects of the
User executor, its gateway and its checker, reproduced on **today's API**, with no lanes. This is the
Phase 1 evidence (``c8377f4``), with the same inputs.

The fixed construction refuses every request without a lane, so a baseline test must not require
that a request be taken. Each test asserts an invariant that today's code breaks and that the
fixed code keeps. Examples: "at most one entry per seq", or "nothing retired without a recorded
acknowledgement". Every defect test is ``xfail(strict=True)``, and its marker goes in the commit
that fixes the defect. Unmarked tests are guards: they hold today and must keep holding.
"""

from __future__ import annotations

import json

import pytest
from entelia_conformance import checks
from entelia_session.session import SessionState, UserSession
from entelia_std import authz, runtime

from test_contract_regressions import _snap, settle_user

SEL02 = pytest.mark.xfail(strict=True, reason="SEL-02: request identity is the key, not (session, seq)")
ACK = pytest.mark.xfail(strict=True, reason="SEL-02: I0 retirement is not grounded in a recorded acknowledgement")


@pytest.fixture
def worker(tmp_path):
    (tmp_path / "key").write_text("k")
    runtime.configure({"assertion_key_file": str(tmp_path / "key"),
                       "policy": {"allow": {"alice": ["session:task", "session:respond", "session:release"],
                                            "bob": ["session:task"]}}})
    yield
    runtime.configure({})


def req(op: str, key: str | None = None, who: str = "alice", **x) -> bytes:
    return json.dumps({"op": op, **({"key": key} if key else {}), **x,
                       "assertion": authz.identity().mint(who, "session.cccccccc")}).encode()


def session() -> SessionState:
    return SessionState(principal="alice", session="cccccccc", alias="session.cccccccc")


def by_seq(s: SessionState, seq: int) -> list[dict]:
    return [r for k, r in s.requests.items() if r.get("seq") == seq or ("seq" not in r and k == str(seq))]


def acknowledged(s: SessionState) -> bool:
    """Some acknowledgement is recorded in the state: a lane whose ``low`` rose (revision 3), or a
    recorded release entry."""
    lanes = getattr(s, "lanes", None) or {}
    return any(lane.get("low", 0) > lane.get("from", 0) for lane in lanes.values()) \
        or any(r.get("op") == "release" for r in s.requests.values())


# ---- User executor -----------------------------------------------------------------------------

@SEL02
def test_an_unsequenced_request_is_never_recorded(worker):
    s, _ = settle_user(UserSession(), session(), [req("task", "k1", text="hi")])
    assert s.requests == {}


@SEL02
def test_one_seq_never_holds_two_entries(worker):
    s, _ = settle_user(UserSession(), session(), [req("task", "a", seq=3, text="hi"), req("task", "b", seq=3, text="hi")])
    assert len(by_seq(s, 3)) <= 1


@SEL02
def test_one_seq_with_other_content_never_holds_two_entries(worker):
    s, _ = settle_user(UserSession(), session(), [req("task", "a", seq=3, text="hi"), req("task", "b", seq=3, text="bye")])
    assert len(by_seq(s, 3)) <= 1


@SEL02
def test_a_hundred_clients_retrying_one_request_make_at_most_one_entry(worker):
    s, _ = settle_user(UserSession(), session(), [req("task", f"c{i}", seq=5, text="hi") for i in range(100)])
    assert len(s.requests) <= 1


@ACK
def test_nothing_is_retired_without_a_recorded_acknowledgement(worker):
    """Formal I0: a key is retired only in a commit that records the acknowledgement."""
    s, _ = settle_user(UserSession(), session(), [req("respond", "k0", seq=0, prompt="p"),
                                                 req("respond", "k1", seq=1, prompt="p")])
    before = len(s.requests)
    s, _ = settle_user(UserSession(), s, [req("release", "r", seq=2, below=2)])
    assert len(s.requests) >= before or acknowledged(s)


def test_a_release_by_someone_else_retires_nothing(worker):
    s, _ = settle_user(UserSession(), session(), [req("respond", "k0", seq=0, prompt="p")])
    before = dict(s.requests)
    s, _ = settle_user(UserSession(), s, [req("release", "r", who="bob", seq=1, below=1)])
    assert all(k in s.requests for k in before)


def test_a_retired_request_is_never_admitted_again(worker):
    s, _ = settle_user(UserSession(), session(), [req("respond", "k0", seq=0, prompt="p"),
                                                 req("respond", "k1", seq=1, prompt="p")])
    s, _ = settle_user(UserSession(), s, [req("release", seq=2, below=2)])
    gone = [n for n in (0, 1) if not by_seq(s, n)]
    s, _ = settle_user(UserSession(), s, [req("respond", "k0", seq=0, prompt="p"), req("task", "fresh", seq=1, text="x")])
    assert all(by_seq(s, n) == [] for n in gone)


# ---- gateway -----------------------------------------------------------------------------------

def _gateway(submitted: list, watermark: int = 0):
    from entelia_session import gateway as gw
    g = object.__new__(gw.Gateway)
    g.session_state = lambda sid, principal: ({"generation": 0}, {"principal": "alice", "watermark": watermark,
                                                                  "requests": {}, "conflicts": [], "delegations": []})
    g.allowed = lambda principal, op: True
    g.policy = type("Policy", (), {"allow": staticmethod(lambda p, a: True)})()
    g.identity = type("Identity", (), {"mint": staticmethod(lambda p, a, **k: "assertion")})()
    g.submit = lambda alias, body: (submitted.append(body), 202)[1]
    return g


@SEL02
def test_the_gateway_submits_no_unsequenced_request():
    submitted: list = []
    status, _ = _gateway(submitted).post_request("alice", "cccccccc", {"op": "task", "key": "k1", "text": "hi"})
    assert 400 <= status < 500 and submitted == []


def test_the_gateway_submits_no_released_seq():
    submitted: list = []
    status, _ = _gateway(submitted, watermark=4).post_request("alice", "cccccccc",
                                                               {"op": "task", "key": "k1", "seq": 3, "text": "hi"})
    assert 400 <= status < 500 and submitted == []


# ---- checker -----------------------------------------------------------------------------------

def _user(requests: dict, watermark: int = 0) -> dict:
    return {"principal": "alice", "alias": "session.a", "requests": requests, "r": None, "scoped": {}, "children": {},
            "target": {"type": "std.agent"}, "delegations": [], "calls": [], "watermark": watermark}


def _allow(p, a):
    return a in {"alice": ["session:task", "session:respond", "session:release"]}.get(p, [])


def _r(seq: int | None, status: str = "done", op: str = "task", by: str = "alice") -> dict:
    return {"digest": f"d{seq}", "status": status, "out": {"ok": {}} if status == "done" else None, "by": by, "op": op,
            **({"seq": seq} if seq is not None else {})}


def _ingress(*states: dict) -> list[str]:
    return checks.ingress([_snap({"u": ("std.session", s)}) for s in states], _allow)


def _finds(rule: str, problems: list[str]) -> bool:
    """The violation named by its rule (request-identity.md §7), not merely some problem."""
    return any(p.startswith(f"[ingress/{rule}]") for p in problems)


@ACK
def test_the_checker_finds_a_retirement_without_a_recorded_acknowledgement():
    assert _finds("entry-removed", _ingress(_user({"k0": _r(0), "k1": _r(1)}), _user({}, watermark=2)))


@SEL02
def test_the_checker_finds_two_entries_for_one_seq():
    before = _user({"a": _r(3, status="accepted")})
    after = _user({"a": _r(3, status="accepted"), "b": {**_r(3, status="accepted"), "digest": "other"}})
    assert _finds("placement", _ingress(before, after))


@SEL02
def test_the_checker_finds_an_unsequenced_entry():
    assert _finds("placement", _ingress(_user({}), _user({"k": _r(None, status="accepted")})))


def test_the_checker_finds_a_retired_seq_admitted_again_later():
    h = [_user({"k0": _r(0)}), _user({}, watermark=1), _user({}, watermark=1),
         _user({"again": _r(0, status="accepted")}, watermark=1)]
    assert _finds("placement", _ingress(*h))
