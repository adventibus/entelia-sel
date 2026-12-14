"""The Session Provider and User Session as constructions (production.md A1–A2; programs.md §7,
§17), on the program alone: authentication at intake, the decision recorded once (F4), replies in
any order, a refused call failing the session, late replies settled, and the ingress record."""

from __future__ import annotations

import json

import pytest
from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_session.session import SessionProvider, SessionsState, SessionState, UserSession
from entelia_std import authz, runtime
from entelia_std import protocol as P

from test_core_construction import written

G1, G2, E1, E2 = (Endpoint(Init(i), "+") for i in range(4))
NAMES = {"g1": G1, "g2": G2, "e1": E1, "e2": E2}
SERVICES = [{"name": "files", "kind": "scoped", "grant": "g1", "call": {"op": "derive", "scope": "/users/{principal}"}},
            {"name": "auth", "kind": "scoped", "grant": "g2", "call": {"op": "session", "principal": "{principal}"}}]


@pytest.fixture
def worker(tmp_path):
    (tmp_path / "key").write_text("k")
    runtime.configure({"assertion_key_file": str(tmp_path / "key"),
                       "policy": {"allow": {"alice": ["createSession", "use:files", "use:auth", "session:task", "session:respond"]}}})
    yield
    runtime.configure({})


def create(sid: str, sub: str = "alice") -> bytes:
    a = authz.identity().mint(sub, "sessions", session=sid)
    return json.dumps({"op": "createSession", "session": sid, "assertion": a}).encode()


def settle(program, s, inputs=(), **chans: Payload):
    commits, inputs = [], list(enumerate(inputs))
    while True:
        view = View(program.typed_state(s), {e: chans.get(n, Payload([])) for n, e in NAMES.items()})
        c = translate(program, view, x=7, n=1, inputs=inputs, trace=True)
        chans, inputs = {}, []
        if c.kind != "step":
            return s, commits
        commits.append(c)
        s = c.states[-1]


def provider() -> SessionsState:
    return SessionsState(grants={"g1": G1, "g2": G2}, services=SERVICES)


def test_intake_authenticates_and_records_the_decision(worker):
    sp = SessionProvider()
    forged = json.dumps({"op": "createSession", "session": "abcdefgh", "assertion": "x.y"}).encode()
    s, _ = settle(sp, provider(), [forged, create("bbbbbbbb", "mallory"), create("cccccccc")])
    assert s.refused == 1 and s.sessions["bbbbbbbb"]["status"] == "denied"
    assert s.sessions["cccccccc"]["status"] == "asking" and s.pending["cccccccc"]["allowed"] == ["files", "auth"]
    runtime.configure({**runtime.config(), "policy": {"allow": {}}})  # a policy change after intake
    assert s.pending["cccccccc"]["allowed"] == ["files", "auth"]  # the recorded decision is read, never the policy


def test_replies_in_any_order_then_a_refusal_fails_only_its_session(worker):
    sp = SessionProvider()
    s, commits = settle(sp, provider(), [create("cccccccc"), create("dddddddd")])
    to1, to2 = written(commits, G1, P.Call), written(commits, G2, P.Call)
    assert len(to1) == len(to2) == 2 and {v["status"] for v in s.sessions.values()} == {"asking"}
    by = lambda calls, sid: next(m for m in calls if any(  # noqa: E731
        k["key"] == m.key and k["session"] == sid for k in s.calls))
    # d's auth end refused first; c's files end comes; then d's files reply arrives late
    s, _ = settle(sp, s, g2=P.Reply(by(to2, "dddddddd").key, by(to2, "dddddddd").req, P.refused("no")).payload())
    assert s.sessions["dddddddd"]["status"] == "failed" and "dddddddd" not in s.pending
    late = by(to1, "dddddddd")
    s, _ = settle(sp, s, g1=P.Reply(late.key, late.req, P.ok({"ep": P.ref(E2)})).payload())
    assert s.strays == 0 and all(k["session"] != "dddddddd" for k in s.calls)  # settled, not stray
    assert s.sessions["cccccccc"]["status"] == "asking"


def test_ingress_record_conflict_and_bad_requests(worker):
    us = UserSession()
    s0 = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc")
    mint = lambda: authz.identity().mint("alice", "session.cccccccc")  # noqa: E731
    task = lambda key, text: json.dumps({"op": "task", "key": key, "text": text, "assertion": mint()}).encode()  # noqa: E731
    s, _ = settle(us, s0, [task("k1", "hello"), task("k1", "hello"), task("k1", "other"),
                           json.dumps({"op": "respond", "key": "k2", "prompt": "nope", "assertion": mint()}).encode()])
    assert s.requests["k1"]["status"] == "accepted"  # waits for R: nothing else does
    assert s.conflicts == ["k1"]
    assert s.requests["k2"] == {**s.requests["k2"], "status": "done", "out": P.refused("unknown_prompt")}


def test_session_end_reports_each_cleanup_and_asks_again_only_the_refused(worker):
    """Directive F.2 (review): ending a session is not reported ok when a cleanup was refused or
    is uncertain. Every closer's answer is kept: settled, refused (sent again at a later ``end``)
    or uncertain (reported, never repeated automatically)."""
    runtime.configure({**runtime.config(), "policy": {"allow": {"alice": ["session:end"]}}})
    us = UserSession()
    closers = {"sandbox": {"end": P.ref(E1), "call": {"op": "dispose"}, "st": "held"},
               "vm": {"end": P.ref(E2), "call": {"op": "dispose"}, "st": "held"}}
    s0 = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc", closers=closers)
    end = lambda key: json.dumps({"op": "end", "key": key,  # noqa: E731
                                  "assertion": authz.identity().mint("alice", "session.cccccccc")}).encode()
    s, commits = settle(us, s0, [end("e1")], e1=Payload([]), e2=Payload([]))
    [d1], [d2] = written(commits, E1, P.Call), written(commits, E2, P.Call)
    assert d1.req == d2.req == {"op": "dispose"}
    s, _ = settle(us, s, e1=P.Reply(d1.key, d1.req, P.refused("store_unavailable")).payload(), e2=Payload([]))
    assert s.requests["e1"]["status"] == "accepted"  # not answered while a cleanup is outstanding
    s, _ = settle(us, s, e2=P.Reply(d2.key, d2.req, P.UNCERTAIN).payload(), e1=Payload([]))
    assert s.requests["e1"]["out"] == P.ok({"cleanup_required": {"sandbox": P.refused("store_unavailable"),
                                                                 "vm": P.UNCERTAIN}})
    assert {n: c["st"] for n, c in s.closers.items()} == {"sandbox": "refused", "vm": "uncertain"}
    s, commits = settle(us, s, [end("e2")], e1=Payload([]), e2=Payload([]))  # asked again: the refused one only
    assert len(written(commits, E1, P.Call)) == 1 and written(commits, E2, P.Call) == []
    [again] = written(commits, E1, P.Call)
    s, _ = settle(us, s, e1=P.Reply(again.key, again.req, P.ok({"disposed": True})).payload(), e2=Payload([]))
    assert s.requests["e2"]["out"] == P.ok({"cleanup_required": {"vm": P.UNCERTAIN}})
    s, _ = settle(us, s, [end("e3")], e1=Payload([]), e2=Payload([]))
    assert s.requests["e3"]["out"] == P.refused("ended")  # nothing refused is left to ask again


def test_a_release_drops_settled_entries_below_the_watermark_and_a_released_request_is_never_taken_again(worker):
    """I0′ (proposals/ingress-record-release.md §2, approved 2026-12-14): the principal's release
    raises ``low`` and removes the settled entries below it; it is lowered to the first entry not
    yet settled; a request below ``low`` is refused without being recorded; requests without
    ``seq`` are never released; nobody but the principal releases."""
    us = UserSession()
    s0 = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc")

    def req(op, key=None, who="alice", **x):
        return json.dumps({"op": op, **({"key": key} if key else {}), **x,
                           "assertion": authz.identity().mint(who, "session.cccccccc")}).encode()

    s, _ = settle(us, s0, [req("respond", "k0", seq=0, prompt="p"), req("respond", "k1", seq=1, prompt="p"),
                           req("task", "k2", seq=2, text="hi"), req("respond", "k3", seq=3, prompt="p"),
                           req("respond", "old", prompt="p"), req("respond", "bad", seq=-1, prompt="p")])
    assert s.requests["bad"]["out"] == P.refused("bad_request")  # a seq that is no count
    s, _ = settle(us, s, [req("release", who="bob", below=4)])
    assert set(s.requests) == {"k0", "k1", "k2", "k3", "old", "bad"} and s.watermark == 0  # not the principal's
    s, _ = settle(us, s, [req("release", below=4)])
    assert s.watermark == 2  # k2 is not settled: it and everything above it stay
    assert set(s.requests) == {"k2", "k3", "old", "bad"}
    refused = s.refused
    s, _ = settle(us, s, [req("respond", "k0", seq=0, prompt="p"), req("respond", "new", seq=1, prompt="p")])
    assert set(s.requests) == {"k2", "k3", "old", "bad"} and s.refused == refused + 2  # never taken again
    s, _ = settle(us, s, [req("release", below=1)])
    assert s.watermark == 2  # never falls


def test_u_reads_a_callers_release_on_an_end_it_serves(worker):
    """Found by a timing-dependent failure: U serves its Agents' calls on their spawn channels, and
    an Agent releases its settled keys there (SEL4 T0′) before it returns its end. U keeps no
    record of those calls, so it reads the release and drops it; an unread one would keep the
    channel from ever being reclaimed. (I0′'s watermark once shadowed this: a field named ``low``
    made U look like a Tool.)"""
    us = UserSession()
    s0 = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc")
    s, commits = settle(us, s0, e1=P.Release(15).payload())
    assert commits, "the release was not read"
