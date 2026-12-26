"""End to end (docs/plans/milestone-2.md, scenario 5-a and its negative cases): a user authenticates
at the gateway, gets a Session, asks the Agent to work with a Model, a Workspace, a Sandbox, an MCP
tool with a credential reference and a question to the user, and observes the result; other users
see nothing of it; secrets never enter committed data. The server's whole history is checked on the
oracle when each test ends (the SDK's fixtures)."""

from __future__ import annotations

import base64
import json
import httpx
import re

import pytest
from deployment import PLAN, SECRET, secret_leaks, until
from entelia_agent import harness

ALICE, BOB, CAROL, DAVE, ERIN = "tok-alice", "tok-bob", "tok-carol", "tok-dave", "tok-erin"


def answer(d, token, sid, key, text):
    """Answers the session's open prompt, named by the identity the gateway lists."""
    prompt = d.prompted(token, sid)["prompts"][-1]["prompt"]
    return d.respond(token, sid, prompt, key, text)


def direct(d, principal, sid, body):
    """An input with a valid assertion for ``principal``, submitted to the User executor directly
    (past the gateway's own checks): only the executor's BoundAuthorized stands in the way."""
    from entelia_std import authz
    [alias] = [f.name for f in (d.server.dir / "aliases").glob(f"session.{sid}-*")]  # session.<id>-<n> (session.md E3)
    issuer = authz.LocalIdentity({"assertion_key_file": str(d.dir / "assertion.key")})
    raw = json.dumps({**body, "assertion": issuer.mint(principal, alias)}).encode()
    tok = (d.server.dir / "aliases" / alias).read_text()
    import httpx
    r = httpx.post(f"{d.server.url}/v1/external/{alias}/inputs", json={"input": base64.b64encode(raw).decode()},
                   headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code in (200, 201, 202), r.text
    d.record_input(alias, r.json(), json.loads(raw))


def placed(d, token, sid, key, body):
    """``body`` numbered in the lane of ``token``'s client (reserved as needed), for ``direct``."""
    c = d.client(token, sid)
    lane = c.lane(c.kind(body))
    c.sent[key] = (lane[0], lane[1])
    lane[1] += 1
    return {**body, "key": key, "lane": c.sent[key][0], "seq": c.sent[key][1]}


def user_state(d, sid):
    return next(x for _, t, x, _ in d.states() if t == "std.session" and x["session"] == sid)


def test_session_task_with_every_service(deployment):
    d = deployment
    sid = d.session(ALICE)
    status, _ = d.post(ALICE, sid, "t1",
                       {"text": "summarize /users/alice/notes/plan.md"})
    assert status == 202

    # the Agent's question reaches Alice through her User executor's committed data
    prompts = until(lambda: d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"], what="a prompt")
    assert prompts[0]["question"].startswith("Summarize /users/alice/notes/plan.md")
    assert prompts[0]["kind"] == "question" and prompts[0]["conversation"] == d.request(ALICE, sid, "t1")["conversation"]
    assert not str(prompts[0]["prompt"]).isdigit()  # its channel's name, not a position
    status, _ = answer(d, ALICE, sid, "r1", "yes")
    assert status == 202
    resolved = {"ok": {"answer": "yes", "by": "alice"}}
    assert d.done(ALICE, sid, "r1")["result"] == resolved

    # SEL10: the prompt is resolved once; a responder in A answering again changes nothing: never
    # dispatched, it has no result, and observes the recorded resolution; so do the observers
    pid = prompts[0]["prompt"]
    again = d.respond(ALICE, sid, pid, "r2", "no")
    assert again[0] == 202, again
    late = d.observed(ALICE, sid, "r2")
    assert late["status"] == "accepted" and "result" not in late, late
    assert late["observation"] == {"status": "already_resolved", "resolution": resolved["ok"]}, late
    [seen] = d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"]
    assert seen["status"] == "resolved" and seen["answer"] == "yes" and seen["by"] == "alice", seen

    result = d.done(ALICE, sid, "t1")
    text = result["result"]["ok"]["text"]
    assert text.startswith(PLAN.splitlines()[0]), text
    assert "lines: 3" in text and f"words: {len(PLAN.split())}" in text and "style: yes" in text, text

    # the deduplicated MCP call carried its call's idempotency key
    calls = [json.loads(r) for r in (d.dir / "mcp.log").read_text().splitlines()]
    assert len(calls) == 1 and len(calls[0]["key"]) == 64, calls

    # the non-repeatable command ran once
    runs = (d.dir / "sandbox.log").read_text().splitlines()
    assert [json.loads(r)["argv"] for r in runs] == [["wc", "-l", "plan.md"]]

    # a retry (the same seq and request) changes nothing; another request under its seq conflicts,
    # and the first request's result stays readable
    lane, seq = d.client(ALICE, sid).placed("t1")
    first = {"op": "task", "key": "t1", "lane": lane, "seq": seq}
    assert d.client(ALICE, sid).raw({**first, "text": "summarize /users/alice/notes/plan.md"})[0] == 202
    assert d.client(ALICE, sid).raw({**first, "text": "something else"})[0] == 202
    r = until(lambda: (r := d.request(ALICE, sid, "t1")).get("conflict") and r, what="conflict")
    assert r["status"] == "done" and "ok" in r["result"], r
    assert len([e for e in user_state(d, sid)["requests"].values() if e.get("key") == "t1"]) == 1

    # Bob: his own session; nothing of Alice's is visible to him; his scope excludes her files
    bob = d.session(BOB)
    assert d.call("GET", f"/v1/sessions/{sid}", BOB)[0] == 404
    assert d.call("GET", f"/v1/sessions/{sid}/requests/t1", BOB)[0] == 404
    assert d.post(BOB, sid, "x", {"text": "hi"})[0] == 404
    d.post(BOB, bob, "b1", {"text": "summarize /users/alice/notes/plan.md"})
    out = d.done(BOB, bob, "b1")["result"]["ok"]["text"]
    assert "cannot read" in out and "out_of_scope" in out, out

    # the contract checkers (run on every history at teardown) see each session's members
    from entelia_conformance import checks
    final = d.history()[-1]
    members = checks.sessions(final)
    kinds = {(p, final.states[c][0]) for c, p in members.items()}
    for p in ("alice", "bob"):
        assert {(p, "std.session"), (p, "std.registry"), (p, "std.ui")} <= kinds, kinds
    # a one-shot task's Agent ended after answering (production.md B: owning nothing, by term);
    # its transcript is in Alice's workspace, one file per event
    assert not any(t == "std.agent" for _, t, _, _ in d.states()), "an Agent outlived its task"
    events = transcript(d, "alice", d.conversation(ALICE, sid, "t1"))
    assert [e["kind"] for e in events][0] == "user" and events[-1]["kind"] == "answer"

    # H_cred: no secret in the journal, the committed data, or the inbox
    snapshot = d.server.admin().snapshot() if hasattr(d.server.admin(), "snapshot") else None
    blob = json.dumps(snapshot, default=str) if snapshot is not None else ""
    for f in ("state.db", "state.db-wal"):
        p = d.server.dir / f
        if p.exists():
            blob += p.read_bytes().decode("latin-1")
    for secret in (SECRET, ALICE, BOB, (d.dir / "assertion.key").read_text()):
        assert secret not in blob, f"a secret in the store: {secret[:6]}…"


def test_unauthenticated_and_unauthorized(deployment):
    """BoundAuthorized (SEL7.3, SEL-2): authentication alone admits nothing. An unauthenticated
    caller, a principal without ``Allow`` for the request, and a valid credential of another
    principal are refused; none of their requests is committed."""
    d = deployment
    assert d.call("POST", "/v1/sessions", "nobody")[0] == 401
    # authenticated, not allowed createSession: the gateway answers 403 at once ...
    assert d.call("POST", "/v1/sessions", CAROL) == (403, {"error": "forbidden"})
    # ... and past it, the Provider refuses her input itself (BoundAuthorized): nothing made for it
    from entelia_std import authz
    sid = "c0ffee0000000001"
    issuer = authz.LocalIdentity({"assertion_key_file": str(d.dir / "assertion.key")})
    raw = json.dumps({"op": "createSession", "session": sid, "assertion": issuer.mint("carol", "sessions", session=sid)})
    import httpx
    r = httpx.post(f"{d.server.url}/v1/external/sessions/inputs", json={"input": base64.b64encode(raw.encode()).decode()},
                   headers={"Authorization": f"Bearer {(d.server.dir / 'aliases' / 'sessions').read_text()}"})
    assert r.status_code in (200, 201, 202), r.text
    alice = d.session(ALICE)  # a later session is created: Carol's input was taken, nothing made for it
    assert alice != sid
    assert d.call("GET", f"/v1/sessions/{sid}", CAROL)[0] == 404

    # Dave has a session but no Allow for any request in it: refused at the gateway, and by U
    dave = d.session(DAVE)
    assert d.post(DAVE, dave, "d1", {"text": "hi"})[0] == 403
    direct(d, "dave", dave, {"op": "task", "key": "d2", "text": "hi"})
    # Bob's valid credential on Alice's session (allowed tasks in general, not hers)
    direct(d, "bob", alice, {"op": "task", "key": "b1", "text": "summarize /users/alice/notes/plan.md"})
    until(lambda: user_state(d, dave)["refused"] == 1 and user_state(d, alice)["refused"] == 1, what="refused")
    assert user_state(d, dave)["requests"] == {} and user_state(d, alice)["requests"] == {}
    assert d.request(DAVE, dave, "d2")["status"] == "unknown"


def test_delegation(deployment):
    """A delegation (SEL7.3 I4): Alice lets Bob respond in her session. Bob then sees and answers
    her prompts, but may not submit tasks (outside the scope), nor delegate further; Carol sees
    nothing. Bob's answer reaches the Agent with Bob as the responder. Bob numbers his answers in
    his own lane, so the delegation names ``reserve`` too (R7)."""
    d = deployment
    sid = d.session(ALICE)
    assert d.call("GET", f"/v1/sessions/{sid}", BOB)[0] == 404
    d.post(ALICE, sid, "g1", {"op": "delegate", "to": "bob", "scope": ["respond", "reserve"]})
    assert d.done(ALICE, sid, "g1")["result"] == {"ok": {}}
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    assert answer(d, BOB, sid, "r1", "from bob")[0] == 202
    text = d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    assert "style: from bob" in text, text
    # the UI's record of the answer, from the history: once the Agent has ended and returned its
    # end, the UI closes that channel and forgets its settled entries (Returned)
    answered = {(e["via"]["chan"].__repr__(), e["key"]): e["out"]["ok"]["by"] for snap in d.history() for _, (t, x) in snap.states.items()
                if t == "std.ui" for e in x["record"] if e["st"] == "done"}
    assert list(answered.values()) == ["bob"]

    assert d.request(BOB, sid, "t1")["status"] == "unknown"  # Alice's task: not Bob's to see
    assert d.post(BOB, sid, "b1", {"text": "hi"})[0] == 403  # outside his scope: the gateway's answer
    assert d.post(BOB, sid, "b2",
                  {"op": "delegate", "to": "carol", "scope": ["respond"]})[0] == 403  # no Allow
    # past the gateway, in a work lane of his own: U refuses both itself (BoundAuthorized)
    direct(d, "bob", sid, placed(d, BOB, sid, "b3", {"op": "delegate", "to": "carol", "scope": ["respond"]}))
    direct(d, "bob", sid, placed(d, BOB, sid, "b4", {"op": "task", "text": "hi"}))
    until(lambda: user_state(d, sid)["refused"] == 2, what="Bob's task and delegation refused")
    assert not {"b3", "b4"} & {e.get("key") for e in user_state(d, sid)["requests"].values()}
    assert user_state(d, sid)["delegations"] == [{"to": "bob", "scope": ["reserve", "respond"]}]
    assert d.call("GET", f"/v1/sessions/{sid}", CAROL)[0] == 404


def test_worker_lost_during_a_nonrepeatable_run(deployment):
    """H_NR (milestone-2.md 2-b, 5-b; production.md decision 1): every Worker is killed while the
    Sandbox command is under way. The replacement does not run it again: it answers ``uncertain``.
    The Model asks for the same command again; the Agent does not make it (an uncertain effect is
    never repeated automatically) and the task's answer reports the uncertain call."""
    d = deployment
    hold = d.dir / "hold"
    hold.write_text("")
    sid = d.session(ALICE)
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    log = d.dir / "sandbox.log"
    until(lambda: log.exists() and log.read_text().strip(), what="the run started")
    for name in list(d.workers):  # every pool's Worker
        d.kill_worker(name)
    hold.unlink()
    d.start_pools(generation=2)  # their replacements
    answer(d, ALICE, sid, "r1", "no")
    ok = d.done(ALICE, sid, "t1")["result"]["ok"]
    assert "lines: ?" in ok["text"], ok
    assert [u["what"]["tool"] for u in ok["unknown"]] == ["sandbox__run"] and ok["unknown"][0]["what"]["op"] == "run", ok
    runs = [json.loads(r) for r in log.read_text().splitlines()]
    assert len(runs) == 1, runs  # started once, never again
    from entelia_agent.harness import UNCERTAIN_NOTE
    told = {"uncertain": UNCERTAIN_NOTE}  # the model is told to ask the user
    outs = [e["content"] for e in transcript(d, "alice", d.conversation(ALICE, sid, "t1")) if e["kind"] == "result"
            and e["content"] in (told, {"refused": "uncertain_not_repeated"})]
    assert outs == [told, {"refused": "uncertain_not_repeated"}], outs


def transcript(d, principal: str, conversation: str) -> list[dict]:
    """A conversation's archived transcript (docs/spec/agent.md §5.4), from the storage backend."""
    [root] = (d.dir / "ws" / "users" / principal / ".entelia" / "conversations").glob(f"*/{conversation}/transcript")
    return harness.transcript({f.name: f.read_text() for f in root.glob("*.json")})  # the test's one session


def test_restore_shows_the_retained_state(deployment):
    """A restore (milestone-2.md 5-c) to before the user's answer: the gateway shows the request
    dispatched, not done, and the question open again; the files and the command's run are not
    undone. Answering again completes the task."""
    d = deployment
    sid = d.session(ALICE)
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    before = d.prompted(ALICE, sid)["journal_length"]
    answer(d, ALICE, sid, "r1", "yes")
    d.done(ALICE, sid, "t1")
    d.server.admin().restore(before)
    r = d.request(ALICE, sid, "t1")
    assert r["status"] == "dispatched" and r["journal_length"] >= before, r
    prompts = d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"]
    assert prompts and prompts[0]["status"] == "pending", prompts
    assert len((d.dir / "sandbox.log").read_text().splitlines()) == 1  # not undone, not repeated
    answer(d, ALICE, sid, "r2", "after restore")
    assert "style: after restore" in d.done(ALICE, sid, "t1")["result"]["ok"]["text"]


def test_stale_response_after_restore(deployment):
    """A prompt's identity is its channel ι (SEL10), never reused (CEM G3). A restore to before
    the task drops the prompt; the task is submitted again and asks a new question. A response
    the user's old screen sends for the dropped prompt names no prompt in the record and is
    refused; it never answers the new question."""
    d = deployment
    sid = d.session(ALICE)
    start = d.request(ALICE, sid, "none")["journal_length"]
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    old = d.prompted(ALICE, sid)["prompts"][0]["prompt"]
    d.server.admin().restore(start)
    assert d.request(ALICE, sid, "t1")["status"] == "unknown"
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    new = d.prompted(ALICE, sid)["prompts"]
    assert [p["prompt"] for p in new] != [old], (new, old)
    d.respond(ALICE, sid, old, "stale", "stale")
    assert d.done(ALICE, sid, "stale")["result"] == {"refused": "unknown_prompt"}
    assert d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"][0]["status"] == "pending"
    answer(d, ALICE, sid, "r1", "fresh")
    assert "style: fresh" in d.done(ALICE, sid, "t1")["result"]["ok"]["text"]


def admin_call(d, body):
    """A call by the administrator's User executor (exposed as ``admin``), and its result."""
    import httpx
    from entelia_std.protocol import state_of
    tok = (d.server.dir / "aliases" / "admin").read_text()
    raw = base64.b64encode(json.dumps(body).encode()).decode()
    httpx.post(f"{d.server.url}/v1/external/admin/inputs", json={"input": raw},
               headers={"Authorization": f"Bearer {tok}"}).raise_for_status()

    def result():
        r = httpx.get(f"{d.server.url}/v1/external/admin/data", headers={"Authorization": f"Bearer {tok}"})
        return state_of(r.json()["data"])[1]["results"].get(body["key"])
    return until(result, 60, body["key"])


def test_each_session_has_its_own_sandbox(deployment):
    """SEL12, SEL-21: no Sandbox is shared between sessions, nor between the Agents of one by default
    (programs.md §10): each Agent makes its own through its ``provider:sandbox`` binding and binds it,
    through its handover end, to a Workspace end of the session's principal; the Sandbox the registry
    ``root`` names is a provider, and a Sandbox made through it is bound to nothing (found by review:
    a shared Sandbox could be made to run over another caller's Workspace end)."""
    d = deployment
    s1, s2 = d.session(ALICE), d.session(ALICE)
    for sid in (s1, s2):
        d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
        d.prompted(ALICE, sid)
    sandboxes = {cre: x for cre, t, x, _ in d.states() if t == "std.sandbox"}
    assert len(sandboxes) == 2 and all(x["ws"] is not None for x in sandboxes.values()), sandboxes
    assert len({json.dumps(x["ws"], sort_keys=True) for x in sandboxes.values()}) == 2  # each bound to its own end
    runs = [[e for e in x["record"] if e["job"]["req"]["op"] == "run"] for x in sandboxes.values()]
    assert all(len(r) == 1 and r[0]["out"]["ok"]["stdout"]["text"].split()[0] == "3" for r in runs), runs  # each its own run
    admin_call(d, {"op": "call", "key": "lk", "to": "root", "req": {"op": "lookup", "name": "sandbox"}})
    made = admin_call(d, {"op": "call", "key": "sb", "to": "lk", "req": {"op": "prov", "type": "std.sandbox", "def": {}}})
    assert "ok" in made, made
    out = admin_call(d, {"op": "call", "key": "run", "to": "sb", "req": {"op": "run", "argv": ["cat", "notes/plan.md"]}})
    assert out == {"refused": "unbound"}, out


def test_create_session_needs_an_assertion_for_that_session(deployment):
    """The gateway's assertion names the session it was minted for; one minted for another
    session is refused (found by review: the claim was minted and never checked)."""
    import httpx
    from entelia_std import authz
    d = deployment
    issuer = authz.LocalIdentity({"assertion_key_file": str(d.dir / "assertion.key")})
    tok = (d.server.dir / "aliases" / "sessions").read_text()

    def create(sid, claim):
        raw = json.dumps({"op": "createSession", "session": sid,
                          "assertion": issuer.mint("alice", "sessions", session=claim)}).encode()
        r = httpx.post(f"{d.server.url}/v1/external/sessions/inputs", json={"input": base64.b64encode(raw).decode()},
                       headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code in (200, 201, 202), r.text

    def provider():
        return next(x for _, t, x, _ in d.states() if t == "std.sessions")
    create("aaaaaaaa1", "bbbbbbbb2")
    until(lambda: provider()["refused"] >= 1, what="the mismatched assertion refused")
    assert "aaaaaaaa1" not in provider()["sessions"]
    create("cccccccc3", "cccccccc3")
    until(lambda: "cccccccc3" in provider()["sessions"], what="the matching one taken")


def test_principals_are_one_path_segment():
    from entelia_session.provider import PRINCIPAL
    assert all(PRINCIPAL.match(p) for p in ("alice", "a.b", "alice@example.com", "x-1"))
    assert not any(PRINCIPAL.match(p) for p in ("..", ".", "", "alice/x", "a b", "x" * 129))



@pytest.mark.sandbox("container")
@pytest.mark.storage("s3")
def test_a_task_runs_in_a_container_over_a_workspace_on_s3(deployment):
    """C2 + C3 in one deployment, by Worker configuration only: the Workspace on S3 (MinIO), the
    Sandbox's non-repeatable run in a container that sees the session's scope copied from the
    bucket. No program changed."""
    d = deployment
    sid = d.session(ALICE)
    status, _ = d.post(ALICE, sid, "t1",
                       {"text": "summarize /users/alice/notes/plan.md"})
    assert status == 202
    until(lambda: d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"], what="a prompt")
    pid = d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"][0]["prompt"]
    assert answer(d, ALICE, sid, "r1", "yes")[0] == 202
    text = d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    assert "lines: 3" in text, text  # wc -l plan.md, in the container, on the bucket's copy
    runs = (d.dir / "sandbox.log").read_text().splitlines()
    assert [json.loads(r)["argv"] for r in runs] == [["wc", "-l", "plan.md"]]
    assert pid



@pytest.mark.mcp("http")
def test_a_task_calls_an_mcp_server_over_streamable_http(deployment):
    """C4 in a deployment, by Worker configuration only: the session's task calls the MCP server
    over Streamable HTTP (the official SDK's server), with the user's credential as a Bearer token
    and the call's idempotency key; no program changed."""
    d = deployment
    sid = d.session(ALICE)
    status, _ = d.post(ALICE, sid, "t1",
                       {"text": "summarize /users/alice/notes/plan.md"})
    assert status == 202
    until(lambda: d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"], what="a prompt")
    assert answer(d, ALICE, sid, "r1", "yes")[0] == 202
    text = d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    assert f"words: {len(PLAN.split())}" in text, text
    calls = [json.loads(r) for r in (d.dir / "mcp.log").read_text().splitlines()]
    assert [(c["transport"], len(c["key"])) for c in calls] == [("http", 64)], calls


def _prompt(d, sid, starts):
    return until(lambda: next((p for p in d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"]
                               if p["status"] != "resolved" and p["question"].startswith(starts)), None),
                 what=f"a prompt {starts!r}")


@pytest.mark.mcp("oauth")
def test_an_mcp_server_behind_oauth_is_authorized_by_the_user_and_no_secret_is_committed(deployment):
    """C4 OAuth (mcp-oauth.md, approved 2026-12-14). The MCP server needs OAuth: Auth answers the
    consent URL; the Agent asks the user (Interaction); the user follows it and the authorization
    server redirects to the gateway, which exchanges the code into the vault; the user answers
    'done'; the call runs with the user's token. No code, verifier or token is anywhere in the
    recorded history, the committed states or the logs."""
    d = deployment
    sid = d.session(ALICE)
    status, _ = d.post(ALICE, sid, "t1",
                       {"text": "summarize /users/alice/notes/plan.md"})
    assert status == 202
    ask = _prompt(d, sid, "Authorize access to mcp")
    url = re.search(r"open (\S+) and answer", ask["question"]).group(1)
    assert (ask["kind"], ask["service"], ask["url"]) == ("authorize", "mcp", url), ask
    r = httpx.get(url, follow_redirects=True, timeout=10)  # the user's browser: consent, then the callback
    assert r.status_code == 200 and "authorized" in r.text, r.text
    assert d.respond(ALICE, sid, ask['prompt'], "a1", {"choice": "done"})[0] == 202
    summarize = _prompt(d, sid, "Summarize")
    assert d.respond(ALICE, sid, summarize['prompt'], "r1", "yes")[0] == 202
    text = d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    assert f"words: {len(PLAN.split())}" in text, text
    calls = [json.loads(x) for x in (d.dir / "mcp.log").read_text().splitlines()]
    assert len(calls) == 1 and calls[0]["transport"] == "http"
    _no_oauth_secret_anywhere(d, url)
    kept = list((d.dir / "vault" / "kept").rglob("*.json"))
    assert kept and all(p.stat().st_mode & 0o077 == 0 for p in kept)  # the token, owner-only


def _no_oauth_secret_anywhere(d, url):
    issued = json.loads((d.dir / "oauth-issued.json").read_text())
    assert len(issued) >= 4  # the code, the PKCE verifier, an access token, a refresh token
    assert secret_leaks(d, issued) == []
    state = re.search(r"state=([^&]+)", url).group(1)  # the CSRF nonce, in the consent URL by design:
    assert secret_leaks(d, [state]) != []  # the scan does see inside the recorded payloads


@pytest.mark.credentials("bao")
@pytest.mark.mcp("oauth")
def test_oauth_with_openbao_keeps_every_token_out_of_the_hosts_files(deployment):
    """C5 + C4: the same consent flow with OpenBao as the store of the Workers and the gateway: the
    pending authorization, the token and its refresh are in OpenBao; no OAuth file is written."""
    d = deployment
    sid = d.session(ALICE)
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    ask = _prompt(d, sid, "Authorize access to mcp")
    url = re.search(r"open (\S+) and answer", ask["question"]).group(1)
    assert httpx.get(url, follow_redirects=True, timeout=10).status_code == 200
    d.respond(ALICE, sid, ask['prompt'], "a1", {"choice": "done"})
    summarize = _prompt(d, sid, "Summarize")
    d.respond(ALICE, sid, summarize['prompt'], "r1", "yes")
    assert f"words: {len(PLAN.split())}" in d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    _no_oauth_secret_anywhere(d, url)
    assert not (d.dir / "vault").exists() or not any((d.dir / "vault").rglob("*"))


@pytest.mark.mcp("oauth")
def test_refusing_the_authorization_refuses_the_call(deployment):
    d = deployment
    sid = d.session(ALICE)
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    ask = _prompt(d, sid, "Authorize access to mcp")
    assert d.respond(ALICE, sid, ask['prompt'], "a1", {"choice": "deny"})[0] == 202
    summarize = _prompt(d, sid, "Summarize")
    d.respond(ALICE, sid, summarize['prompt'], "r1", "yes")
    text = d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    assert "| ? |" in text or "words: ?" in text or "not_authorized" in text, text  # no word statistics
    assert not (d.dir / "mcp.log").exists()  # the tool never ran



def test_a_delegation_never_crosses_a_tenant(deployment):
    """C5 tenant policy: Alice (tenant example) may not delegate her session to Erin (tenant other),
    neither through the gateway (403) nor directly to her User executor (refused denied); Erin,
    whose grants come from her tenant only, has her own session and sees nothing of Alice's, and
    cannot delegate hers to Alice either."""
    d = deployment
    sid, theirs = d.session(ALICE), d.session(ERIN)
    assert d.post(ALICE, sid, "g1",
                  {"op": "delegate", "to": "erin", "scope": ["respond"]})[0] == 403
    direct(d, "alice", sid, placed(d, ALICE, sid, "g2", {"op": "delegate", "to": "erin", "scope": ["respond"]}))
    assert d.done(ALICE, sid, "g2")["result"] == {"refused": "not_permitted"}  # U's own Allow (session.md §3)
    assert user_state(d, sid)["delegations"] == []
    assert d.call("GET", f"/v1/sessions/{sid}", ERIN)[0] == 404
    assert d.post(ERIN, theirs, "e1",
                  {"op": "delegate", "to": "alice", "scope": ["respond"]})[0] == 403
    assert d.post(ALICE, sid, "g3",
                  {"op": "delegate", "to": "bob", "scope": ["respond"]})[0] == 202  # inside her tenant
    assert d.done(ALICE, sid, "g3")["result"] == {"ok": {}}


def require_run_approval(doc: dict) -> None:
    """The operator's setting (gate item 10): every sandbox run waits for the user's yes."""
    doc["services"]["sessions"]["init"]["target"]["init"]["approval"] = ["sandbox__run"]


@pytest.mark.definition(require_run_approval, {})
@pytest.mark.parametrize("said", ["yes", "no"])
def test_a_sandbox_run_waits_for_the_users_approval_through_the_gateway(deployment, said):
    """Gate item 10, per-tool approval, end to end: the operator's ``approval`` names
    ``sandbox__run``; the user sees the question among the session's prompts and answers it
    through the gateway. On yes the command runs once; on no it never runs and the answer says
    so."""
    d = deployment
    sid = d.session(ALICE)
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    ask = _prompt(d, sid, "Allow sandbox__run")
    assert '"argv": ["wc", "-l", "plan.md"]' in ask["question"], ask
    assert (ask["kind"], ask["tool"], ask["input"]["argv"]) == ("approve", "sandbox__run", ["wc", "-l", "plan.md"]), ask
    assert ask["conversation"] == d.request(ALICE, sid, "t1")["conversation"]
    assert not (d.dir / "sandbox.log").exists()  # nothing ran before the answer
    assert d.respond(ALICE, sid, ask['prompt'], "a1", {"choice": "approve" if said == "yes" else "deny"})[0] == 202
    summarize = _prompt(d, sid, "Summarize")
    d.respond(ALICE, sid, summarize['prompt'], "r1", "yes")
    text = d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    log = d.dir / "sandbox.log"
    if said == "yes":
        assert "lines: 3" in text and len(log.read_text().splitlines()) == 1, text
    else:
        assert "lines: ?" in text and not log.exists(), text
