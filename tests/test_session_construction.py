"""The Session Provider and User Session as constructions (production.md A1–A2; programs.md §7,
§17), on the program alone: authentication at intake, the decision recorded once (F4), replies in
any order, a refused call failing the session, late replies settled, and the ingress record."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from entelia.wire import Endpoint, Init, Payload, View
from entelia_session import provider as sessions
from entelia_session.provider import SessionProvider, SessionsState
from entelia_session.state import Closer, SessionState, Stage, Unresolved
from entelia_session import user
from entelia_session.user import UserSession
from entelia_std import authz, bounds, runtime
from entelia_std import protocol as P

from translated import translate, typed, written
from test_request_identity import CTRL, ask, reserve

G1, G2, E1, E2 = (Endpoint(Init(i), "+") for i in range(4))
AWAY = Endpoint(Init(9), "+")  # a registry end not in the view: a target waits for it
NAMES = {"g1": G1, "g2": G2, "e1": E1, "e2": E2}
SERVICES = [{"name": "files", "kind": "scoped", "grant": "g1", "call": {"op": "derive", "scope": "/users/{principal}"}},
            {"name": "auth", "kind": "scoped", "grant": "g2", "call": {"op": "session", "principal": "{principal}"}}]


@pytest.fixture
def worker(tmp_path):
    (tmp_path / "key").write_text("k")
    runtime.configure({"assertion_key_file": str(tmp_path / "key"),
                       "policy": {"allow": {"alice": ["createSession", "use:files", "use:auth", "session:task", "session:respond",
                                                       "session:reserve"]}}})
    yield
    runtime.configure({})


def create(sid: str, sub: str = "alice") -> bytes:
    a = authz.identity().mint(sub, "sessions", session=sid)
    return json.dumps({"op": "createSession", "session": sid, "assertion": a}).encode()


def settle(program, s, inputs=(), **chans: Payload):
    commits, inputs = [], list(enumerate(inputs))
    while True:
        view = View(typed(program, s), {e: chans.get(n, Payload([])) for n, e in NAMES.items()})
        c = translate(program, view, x=7, n=1, inputs=inputs)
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
    assert s.refused == 1 and s.sessions["bbbbbbbb"].status.value == "denied"
    assert s.sessions["cccccccc"].status.value == "asking" and s.sessions["cccccccc"].allowed == ["files", "auth"]
    runtime.configure({**runtime.config(), "policy": {"allow": {}}})  # a policy change after intake
    assert s.sessions["cccccccc"].allowed == ["files", "auth"]  # the recorded decision is read, never the policy


def test_replies_in_any_order_then_a_refusal_fails_only_its_session(worker):
    sp = SessionProvider()
    s, commits = settle(sp, provider(), [create("cccccccc"), create("dddddddd")])
    to1, to2 = written(commits, G1, P.Call), written(commits, G2, P.Call)
    assert len(to1) == len(to2) == 2 and {v.status.value for v in s.sessions.values()} == {"asking"}
    by = lambda calls, sid: next(m for m in calls if any(  # noqa: E731
        int(k) == m.key and c.about.startswith(sid) for k, c in s.calls.items()))
    # d's auth end refused first; c's files end comes; then d's files reply arrives late
    s, _ = settle(sp, s, g2=P.Reply(by(to2, "dddddddd").key, by(to2, "dddddddd").req, P.refused("no")).payload())
    d = s.sessions["dddddddd"]
    assert (d.status.value, d.why, d.left, d.held) == ("failed", "auth: no", [], False)
    assert "dddddddd" in s.making and s.open_count == 2     # its files call is still out: it stays until answered
    late = by(to1, "dddddddd")
    s, commits = settle(sp, s, g1=P.Reply(late.key, late.req, P.ok({"ep": P.ref(E2)})).payload())
    assert s.strays == 0 and not any(c.about.startswith("dddddddd") for c in s.calls.values())  # settled, not stray
    assert "dddddddd" not in s.making and s.open_count == 1   # the late end went back (A2), and nothing is left
    assert any(type(st).__name__ == "Xfer" and st.ep == E2 and st.via == E2 for c in commits for st in c.steps)
    assert s.sessions["cccccccc"].status.value == "asking"


def lanes_granted(us, s0):
    """alice's work lane ``[0, 1024)`` and control lane ``[1024, 2048)``, in a commit of their own."""
    s, _ = settle(us, s0, [reserve(), reserve(CTRL, at=1024, kind="control")])
    return s


def test_ingress_record_conflict_and_bad_requests(worker):
    us = UserSession()
    s = lanes_granted(us, SessionState(principal="alice", session="cccccccc", alias="session.cccccccc", r=AWAY))
    s, _ = settle(us, s, [ask(0, "k1", text="hello"), ask(0, "k1", text="hello"), ask(0, "k1", text="other"),
                          ask(1024, "k2", lane=CTRL, op="respond", prompt="nope")])
    assert s.requests["0"].status is Stage.ACCEPTED  # waits for R: nothing else does
    assert s.conflicts == ["0"]
    assert s.requests["1024"] == replace(s.requests["1024"], status=Stage.DONE, out=P.refused("unknown_prompt"))


def test_a_task_may_carry_a_structured_input_for_its_target(worker):
    """A ``task`` gives its target a text, a structured input (a JSON object), or both, unchanged; U reads neither.
    Once dispatched only their digests are kept (``brief``, ``digest_of``)."""
    us = UserSession()
    s = lanes_granted(us, SessionState(principal="alice", session="cccccccc", alias="session.cccccccc", r=AWAY))
    given = {"graph": "g1", "nodes": [{"id": "a"}, {"id": "b"}], "depth": 2}
    s, _ = settle(us, s, [ask(0, "k1", text=None, input=given), ask(1, "k2", input=given), ask(2, "k3", text=None, input=[1]),
                          ask(3, "k4", text=None), ask(4, "k5", text=7)])
    assert (s.requests["0"].text, s.requests["0"].input, s.requests["0"].status) == (None, given, Stage.ACCEPTED)
    assert (s.requests["1"].text, s.requests["1"].input) == ("hi", given)
    for k in ("2", "3", "4"):                       # an input not an object, neither given, a text not a text
        assert s.requests[k].out == P.refused("bad_request"), k
    assert user.said_of(s.requests["0"]) == {"input": given} and user.said_of(s.requests["1"]) == {"text": "hi", "input": given}
    d = user.digest_of(given)
    assert set(d) == {"sha256", "bytes"} and d == user.digest_of(json.loads(json.dumps(given)))


def test_session_end_reports_each_cleanup_and_asks_again_only_the_refused(worker):
    """Directive F.2 (review): ending a session is not reported ok when a cleanup was refused or
    is uncertain. Every closer's answer is kept: settled, refused (sent again at a later ``end``)
    or uncertain (reported, never repeated automatically). A later ``end`` with nothing refused to
    ask again is refused and recorded nowhere (R9: once per session)."""
    runtime.configure({**runtime.config(), "policy": {"allow": {"alice": ["session:end", "session:reserve"]}}})
    us = UserSession()
    closers = {"sandbox": Closer(E1, {"op": "dispose"}), "vm": Closer(E2, {"op": "dispose"})}
    s0 = SessionState(principal="alice", session="cccccccc", alias="session.cccccccc", closers=closers)
    s, _ = settle(us, s0, [reserve(CTRL, kind="control")], e1=Payload([]), e2=Payload([]))
    end = lambda seq: ask(seq, f"e{seq}", lane=CTRL, op="end")  # noqa: E731
    s, commits = settle(us, s, [end(0)], e1=Payload([]), e2=Payload([]))
    [d1], [d2] = written(commits, E1, P.Call), written(commits, E2, P.Call)
    assert d1.req == d2.req == {"op": "dispose"}
    s, _ = settle(us, s, e1=P.Reply(d1.key, d1.req, P.refused("store_unavailable")).payload(), e2=Payload([]))
    assert s.requests["0"].status is Stage.ACCEPTED  # not answered while a cleanup is outstanding
    s, _ = settle(us, s, e2=P.Reply(d2.key, d2.req, P.UNCERTAIN).payload(), e1=Payload([]))
    assert s.requests["0"].out == P.ok({"cleanup_required": {"sandbox": P.refused("store_unavailable"),
                                                                "vm": P.UNCERTAIN}})
    assert {n: c.st for n, c in s.closers.items()} == {"sandbox": "refused", "vm": "uncertain"}
    s, commits = settle(us, s, [end(1)], e1=Payload([]), e2=Payload([]))  # asked again: the refused one only
    assert len(written(commits, E1, P.Call)) == 1 and written(commits, E2, P.Call) == []
    [again] = written(commits, E1, P.Call)
    s, _ = settle(us, s, e1=P.Reply(again.key, again.req, P.ok({"disposed": True})).payload(), e2=Payload([]))
    assert s.requests["1"].out == P.ok({"cleanup_required": {"vm": P.UNCERTAIN}})
    refused = s.refused
    s, _ = settle(us, s, [end(2)], e1=Payload([]), e2=Payload([]))
    assert "2" not in s.requests and s.refused == refused + 1  # nothing refused is left to ask again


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


@pytest.mark.parametrize("out, kept", [(P.ok({"recorded": "r"}), None), (P.refused("already_resolved"), None), (P.refused("not_permitted"), "not_permitted")])
def test_a_decision_the_ledger_did_not_take_stays_with_its_reason(out, kept):
    e = Unresolved("c1", "m", "sandbox", {}, decision={"resolution_id": "r"})
    s = SessionState(effects=[e])
    UserSession.recorded(s, e, out)
    assert [x.unrecorded for x in s.effects] == ([] if kept is None else [kept])


def test_a_provider_at_its_total_of_created_records_still_takes_a_session(worker):
    """§9 lifetime policy: at ``keep_created_total`` created records (of many principals), a new session is still
    taken; the oldest created record leaves with it and ``retired_exp`` covers it."""
    s = provider()
    s.sessions = {f"s{n:015d}": sessions.Session(sessions.Stage.CREATED, f"user{n}", ["files", "auth"], n=n, exp=1 + n)
                  for n in range(sessions.LIMITS["keep_created_total"])}
    s.next_n = len(s.sessions)
    s, _ = settle(SessionProvider(), s, [create("newsession")])
    assert s.refused == 0 and s.sessions["newsession"].status is sessions.Stage.ASKING
    assert len(s.sessions) == sessions.LIMITS["keep_created_total"] + 1      # created records only are capped
    assert s.sessions["newsession"].alias == f"session.newsession-{sessions.base36(1024)}"
