"""The User API's files (production.md D): a session's principal reads, writes, lists and deletes
files of their own workspace scope through the gateway (``op: file``). The Session relays the call
through its own scoped Workspace end, so the Workspace answers within that scope only; the answer
is committed in the session's request record and read from it."""

from __future__ import annotations

import base64

import pytest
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
    assert file(d, ALICE, sid, "w3", action="write", path="/users/bob/x.txt", text="no") == {"refused": "out_of_scope: path must be absolute, within /users/alice"}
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
    assert file(d, BOB, bobs, "x2", action="read", path="/users/alice/notes/plan.md") == {"refused": "out_of_scope: path must be absolute, within /users/bob"}


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_conversations_history_is_its_archived_transcript_read_through_the_api(deployment):
    """History (production.md D): each Agent archives its conversation, a hash chain of events, in
    the principal's own workspace (``<home>/conversations/<session>/<c>/transcript``). It is durable where
    ``U``'s settled request records are not (T0′ drops them), and the user reads it with ``file``."""
    import json

    from entelia_agent.harness import transcript
    d = deployment
    sid = d.session(ALICE)
    post = lambda key, **b: (d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": key, **b}),  # noqa: E731
                             d.done(ALICE, sid, key)["result"])[1]
    assert post("c1", op="open") == {"ok": {"conversation": "c1"}}
    said = [post(f"m{i}", op="message", conversation="c1", text=t)["ok"]["text"] for i, t in enumerate(["hello", "again"])]
    assert post("x", op="close", conversation="c1") is not None
    home = f"/users/alice/.entelia/conversations/{sid}/c1/transcript"
    names = file(d, ALICE, sid, "h0", action="list", path=home)["ok"]["names"]
    files = {n: file(d, ALICE, sid, f"h{i + 1}", action="read", path=f"{home}/{n}")["ok"]["text"] for i, n in enumerate(names)}
    events = transcript(files)
    users = [e["text"] for e in events if e["kind"] == "user"]
    answers = [e["text"] for e in events if e["kind"] == "answer"]
    assert users == ["hello", "again"] and answers == said, events
    assert all("prev" in json.loads(t) for t in files.values())  # the hash chain

    # another session of the same principal, the same key c1: its own history, both whole (found by
    # the reference deployment: one directory per key let two chains mix)
    sid2 = d.session(ALICE)
    post2 = lambda key, **b: (d.call("POST", f"/v1/sessions/{sid2}/requests", ALICE, {"key": key, **b}),  # noqa: E731
                              d.done(ALICE, sid2, key)["result"])[1]
    assert post2("c1", op="open") == {"ok": {"conversation": "c1"}}
    post2("m0", op="message", conversation="c1", text="other")
    for session, want in ((sid, ["hello", "again"]), (sid2, ["other"])):
        root = f"/users/alice/.entelia/conversations/{session}/c1/transcript"
        names = file(d, ALICE, sid2, f"l-{session}", action="list", path=root)["ok"]["names"]
        got = transcript({n: file(d, ALICE, sid2, f"r-{session}-{i}", action="read", path=f"{root}/{n}")["ok"]["text"]
                          for i, n in enumerate(names)})
        assert [e["text"] for e in got if e["kind"] == "user"] == want, (session, got)


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_users_settings_set_only_what_the_target_allows(deployment):
    """Settings (proposals/package-lifecycle.md §2): the user's ``<home>/settings.json``, written
    with ``file``, is read by U through its workspace end when it dispatches. Only the fields the
    target allows (``overrides``: here ``limits``) are kept, committed in the request, and given to
    the Agent; ``home`` is not settable. Without the file, nothing is set."""
    import json
    d = deployment
    sid = d.session(ALICE)
    post = lambda key, **b: (d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": key, **b}),  # noqa: E731
                             d.done(ALICE, sid, key)["result"])[1]
    assert post("c0", op="open") == {"ok": {"conversation": "c0"}}
    settings = {"limits": {"turn_tool_calls": 0}, "home": "/users/bob", "model_source": {"name": "other"}}
    assert "ok" in file(d, ALICE, sid, "s1", action="write", path="/users/alice/.entelia/settings.json", text=json.dumps(settings))
    assert post("c1", op="open") == {"ok": {"conversation": "c1"}}
    out = post("m1", op="message", conversation="c1", text="sh echo hi")["ok"]["text"]
    assert "0 tool calls" in out, out  # the user's limit: no tool call in a turn
    [u] = [x for _, t, x, _ in d.states() if t == "std.session"]
    assert u["requests"]["c0"]["settings"] == {} and u["requests"]["c1"]["settings"] == {"limits": {"turn_tool_calls": 0}}
    homes = sorted(x["home"] for _, t, x, _ in d.states() if t == "std.agent")
    assert homes == [f"/users/alice/.entelia/conversations/{sid}/c0", f"/users/alice/.entelia/conversations/{sid}/c1"]


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_streamed_output_reaches_the_principal_marked_not_committed(deployment):
    """Streamed output (proposals/package-lifecycle.md §3): the Model Worker posts an inference's
    deltas to the gateway with the session's stream credential; the principal reads them as
    server-sent events, each ``committed: false``, and they make up the committed answer. Another
    user gets nothing; a post without the credential is refused; the stream key is in no state,
    history or log (the deployment's secret scan covers it)."""
    import json

    import httpx
    d = deployment
    sid = d.session(ALICE)
    post = lambda key, **b: (d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": key, **b}),  # noqa: E731
                             d.done(ALICE, sid, key)["result"])[1]
    assert post("c1", op="open") == {"ok": {"conversation": "c1"}}
    answer = post("m1", op="message", conversation="c1", text="hello")["ok"]["text"]
    r = httpx.get(f"{d.gateway_url}/v1/sessions/{sid}/stream?from=0&wait=5", headers={"Authorization": f"Bearer {ALICE}"})
    assert r.status_code == 200 and r.headers["content-type"] == "text/event-stream"
    events = [json.loads(line[len("data: "):]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert events and all(e["committed"] is False for e in events)
    assert "".join(e.get("delta", "") for e in events) == answer and events[-1].get("end") is True
    assert httpx.get(f"{d.gateway_url}/v1/sessions/{sid}/stream", headers={"Authorization": "Bearer tok-bob"}).status_code == 404
    forged = httpx.post(f"{d.gateway_url}/v1/streams", headers={"Authorization": "Bearer " + "0" * 64},
                        json={"ref": f"stream:{sid}", "turn": 0, "n": 99, "delta": "forged"})
    assert forged.status_code == 401
    [a] = [x for _, t, x, _ in d.states() if t == "std.agent"]
    assert a["stream"] == f"stream:{sid}"


def test_administration_is_apart_from_the_user_api(deployment):
    """production.md D: administration is apart from users. The Admin User is reached only through
    its own alias on the External API with its own credential; the gateway has no administration
    route, and no user credential reaches the Admin, through the gateway or directly."""
    import base64
    import json

    import httpx
    d = deployment
    call = {"op": "call", "key": "u-admin", "to": "root", "req": {"op": "grantAdmin"}}
    raw = base64.b64encode(json.dumps(call).encode()).decode()
    for token in (ALICE, BOB, "tok-carol"):
        assert httpx.post(f"{d.server.url}/v1/external/admin/inputs", json={"input": raw},
                          headers={"Authorization": f"Bearer {token}"}).status_code in (401, 403)
        assert httpx.get(f"{d.server.url}/v1/external/admin/data", headers={"Authorization": f"Bearer {token}"}).status_code in (401, 403)
        for path in ("/v1/admin", "/v1/external/admin/inputs", "/v1/sessions/admin/requests"):
            assert d.call("POST", path, token, {"key": "k", "op": "grantAdmin"})[0] in (401, 403, 404)
    results = httpx.get(f"{d.server.url}/v1/external/admin/data", headers={"Authorization": f"Bearer {d.admin_token}"})
    assert results.status_code == 200 and "u-admin" not in results.text  # nothing of the users' attempts


def test_a_principal_without_createSession_is_answered_403_at_once(deployment):
    """Found on the reference deployment: a principal the Provider would refuse got 202 and a session
    id that answered 404 forever. The gateway answers 403 at once, as for refused requests."""
    d = deployment
    assert d.call("POST", "/v1/sessions", "tok-carol") == (403, {"error": "forbidden"})  # authenticated, no grant
    assert d.call("POST", "/v1/sessions", "tok-dave")[0] == 202
