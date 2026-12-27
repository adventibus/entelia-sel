"""The User API's files (production.md D): a session's principal reads, writes, lists and deletes
files of their own workspace scope through the gateway (``op: file``). The Session relays the call
through its own scoped Workspace end, so the Workspace answers within that scope only; the answer
is committed in the session's request record and read from it."""

from __future__ import annotations

import base64
import json
import time

import pytest
from deployment import until
from fixtures.files import unversioned
from fixtures.pdf import document

ALICE, BOB = "tok-alice", "tok-bob"


def file(d, token: str, sid: str, key: str, **req) -> dict:
    status, body = d.post(token, sid, key, {"op": "file", **req})
    assert status == 202, (status, body)
    return d.done(token, sid, key)["result"]


def test_a_user_keeps_files_in_their_own_scope_through_the_session(deployment):
    d = deployment
    sid = d.session(ALICE)
    pdf = base64.b64encode(document(["uploaded"])).decode()
    assert "ok" in file(d, ALICE, sid, "w1", action="write", path="/users/alice/in/report.pdf", encoding="base64", data=pdf)
    assert "ok" in file(d, ALICE, sid, "w2", action="write", path="/users/alice/in/note.txt", text="hello")
    assert file(d, ALICE, sid, "l1", action="list", path="/users/alice/in") == {"ok": {"names": ["note.txt", "report.pdf"]}}
    assert unversioned(file(d, ALICE, sid, "r1", action="read", path="/users/alice/in/report.pdf", encoding="base64")) == {"ok": {"data": pdf}}
    assert unversioned(file(d, ALICE, sid, "r2", action="read", path="/users/alice/in/note.txt")) == {"ok": {"text": "hello"}}
    assert (d.dir / "ws" / "users" / "alice" / "in" / "report.pdf").read_bytes() == document(["uploaded"])
    # outside the principal's scope: refused by the Workspace, nothing written
    assert file(d, ALICE, sid, "w3", action="write", path="/users/bob/x.txt", text="no") == {"refused": {"why": "out_of_scope", "prefix": "/users/alice"}}
    assert not (d.dir / "ws" / "users" / "bob" / "x.txt").exists()
    assert file(d, ALICE, sid, "d1", action="delete", path="/users/alice/in/note.txt") == {"ok": {"deleted": True}}
    assert file(d, ALICE, sid, "s1", action="stat", path="/users/alice/in/note.txt") == {"refused": "not_found"}
    # malformed: refused at admission; a retry of a key answers the same
    assert file(d, ALICE, sid, "b1", action="chmod", path="/users/alice/in") == {"refused": "bad_request"}
    assert unversioned(file(d, ALICE, sid, "r1", action="read", path="/users/alice/in/report.pdf", encoding="base64")) == {"ok": {"data": pdf}}


def test_another_user_cannot_reach_a_sessions_files(deployment):
    d = deployment
    sid = d.session(ALICE)
    status, _ = d.post(BOB, sid, "x1",
                       {"op": "file", "action": "read", "path": "/users/alice/notes/plan.md"})
    assert status == 404  # not bob's session: the gateway does not submit it
    bobs = d.session(BOB)
    assert file(d, BOB, bobs, "x2", action="read", path="/users/alice/notes/plan.md") == {"refused": {"why": "out_of_scope", "prefix": "/users/bob"}}


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_conversations_history_is_its_archived_transcript_read_through_the_api(deployment):
    """History (production.md D): each Agent archives its conversation, a hash chain of events, in
    the principal's own workspace (``<home>/conversations/<session>/<c>/transcript``). It is durable where
    ``U``'s settled request records are not (T0′ drops them), and the user reads it with ``file``."""
    import json

    from entelia_agent.harness import transcript
    d = deployment
    sid = d.session(ALICE)
    post = lambda key, **b: (d.post(ALICE, sid, key, {**b}),  # noqa: E731
                             d.done(ALICE, sid, key)["result"])[1]
    c1 = d.open(ALICE, sid, "c1")
    said = [post(f"m{i}", op="message", conversation="c1", text=t)["ok"]["text"] for i, t in enumerate(["hello", "again"])]
    assert post("x", op="close", conversation="c1") is not None
    home = f"/users/alice/.entelia/conversations/{sid}/{c1}/transcript"
    names = file(d, ALICE, sid, "h0", action="list", path=home)["ok"]["names"]
    files = {n: file(d, ALICE, sid, f"h{i + 1}", action="read", path=f"{home}/{n}")["ok"]["text"] for i, n in enumerate(names)}
    events = transcript(files)
    users = [e["text"] for e in events if e["kind"] == "user"]
    answers = [e["text"] for e in events if e["kind"] == "answer"]
    assert users == ["hello", "again"] and answers == said, events
    assert all("prev" in json.loads(t) for t in files.values())  # the hash chain

    # another session of the same principal, the same label c1: its own conversation and history,
    # both whole (found by the reference deployment: one directory per key let two chains mix)
    sid2 = d.session(ALICE)
    post2 = lambda key, **b: (d.post(ALICE, sid2, key, {**b}),  # noqa: E731
                              d.done(ALICE, sid2, key)["result"])[1]
    c1b = d.open(ALICE, sid2, "c1")
    assert c1b != c1
    post2("m0", op="message", conversation="c1", text="other")
    for session, conv, want in ((sid, c1, ["hello", "again"]), (sid2, c1b, ["other"])):
        root = f"/users/alice/.entelia/conversations/{session}/{conv}/transcript"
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
    post = lambda key, **b: (d.post(ALICE, sid, key, {**b}),  # noqa: E731
                             d.done(ALICE, sid, key)["result"])[1]
    c0 = d.open(ALICE, sid, "c0")
    settings = {"limits": {"turn_tool_calls": 0}, "home": "/users/bob", "model_source": {"name": "other"}}
    assert "ok" in file(d, ALICE, sid, "s1", action="write", path="/users/alice/.entelia/settings.json", text=json.dumps(settings))
    c1 = d.open(ALICE, sid, "c1")
    out = post("m1", op="message", conversation="c1", text="sh echo hi")["ok"]
    # the user's limit: no tool call in a turn (agent.md II.5.4: the turn ends at the limit, its reason named)
    assert (out["text"], out["status"], out["reason"]) == ("too many tool calls", "limit", "turn_tool_calls"), out
    [u] = [x for _, t, x, _ in d.states() if t == "std.session"]
    by_key = {r.get("key"): r for r in u["requests"].values()}
    assert by_key["c0"]["settings"] == {} and by_key["c1"]["settings"] == {"limits": {"turn_tool_calls": 0}}
    homes = sorted(x["home"] for _, t, x, _ in d.states() if t == "std.agent")
    assert homes == sorted(f"/users/alice/.entelia/conversations/{sid}/{c}" for c in (c0, c1))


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
    post = lambda key, **b: (d.post(ALICE, sid, key, {**b}),  # noqa: E731
                             d.done(ALICE, sid, key)["result"])[1]
    c1 = d.open(ALICE, sid, "c1")
    answer = post("m1", op="message", conversation="c1", text="hello")["ok"]["text"]
    r = httpx.get(f"{d.gateway_url}/v1/sessions/{sid}/stream?from=0&wait=5", headers={"Authorization": f"Bearer {ALICE}"})
    assert r.status_code == 200 and r.headers["content-type"] == "text/event-stream"
    events = [json.loads(line[len("data: "):]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert events and all(e["committed"] is False and e["conversation"] == c1 for e in events)
    assert "".join(e.get("delta", "") for e in events) == answer and events[-1].get("end") is True
    assert httpx.get(f"{d.gateway_url}/v1/sessions/{sid}/stream", headers={"Authorization": "Bearer tok-bob"}).status_code == 404
    forged = httpx.post(f"{d.gateway_url}/v1/streams", headers={"Authorization": "Bearer " + "0" * 64},
                        json={"ref": f"stream:{sid}", "turn": 0, "n": 99, "delta": "forged"})
    assert forged.status_code == 401
    [a] = [x for _, t, x, _ in d.states() if t == "std.agent"]
    assert a["stream"] == f"stream:{sid}:{c1}"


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


def test_stream_ids_are_a_sequence_and_a_reader_behind_the_buffer_is_told_the_gap(monkeypatch):
    """Directive F.2 #4. Delta ids are the session's own counter, never positions in the bounded
    buffer: past ``STREAM_KEEP`` deltas, a reader at its last id gets exactly the next ones, and one
    behind the buffer gets a ``gap`` first. The session is read from the Engine at most every few
    seconds, not at every delta."""
    import threading
    from entelia_session import gateway as gw
    from entelia_std import credentials, stream
    g = object.__new__(gw.Gateway)
    import time
    g.cfg, g.streams, g.stream_seq, g.stream_known, g.stream_cv = {}, {}, {}, {}, threading.Condition()
    g.stream_last, g.stream_swept = {}, time.monotonic()
    g.STREAM_KEEP = 5
    reads = []
    sid = "abcdef12"
    g.aliases = {sid: f"session.{sid}-0"}  # known from the Provider's record
    monkeypatch.setattr(gw.Gateway, "data", lambda self, alias: reads.append(alias) or ("x", ("std.session", {"session": sid})))
    monkeypatch.setattr(gw.Gateway, "session_state", lambda self, s, p: {} if p == "alice" else None)
    monkeypatch.setattr(credentials, "secret", lambda name, cfg=None: "k" * 32)
    ref = f"stream:{sid}"
    bearer = stream.credential("k" * 32, ref)
    for n in range(12):
        assert g.stream_post(bearer, {"ref": ref, "turn": 0, "n": n, "delta": f"d{n}"}) == (202, {})
    assert len(reads) == 1  # one read of the session for twelve deltas
    got = g.stream_events("alice", sid, 9, 0)
    assert [e["id"] for e in got] == [9, 10, 11] and [e["delta"] for e in got] == ["d9", "d10", "d11"]
    behind = g.stream_events("alice", sid, 2, 0)
    assert behind[0] == {"id": 2, "gap": {"from": 2, "to": 7}, "next": 7, "committed": False}
    assert [e["id"] for e in behind[1:]] == [7, 8, 9, 10, 11]
    assert g.stream_events("alice", sid, 12, 0) == []  # nothing new yet: an empty wait, not a gap
    assert g.stream_events("bob", sid, 0, 0) is None


def test_the_gateway_bounds_request_bodies_and_requests_at_once():
    import httpx
    """Directive finding #10: a body over ``max_body_bytes`` is refused 413 without being read; a
    request over ``max_concurrent_requests`` at once is answered 503 ``busy`` at once."""
    import threading
    from entelia_session import gateway as gw
    g = object.__new__(gw.Gateway)
    g.max_body, g.slots, g.cfg = 1024, threading.BoundedSemaphore(2), {"request_timeout_s": 1}
    g.route = lambda method, path, bearer, body: (200, {"echo": len(json.dumps(body))})
    http = g.server(port=0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{http.server_address[1]}/v1/anything"
    try:
        assert httpx.post(url, json={"x": "a" * 100}).status_code == 200
        r = httpx.post(url, content=b"{" + b" " * 4096 + b"}", headers={"Content-Type": "application/json"})
        assert r.status_code == 413 and r.json() == {"error": "too_large", "max_body_bytes": 1024}
        assert g.slots.acquire() and g.slots.acquire()  # every slot taken by requests under way
        r = httpx.post(url, json={})
        assert r.status_code == 503 and r.json() == {"error": "busy"} and r.headers["Retry-After"] == "1"
        g.slots.release()
        g.slots.release()
        assert httpx.post(url, json={}).status_code == 200
        # F.3 audit: clients that announce a body and never send it give their slots back
        import socket
        import time
        stalled = []
        for _ in range(2):
            c = socket.create_connection(http.server_address)
            c.sendall(b"POST /v1/anything HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\n")
            stalled.append(c)
        time.sleep(0.3)
        assert httpx.post(url, json={}).status_code == 503  # both slots held, for now
        time.sleep(1.5)  # past request_timeout_s
        assert httpx.post(url, json={}).status_code == 200
        for c in stalled:
            c.close()
    finally:
        http.shutdown()


def test_asking_about_made_up_sessions_leaves_no_alias_token_behind(tmp_path):
    """F.3 audit: the gateway mints an alias token to ask the Engine about a session. For an alias
    the Engine does not know (404) the token is dropped again, file and cache, so made-up ids grow
    nothing; a token file is owner-only."""
    import threading
    from types import SimpleNamespace

    from entelia_session import gateway as gw
    g = object.__new__(gw.Gateway)
    g.lock, g.tokens, g.alias_dir, g.journal, g.pending = threading.Lock(), {}, tmp_path, {}, {}
    known = "session.aaaaaaaa"
    g.http = SimpleNamespace(get=lambda url, headers: SimpleNamespace(
        status_code=200 if f"/{known}/" in url else 404,
        json=lambda: {"generation": 0, "journal_length": 1, "data": ""}))
    for i in range(50):
        assert g.data(f"session.{i:08d}") is None
    assert g.tokens == {} and list(tmp_path.iterdir()) == []
    g.data(known)
    assert list(g.tokens) == [known] and (tmp_path / known).stat().st_mode & 0o077 == 0


def test_idle_streams_are_dropped_and_an_ended_sessions_numbers_are_never_reused(monkeypatch):
    """Directive finding #10: the gateway's stream state is bounded by the recently active
    sessions. An idle live session keeps its sequence (its next delta goes on from it, a reader
    behind is told the gap); an ended one loses everything, as it can post nothing again."""
    import threading
    import time
    from entelia_session import gateway as gw
    from entelia_std import credentials, stream
    g = object.__new__(gw.Gateway)
    g.cfg, g.streams, g.stream_seq, g.stream_known, g.stream_cv = {}, {}, {}, {}, threading.Condition()
    g.stream_last, g.stream_swept = {}, 0.0
    g.STREAM_IDLE_S, g.STREAM_SWEEP_S, g.STREAM_RECHECK_S = 0.0, 0.0, 0.0
    live = {"aaaaaaaa", "bbbbbbbb"}
    monkeypatch.setattr(gw.Gateway, "session_exists", lambda self, sid: sid in live)
    monkeypatch.setattr(gw.Gateway, "session_state", lambda self, s, p: {})
    monkeypatch.setattr(credentials, "secret", lambda name, cfg=None: "k" * 32)

    def post(sid, n):
        ref = f"stream:{sid}"
        return g.stream_post(stream.credential("k" * 32, ref), {"ref": ref, "turn": 0, "n": n, "delta": "d"})
    for n in range(3):
        assert post("aaaaaaaa", n) == (202, {}) and post("bbbbbbbb", n) == (202, {})
    live.discard("bbbbbbbb")  # b ended
    time.sleep(0.01)
    g.stream_sweep()
    assert g.streams == {} and g.stream_last == {}
    assert g.stream_seq == {"aaaaaaaa": 3}  # the live one keeps its sequence, the ended one is gone
    assert post("aaaaaaaa", 3) == (202, {})
    assert [e["id"] for e in g.stream_events("alice", "aaaaaaaa", 3, 0)] == [3]
    assert g.stream_events("alice", "aaaaaaaa", 0, 0)[0]["gap"] == {"from": 0, "to": 3}
    assert post("bbbbbbbb", 3) == (404, {"error": "unknown_session"})


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_sessions_files_and_history_outlive_it_and_a_new_session_reads_them(deployment):
    """Gate item 14: what a session wrote to the user's workspace (a command's output through the
    Sandbox, a file through the API, the conversation's archived transcript) is kept after the
    session ends; the ended session is gone; a new session of the same user reads all of it, both
    through the API and through its Agent's tools."""
    from entelia_agent.harness import transcript
    d = deployment
    sid = d.session(ALICE)

    def poster(s):
        return lambda key, **b: (d.post(ALICE, s, key, {**b}),
                                 d.done(ALICE, s, key)["result"])[1]
    post = poster(sid)
    c1 = d.open(ALICE, sid, "c1")
    assert post("m1", op="message", conversation="c1", text="sh echo from-the-sandbox > kept.txt")["ok"]["text"] \
        == "the model gave no answer"  # the script answers the command's output: none
    assert file(d, ALICE, sid, "w1", action="write", path="/users/alice/notes/kept.md", text="from the api")["ok"] is not None
    assert post("e1", op="end") == {"ok": {}}
    status, got = d.call("GET", f"/v1/sessions/{sid}", ALICE)
    assert status == 200 and got["ended"] is True and got["ready"] is False, got  # over: no new work
    assert d.post(ALICE, sid, "m2", {"op": "message", "conversation": "c1", "text": "sh true"}) == (409, {"error": "ended"})

    sid2 = d.session(ALICE)
    assert file(d, ALICE, sid2, "r1", action="read", path="/users/alice/kept.txt")["ok"]["text"] == "from-the-sandbox\n"
    assert file(d, ALICE, sid2, "r2", action="read", path="/users/alice/notes/kept.md")["ok"]["text"] == "from the api"
    root = f"/users/alice/.entelia/conversations/{sid}/{c1}/transcript"
    names = file(d, ALICE, sid2, "l1", action="list", path=root)["ok"]["names"]
    events = transcript({n: file(d, ALICE, sid2, f"t{i}", action="read", path=f"{root}/{n}")["ok"]["text"]
                         for i, n in enumerate(names)})
    assert [e["text"] for e in events if e["kind"] == "user"] == ["sh echo from-the-sandbox > kept.txt"], events
    post2 = poster(sid2)
    d.open(ALICE, sid2, "c1")
    assert post2("m1", op="message", conversation="c1", text="sh cat kept.txt notes/kept.md")["ok"]["text"] == \
        "from-the-sandbox\nfrom the api"


@pytest.mark.worker_config({"max_request_bytes": 2 << 20})
def test_a_session_filled_at_once_refuses_visibly_goes_on_and_ends(deployment):
    """R9 on the Engine itself: more files at once than one commit could carry. What has no room is
    told, at the gateway or by its status; the rest is done; the session goes on, and ends. (With an
    Engine limit of 2 MiB: every bound follows from it, and the history stays small.) No Worker ever made a commit the Engine refuses."""
    d = deployment
    sid = d.session(ALICE)
    text = "x" * (96 << 10)
    write = lambda key: d.post(ALICE, sid, key, {"op": "file", "action": "write", "path": f"/users/alice/{key}", "text": text})  # noqa: E731
    over = lambda key: until(lambda: (r := d.request(ALICE, sid, key)).get("status") in ("done", "refused") and r, what=key)  # noqa: E731
    told: dict = {}
    for n in range(8):
        status, body = write(f"w{n}")
        assert (status, body) == (429, {"error": "quota"}) or status == 202, (status, body)
        told[f"w{n}"] = "refused" if status == 429 else None
    for key in [k for k, v in told.items() if v is None]:
        r = over(key)
        told[key] = r["status"]
        assert r["status"] == "done" and "ok" in r["result"] or r.get("reason") == "quota", r
    assert set(told.values()) == {"done", "refused"}, told
    assert write("again")[0] == 202 and "ok" in d.done(ALICE, sid, "again")["result"]
    assert d.release(ALICE, sid)[0] == 202
    assert d.post(ALICE, sid, "e", {"op": "end"})[0] == 202
    assert d.done(ALICE, sid, "e")["result"] == {"ok": {}}
    assert not any("exceeds" in p.read_text(errors="replace") for p in d.dir.glob("*.log"))


def test_a_user_finds_who_they_are_and_their_own_sessions(deployment):
    """``GET /v1/me`` and ``GET /v1/sessions``: an application started on another device finds the
    caller's sessions without remembering them; never another user's, nor one that has gone."""
    d = deployment
    get = lambda token, path: d.call("GET", path, token)  # noqa: E731
    assert get(ALICE, "/v1/me") == (200, {"principal": "alice", "home": "/users/alice/.entelia"})
    assert get("wrong", "/v1/me")[0] == get("wrong", "/v1/sessions")[0] == 401
    a1, a2, b = d.session(ALICE), d.session(ALICE), d.session(BOB)
    listed = lambda token: {s["session"]: (s["ready"], s["ended"])  # noqa: E731
                            for s in get(token, "/v1/sessions")[1]["sessions"]}
    assert listed(ALICE) == {a1: (True, False), a2: (True, False)}
    assert listed(BOB) == {b: (True, False)}
    assert d.post(ALICE, a1, "end", {"op": "end"})[0] == 202
    d.done(ALICE, a1, "end")
    assert listed(ALICE) == {a1: (False, True), a2: (True, False)}  # it still answers, and takes no new work
    d.release(ALICE, a1)
    deadline = time.monotonic() + 200  # an idle executor is offered every 60 s, and the end takes a few commits
    while a1 in listed(ALICE) and time.monotonic() < deadline:
        time.sleep(0.5)
    assert listed(ALICE) == {a2: (True, False)}


def test_the_session_adds_to_a_targets_initialization_only_what_its_definition_names():
    """A target is given ``home``, ``descs``, ``once`` and ``stream`` only if its definition names them in
    ``session_fields``: never because its ``init`` has a field called ``home``. A type of one's own with a ``home``
    of its own gets it unchanged, and no user settings file is looked for under it."""
    from entelia_session.state import SessionState
    from entelia_session.user import agent_init, settings_path
    own = {"type": "app.agent", "init": {"home": "/data/app", "root": "/r"}, "overrides": {"limits": {"type": "object"}}}
    s = SessionState(session="s1", descs={"workspace": {"kind": "workspace"}}, target=own)
    assert agent_init(s, "c1", "task") == {"home": "/data/app", "root": "/r"}
    assert settings_path(own) is None
    standard = {**own, "type": "std.agent", "session_fields": ["home", "descs", "once", "stream"]}
    s.target = standard
    assert agent_init(s, "c1", "task") == {"home": "/data/app/conversations/s1/c1", "root": "/r",
                                           "descs": {"workspace": {"kind": "workspace"}}, "once": True,
                                           "stream": "stream:s1:c1"}
    assert settings_path(standard) == "/data/app/settings.json"
    s.target = {"type": "app.agent", "init": {"root": "/r"}, "session_fields": ["descs", "home"]}
    assert agent_init(s, "c1", "open") == {"root": "/r", "descs": {"workspace": {"kind": "workspace"}}}  # no home to put it under


def test_the_session_gateway_has_no_oauth_route():
    """session.md change 4: the session gateway carries no service's internals; an OAuth callback is Auth's own. A
    browser's redirect to the old route is an unauthenticated request like any other: nothing is exchanged."""
    from entelia_session import gateway as gw
    assert not hasattr(gw.Gateway, "oauth_callback")
    g = object.__new__(gw.Gateway)
    g.principal = lambda bearer: None
    assert g.route("GET", "/v1/oauth/callback?code=c&state=s", None, {}) == (401, {"error": "unauthorized"})
