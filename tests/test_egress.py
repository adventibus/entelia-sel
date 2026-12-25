"""SEL7.3 egress (``Visible``): what the gateway lets a user read of a session is recorded in ``U``'s
committed state, and goes to its principal or to the user whose request it is.

A read through the External API is not a commit (CEM K4), so no retained history can show who read
what: this property is checked here, on the gateway's own answers, for every user and every item.
That a recorded result is the answer to its request's own dispatch is a statement about commits, and
``entelia_conformance.session`` checks it on every history."""

from __future__ import annotations

import json

from entelia.wire import Endpoint, Init
from entelia_session.gateway import Gateway
from entelia_session.lanes import Lane
from entelia_session.state import Delegation, Prompt, Request, SessionState, Stage

SID, ALICES, BOBS, CAROLS = "cccccccc", "a" * 32, "b" * 32, "c" * 32
USERS = ("alice", "bob", "carol", "dave")  # the principal, two delegates, a stranger


def lane(owner: str, at: int, low: int) -> Lane:
    return Lane(owner, "work", at, low, at + 1024)


def request(seq: int, of: str, status: Stage, **more) -> Request:
    return Request(**{"op": "task", "by": STATE_LANES[of].owner, "digest": "", "seq": seq, "lane": of, "status": status, **more})


def prompt(n: int, observers: list | None) -> Prompt:
    """A question U's policy let the principal and carol answer, resolved; ``observers``: the asker's."""
    return Prompt(Endpoint(Init(n), "+"), f"question {n}?", "question", None, None, ["alice", "carol"], None, observers,
                  status="resolved", answer=f"answer {n}", by="carol")


STATE_LANES = {ALICES: lane("alice", 0, 1), BOBS: lane("bob", 1024, 1024), CAROLS: lane("carol", 2048, 2048)}


STATE = SessionState(
    session=SID, alias=f"session.{SID}", principal="alice", next_seq=3072,
    delegations=[Delegation("bob", ["reserve", "task"]), Delegation("carol", ["respond"])],
    lanes=STATE_LANES,
    requests={"1": request(1, ALICES, Stage.DONE, out={"ok": {"text": "alice's result"}}),
                 "2": request(2, ALICES, Stage.DISPATCHED),
                 "1024": request(1024, BOBS, Stage.DONE, out={"ok": {"text": "bob's result"}}),
                 "1025": request(1025, BOBS, Stage.ACCEPTED),
                 "2048": request(2048, CAROLS, Stage.DONE, op="respond", prompt="init.8", out={"ok": {"answer": "answer 8", "by": "carol"}})},
    prompts=[prompt(7, None), prompt(8, ["carol"])])


def gateway(cls: type = Gateway) -> Gateway:
    """A gateway that has nothing to answer from but ``U``'s committed state."""
    g = object.__new__(cls)
    g.cfg, g.aliases = {}, {SID: f"session.{SID}"}  # the session's alias, as the Provider's record named it
    g.data = lambda alias: ({"generation": 0, "journal_length": 9}, ("std.session", STATE.to_value()))
    g.allowed = lambda principal, op: True  # what Allow would refuse is refused here by Visible alone
    return g


def answers(g: Gateway) -> set[tuple]:
    """Every item each user gets: ``(user, seq, status, result)``, every lane and number asked for."""
    out = set()
    for u in USERS:
        for name in STATE_LANES:
            for seq in (0, 1, 2, 3, 1024, 1025, 1026, 2048, 4096):
                status, body = g.get_request(u, SID, name, str(seq))
                if status == 200 and body["status"] != "unknown":
                    out.add((u, seq, body["status"], json.dumps(body.get("result"))))
    return out


def visible() -> set[tuple]:
    """``Visible``, from the Lean definition: a recorded status, and a recorded result, for the
    principal or the input's own user (the observer policy here); ``retired`` is the lane's bound. The
    result of a response is a resolution: SEL10 shows it to the question's observers only, so to the
    principal as no result when the question excludes them."""
    items = {(int(k), r.lane, r.status.value, json.dumps(r.out)) for k, r in STATE.requests.items()}
    items |= {(0, ALICES, "retired", "null")}
    return {(u, seq, status, "null" if seq == 2048 and u != "carol" else result) for u in USERS for seq, of, status, result in items
            if u == STATE.principal or u == STATE.lanes[of].owner}


def test_a_user_reads_exactly_the_items_visible_to_them():
    got = answers(gateway())
    assert got == visible()
    assert {u for u, *_ in got} == {"alice", "bob", "carol"}
    assert {s for u, s, *_ in got if u == "carol"} == {2048}  # a delegation to act is not permission to observe
    assert gateway().get_request("dave", SID, ALICES, "1") == (404, {"error": "unknown_session"})


def test_lanes_and_prompts_go_to_their_users_only():
    g = gateway()
    lanes = {u: {ln["lane"] for ln in g.get_lanes(u, SID)[1].get("lanes", [])} for u in USERS}
    assert lanes == {"alice": {ALICES, BOBS, CAROLS}, "bob": {BOBS}, "carol": {CAROLS}, "dave": set()}
    prompts = {u: len(g.get_prompts(u, SID)[1].get("prompts", [])) for u in USERS}
    assert prompts == {"alice": 1, "bob": 0, "carol": 2, "dave": 0}  # carol's scope covers ``respond``; one question is hers alone


def test_a_gateway_that_shows_a_session_to_anyone_or_invents_a_result_is_found():
    """The comparison fails for a gateway that forgets whose request it is, and for one that answers
    from something else than the record."""
    class Open(Gateway):
        def get_request(self, principal, sid, lane_id, seq_text):
            return super().get_request("alice", sid, lane_id, seq_text)

    class Eager(Gateway):
        def get_request(self, principal, sid, lane_id, seq_text):
            status, body = super().get_request(principal, sid, lane_id, seq_text)
            return status, {**body, "status": "done", "result": {"ok": {"text": "nearly"}}} if body.get("status") == "dispatched" else body

    for wrong in (Open, Eager):
        assert answers(gateway(wrong)) - visible()
