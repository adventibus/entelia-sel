"""The User API's files (production.md D): a session's principal reads, writes, lists and deletes
files of their own workspace scope through the gateway (``op: file``). The Session relays the call
through its own scoped Workspace end, so the Workspace answers within that scope only; the answer
is committed in the session's request record and read from it."""

from __future__ import annotations

import base64

from fixtures.pdf import document

ALICE, BOB = "tok-alice", "tok-bob"


def file(d, token: str, sid: str, key: str, **req) -> dict:
    status, body = d.call("POST", f"/v1/sessions/{sid}/requests", token, {"key": key, "op": "file", **req})
    assert status == 202, (status, body)
    return d.done(token, sid, key)["result"]


def test_a_user_keeps_files_in_their_own_scope_through_the_session(deployment):
    d = deployment
    sid = d.session(ALICE)
    pdf = base64.b64encode(document(["uploaded"])).decode()
    assert "ok" in file(d, ALICE, sid, "w1", action="write", path="/users/alice/in/report.pdf", encoding="base64", data=pdf)
    assert "ok" in file(d, ALICE, sid, "w2", action="write", path="/users/alice/in/note.txt", text="hello")
    assert file(d, ALICE, sid, "l1", action="list", path="/users/alice/in") == {"ok": {"names": ["note.txt", "report.pdf"]}}
    assert file(d, ALICE, sid, "r1", action="read", path="/users/alice/in/report.pdf", encoding="base64") == {"ok": {"data": pdf}}
    assert file(d, ALICE, sid, "r2", action="read", path="/users/alice/in/note.txt") == {"ok": {"text": "hello"}}
    assert (d.dir / "ws" / "users" / "alice" / "in" / "report.pdf").read_bytes() == document(["uploaded"])
    # outside the principal's scope: refused by the Workspace, nothing written
    assert file(d, ALICE, sid, "w3", action="write", path="/users/bob/x.txt", text="no") == {"refused": "out_of_scope"}
    assert not (d.dir / "ws" / "users" / "bob" / "x.txt").exists()
    assert file(d, ALICE, sid, "d1", action="delete", path="/users/alice/in/note.txt") == {"ok": {"deleted": True}}
    assert file(d, ALICE, sid, "s1", action="stat", path="/users/alice/in/note.txt") == {"refused": "not_found"}
    # malformed: refused at admission; a retry of a key answers the same
    assert file(d, ALICE, sid, "b1", action="chmod", path="/users/alice/in") == {"refused": "bad_request"}
    assert file(d, ALICE, sid, "r1", action="read", path="/users/alice/in/report.pdf", encoding="base64") == {"ok": {"data": pdf}}


def test_another_user_cannot_reach_a_sessions_files(deployment):
    d = deployment
    sid = d.session(ALICE)
    status, _ = d.call("POST", f"/v1/sessions/{sid}/requests", BOB,
                       {"key": "x1", "op": "file", "action": "read", "path": "/users/alice/notes/plan.md"})
    assert status == 404  # not bob's session: the gateway does not submit it
    bobs = d.session(BOB)
    assert file(d, BOB, bobs, "x2", action="read", path="/users/alice/notes/plan.md") == {"refused": "out_of_scope"}
