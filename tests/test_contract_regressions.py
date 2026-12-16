"""Phase 1 regression tests (directive F.7, G3 SEL-01 and SEL-02), against Formal 0.1.2 at
``entelia-formal`` ``306f678`` (contract table: ``docs/plans/contract-table.md``).

Each defect is tested twice, independently: once on the implementation (the program alone, through
``translate``), once on its conformance checker (a hand-made history with the forbidden transition).
A checker test never uses the implementation to build its history, so a misreading shared by both
(the T0 case: ``intent → ABSENT`` allowed by the Tool and by ``tool_records``) fails both.

Tests of a defect that is still present are ``xfail(strict=True)``: they must fail today, and they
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
    return [r for r in s.requests.values() if r.get("seq") == seq]


@SEL02
def test_the_user_executor_refuses_an_unsequenced_request(worker):
    """Approved 2026-12-16: unsequenced requests are refused at the User executor too (and at the
    gateway): they could never be retired, so they would grow the record without limit."""
    s, _ = settle_user(UserSession(), session(), [req("task", "k1", text="hi")])
    assert s.requests == {} and s.refused == 1


@SEL02
def test_one_seq_is_one_request_whatever_key_it_carries(worker):
    """The identity is (session, seq); a ``key`` is a label. A second request with the same seq and
    the same content is a retry; it makes no second entry."""
    s, _ = settle_user(UserSession(), session(), [req("task", "a", seq=3, text="hi"), req("task", "b", seq=3, text="hi")])
    assert len(by_seq(s, 3)) == 1 and s.conflicts == []


@SEL02
def test_one_seq_with_other_content_is_a_conflict_whatever_key_it_carries(worker):
    s, _ = settle_user(UserSession(), session(), [req("task", "a", seq=3, text="hi"), req("task", "b", seq=3, text="bye")])
    [r] = by_seq(s, 3)
    assert r["text"] == "hi" and len(s.conflicts) == 1


@SEL02
def test_a_hundred_clients_retrying_one_request_make_one_entry(worker):
    """Concurrent retries of one request by many clients of the session, all read in one commit."""
    s, _ = settle_user(UserSession(), session(), [req("task", f"c{i}", seq=5, text="hi") for i in range(100)])
    assert len(s.requests) == 1 and len(by_seq(s, 5)) == 1 and s.conflicts == []


@ACK
def test_a_release_is_recorded_as_the_principals_acknowledgement(worker):
    """Formal I0 (``306f678`` SEL7.3): "a key becomes retired only in a commit that records an
    acknowledgement input not recorded in its view … authorized for the principal". The release is
    a sequenced request of its own, recorded; the retirement it causes is grounded in it."""
    s, _ = settle_user(UserSession(), session(), [req("respond", "k0", seq=0, prompt="p"),
                                                 req("respond", "k1", seq=1, prompt="p")])
    s, _ = settle_user(UserSession(), s, [req("release", "r", seq=2, below=2)])
    assert s.watermark == 2 and by_seq(s, 0) == [] and by_seq(s, 1) == []
    [ack] = by_seq(s, 2)
    assert ack["op"] == "release" and ack["by"] == "alice"


def test_a_release_by_someone_else_retires_nothing(worker):
    """Guard: only an authorized acknowledgement retires."""
    s, _ = settle_user(UserSession(), session(), [req("respond", "k0", seq=0, prompt="p")])
    s, _ = settle_user(UserSession(), s, [req("release", "r", who="bob", seq=1, below=1)])
    assert s.watermark == 0 and len(by_seq(s, 0)) == 1


def test_a_retired_request_is_never_admitted_again(worker):
    """Guard (I0: a retired key takes no new entry): after the release, its seq is refused under any
    key, and nothing is recorded."""
    s, _ = settle_user(UserSession(), session(), [req("respond", "k0", seq=0, prompt="p"),
                                                 req("respond", "k1", seq=1, prompt="p")])
    s, _ = settle_user(UserSession(), s, [req("release", seq=2, below=2)])
    refused = s.refused
    s, _ = settle_user(UserSession(), s, [req("respond", "k0", seq=0, prompt="p"), req("task", "fresh", seq=1, text="x")])
    assert by_seq(s, 0) == [] and by_seq(s, 1) == [] and s.refused == refused + 2


# ---- SEL-02, gateway ---------------------------------------------------------------------------

def _gateway(submitted: list):
    from entelia_session import gateway as gw
    g = object.__new__(gw.Gateway)
    g.session_state = lambda sid, principal: ({"generation": 0}, {"principal": "alice", "watermark": 0, "requests": {},
                                                                  "conflicts": [], "delegations": []})
    g.allowed = lambda principal, op: True
    g.policy = type("Policy", (), {"allow": staticmethod(lambda p, a: True)})()
    g.identity = type("Identity", (), {"mint": staticmethod(lambda p, a, **k: "assertion")})()
    g.submit = lambda alias, body: (submitted.append(body), 202)[1]
    return g


@SEL02
def test_the_gateway_refuses_an_unsequenced_request():
    submitted: list = []
    status, body = _gateway(submitted).post_request("alice", "cccccccc", {"op": "task", "key": "k1", "text": "hi"})
    assert status == 400 and submitted == []


def test_the_gateway_refuses_a_released_seq():
    """Guard: a seq below the watermark is answered 409 released, never submitted."""
    submitted: list = []
    g = _gateway(submitted)
    meta, x = g.session_state("cccccccc", "alice")
    g.session_state = lambda sid, principal: (meta, {**x, "watermark": 4})
    status, _ = g.post_request("alice", "cccccccc", {"op": "task", "key": "k1", "seq": 3, "text": "hi"})
    assert status == 409 and submitted == []


# ---- SEL-02, checker: ingress finds identity and grounding violations ---------------------------

def _user(requests: dict, watermark: int = 0) -> dict:
    return {"principal": "alice", "alias": "session.a", "requests": requests, "r": None, "scoped": {}, "children": {},
            "target": {"type": "std.agent"}, "delegations": [], "calls": [], "watermark": watermark}


def _allow(p, a):
    return a in {"alice": ["session:task", "session:respond", "session:release"]}.get(p, [])


def _r(seq: int | None, status: str = "done", op: str = "task", by: str = "alice", **x) -> dict:
    return {"digest": f"d{seq}", "status": status, "out": {"ok": {}} if status == "done" else None, "by": by, "op": op,
            **({"seq": seq} if seq is not None else {}), **x}


def _ingress(*states: dict) -> list[str]:
    return checks.ingress([_snap({"u": ("std.session", s)}) for s in states], _allow)


@ACK
def test_the_checker_finds_a_retirement_without_a_recorded_acknowledgement():
    """Entries 0 and 1 settled; the next state has the watermark at 2 and both gone, and no
    acknowledgement (a recorded ``release`` request of the principal) in that commit."""
    before = _user({"k0": _r(0), "k1": _r(1)})
    after = _user({}, watermark=2)
    assert any("acknowledgement" in v for v in _ingress(before, after))


def test_the_checker_accepts_a_retirement_grounded_in_the_principals_acknowledgement():
    """Guard for the construction: the release request recorded in the same commit."""
    before = _user({"k0": _r(0), "k1": _r(1)})
    after = _user({"r": _r(2, op="release", below=2)}, watermark=2)
    assert _ingress(before, after) == []


@SEL02
def test_the_checker_finds_two_entries_for_one_seq():
    before = _user({"a": _r(3, status="accepted")})
    after = _user({"a": _r(3, status="accepted"), "b": {**_r(3, status="accepted"), "digest": "other"}})
    assert any("seq 3" in v for v in _ingress(before, after))


@SEL02
def test_the_checker_finds_an_unsequenced_entry():
    assert any("without seq" in v for v in _ingress(_user({}), _user({"k": _r(None, status="accepted")})))


def test_the_checker_finds_a_retired_seq_admitted_again_later():
    """Guard: the readmission is found even several commits after the retirement, under a new key."""
    h = [_user({"k0": _r(0)}), _user({"r": _r(1, op="release", below=1)}, watermark=1),
         _user({"r": _r(1, op="release", below=1)}, watermark=1),
         _user({"r": _r(1, op="release", below=1), "again": _r(0, status="accepted")}, watermark=1)]
    assert any("below the watermark" in v for v in _ingress(*h))
