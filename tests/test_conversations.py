"""Conversations through the User API (production.md B5, decision 2; docs/spec/agent.md §2, §8):
one long-lived Agent per conversation. ``open`` makes it; ``message`` requests are its turns, the
context kept across them; ``stop`` ends the current turn; ``close`` makes the Agent return every
end it holds and end; ``end`` closes every conversation of the session."""

from __future__ import annotations

import json
import os
import pathlib
import time

import pytest
from entelia_agent import harness
from deployment import secret_leaks, until

ALICE, BOB = "tok-alice", "tok-bob"
# A channel closed by its peer, a Wait's after its next slice. No ending waits for a Wait: the Agent gives every Wait's
# end back in its exit and ends at once (timing.md B7; ``agents(d) == 0`` keeps its own bound). The Wait, which sleeps in
# its activation and reacts to nothing meanwhile (timing.md A4), notices the given-back end only at its next slice and
# then ends, closing the channel: these bounds observe that, so they allow one slice more, the deployment's
# ``timing.slice_ms`` (2 s, ``deployment.SLICE_MS``), within the 30 s.
WAIT_GONE_S = 30
PLAN = "/users/alice/notes/plan.md"


def post(d, sid: str, key: str, **body) -> dict:
    status, out = d.post(ALICE, sid, key, body)
    assert status == 202, out
    return d.done(ALICE, sid, key)["result"]


def opened(d, sid: str, key: str) -> str:
    """Opens a conversation (request labelled ``key``): its id, the one ``U`` named it by."""
    out = post(d, sid, key, op="open")
    conv = d.conversation(ALICE, sid, key)
    assert out == {"ok": {"conversation": conv}}, out
    return conv


def agents(d) -> int:
    return sum(t == "std.agent" for _, t, _, _ in d.states())


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_conversation_lives_across_turns_stops_and_closes(deployment):
    d = deployment
    sid = d.session(ALICE)

    def kept() -> set:
        """Channels whose both ends one executor holds."""
        final = d.history()[-1]
        return {(k, final.states.get(c["+"]["owner"], ("?",))[0]) for k, c in final.channels.items()
                if c["+"]["owner"] == c["-"]["owner"]}
    before = kept()  # e.g. U's own spawn channel, given to it whole by the Session Provider
    c1 = opened(d, sid, "c1")
    assert post(d, sid, "m1", op="message", conversation="c1", text="hello") == {"ok": {"text": "echo: hello (turn 1)", "status": "completed"}}
    out = post(d, sid, "m2", op="message", conversation="c1", text=f"read {PLAN}")["ok"]["text"]
    assert out == (d.dir / "ws" / PLAN.lstrip("/")).read_text().splitlines()[0], out
    assert post(d, sid, "m3", op="message", conversation="c1", text="again") == {"ok": {"text": "echo: again (turn 3)", "status": "completed"}}
    assert agents(d) == 1  # one Agent, kept between turns

    # Refresh between turns (agent.md §5.3), relayed by U: rediscovery answers what it found
    out = post(d, sid, "r1", op="refresh", conversation="c1")
    assert set(out["ok"]) == {"services", "tools", "skills"} and "workspace__read" in out["ok"]["tools"], out
    assert post(d, sid, "m3b", op="message", conversation="c1", text="still") == {"ok": {"text": "echo: still (turn 4)", "status": "completed"}}

    # Stop during a held inference: the turn ends at once; the late answer is dropped
    hold = d.dir / "model-hold"
    hold.write_text("")
    log = d.dir / "model.log"
    seen = len(log.read_text().splitlines()) if log.exists() else 0
    d.post(ALICE, sid, "m4", {"op": "message", "conversation": "c1", "text": "slow"})
    until(lambda: log.exists() and len(log.read_text().splitlines()) > seen, what="the inference held")
    assert post(d, sid, "s1", op="stop", conversation="c1") == {"ok": {"stopped": True}}
    assert d.done(ALICE, sid, "m4")["result"]["ok"]["status"] == "stopped"
    hold.unlink()
    assert post(d, sid, "m5", op="message", conversation="c1", text="after")["ok"]["text"].startswith("echo: after")

    # Close: the Agent answers, returns its ends and ends; the conversation refuses messages
    assert post(d, sid, "x1", op="close", conversation="c1") == {"ok": {}}
    until(lambda: agents(d) == 0, what="the Agent ended")
    assert post(d, sid, "m6", op="message", conversation="c1", text="late") == {"refused": "closed"}
    assert post(d, sid, "m7", op="message", conversation="nope", text="x") == {"refused": "unknown_conversation"}
    u = next(x for _, t, x, _ in d.states() if t == "std.session")
    assert u["conversations"][c1]["status"] == "closed" and u["spawned"] == []  # its channel closed

    # the transcript, one file per event, in Alice's workspace
    root = d.dir / "ws" / "users" / "alice" / ".entelia" / "conversations" / sid / c1 / "transcript"
    events = harness.transcript({f.name: f.read_text() for f in root.glob("*.json")})
    assert [e["text"] for e in events if e["kind"] == "user"] == ["hello", f"read {PLAN}", "again", "still", "slow", "after"]

    # End: every open conversation closed, then nothing new
    opened(d, sid, "c2")
    until(lambda: agents(d) == 1, what="the second Agent")
    assert post(d, sid, "e1", op="end") == {"ok": {}}
    until(lambda: agents(d) == 0, what="every Agent ended")
    assert d.post(ALICE, sid, "c3", {"op": "open"}) == (409, {"error": "ended"})

    # every end an ended Agent returned went back to its peer, which closed the channel: no channel
    # is left with both ends at one executor (registry, services, the Agent's own Model, U, its Waits).
    # A Wait given back notices it at its next slice at the latest (timing.md §II.2): one slice more.
    try:
        until(lambda: kept() <= before, WAIT_GONE_S, "every returned channel closed")
    except AssertionError:
        raise AssertionError(f"left with both ends at one executor: {sorted(kept() - before)}") from None


@pytest.mark.definition(lambda doc: None, {"model": "delegating"})
def test_a_subagent_works_with_a_narrowed_workspace_and_its_own_auth_end(deployment):
    """B5 subagents (agent.md §5.7) in a deployment: the parent provisions a one-shot child from the
    ``agents`` provider, narrows its workspace to the file's directory and derives a new Auth end
    for it; the child sees only the tools it was allowed, reads inside the prefix, and its MCP call
    gets a credential by reference through its own Auth end; it ends and both channels close."""
    d = deployment
    sid = d.session(ALICE)
    registries = lambda: sum(t == "std.registry" for _, t, _, _ in d.states())  # noqa: E731
    before = registries()  # the root and the session's
    out = post(d, sid, "t1", text=f"delegate {PLAN}")["ok"]["text"]
    assert out.startswith("subagent: tools ['mcp__word_stats', 'workspace__read']; words "), out
    assert "'ok'" in out and "refused" not in out, out  # the MCP call ran, with a credential
    # over the whole history (a binding is forgotten once its end is closed, state-lifecycle.md
    # row 4): every end, the derived one too, bound to alice, and the child's end restricted to
    # the services of its allowed tools
    bound = [b for snap in d.history() for x in snap.of("std.auth").values() for b in x["bound"]]
    assert {b[1] for b in bound} == {"alice"}, bound
    # the derived end: the resources of the allowed tools' credentials (agent.md II.5.12)
    assert {json.dumps(sorted(b[2])) for b in bound if len(b) > 2 and b[2]} == {json.dumps(["mcp"])}, bound
    until(lambda: agents(d) == 0, 60, "both Agents ended")
    # no registry is made for the child (agent.md II.5.12: its bindings come with its task), and every channel it held closed
    until(lambda: registries() == before, 60, "no registry left")
    final = d.history()[-1]
    kept = [k for k, c in final.channels.items() if c["+"]["owner"] == c["-"]["owner"]
            and final.states.get(c["+"]["owner"], ("?",))[0] == "std.agent"]
    assert kept == [], kept


@pytest.mark.definition(lambda doc: None, {"model": "delegating_widely"})
def test_a_subagent_cannot_reach_past_its_workspace_through_the_sessions_sandbox(deployment):
    """agent.md §5.7: the session's Sandbox works on the principal's whole scope, read and write. A subagent given a
    read-only folder and no list of tools has no Sandbox: not among its tools, and in no registry made for it."""
    d = deployment
    sid = d.session(ALICE)
    out = post(d, sid, "t1", text=f"delegate {PLAN}")["ok"]["text"]
    assert pathlib.Path(d.storage["storage"]["users"], PLAN[1:]).read_text().startswith("Plan: ship"), f"changed by the subagent: {out}"
    tools, ran = json.loads(out)
    assert not any(n.startswith(("sandbox__", "ui__")) for n in tools), tools
    assert ran == {"refused": "unknown_tool"}, ran
    until(lambda: agents(d) == 0, 60, "both Agents ended")
    # over the whole history: no registry was made for the subagent (agent.md II.5.12: its bindings come with its task)
    tables = {frozenset(name for name, *_ in x["D"]) for snap in d.history() for x in snap.of("std.registry").values()}
    assert {t for t in tables if t and not t & {"configurator", "agents"}} == set(), tables


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_client_releases_what_it_has_read_and_a_restore_across_the_release_stays_consistent(deployment):
    """I0′ through the User API (proposals/ingress-record-release.md §4): requests carry ``seq``;
    after reading their results the client releases them; U's record then holds only what is
    above ``low``; a released request sent again is refused 409 and never run again; a restore to
    before the release brings the entries back as they were (the client has read them and does
    not send them again), and the client may release them again."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    for k in (1, 2):
        assert "ok" in post(d, sid, f"m{k}", op="message", conversation="c1", text=f"hello {k}")
    client = d.client(ALICE, sid)
    lane, m2 = client.placed("m2")
    session = lambda: next(x for _, t, x, _ in d.states() if t == "std.session")  # noqa: E731
    keys = lambda: {r.get("key") for r in session()["requests"].values()}  # noqa: E731
    assert {"c1", "m1", "m2"} <= keys()
    before = d.request(ALICE, sid, "m2")["journal_length"]
    assert d.client(BOB, sid).raw({"op": "release", "lane": lane, "below": m2 + 1})[0] in (403, 404, 409)
    status, out = d.release(ALICE, sid)
    assert status == 202, out
    until(lambda: client.low("m2") == m2 + 1, 30, "the release committed")
    assert not {"c1", "m1", "m2"} & keys()
    assert d.request(ALICE, sid, "m1")["status"] == "retired"  # below low: neither done nor not done
    _, m1 = client.placed("m1")
    assert client.raw({"op": "message", "conversation": d.conversation(ALICE, sid, "c1"), "text": "hello 1",
                       "lane": lane, "seq": m1, "key": "m1"}) == (409, {"error": "released"})
    assert post(d, sid, "m3", op="message", conversation="c1", text="hello 3")["ok"]["text"].startswith("echo: hello 3")
    d.server.admin().restore(before)  # to before the release: the entries as they were
    r = d.request(ALICE, sid, "m2")
    assert r["status"] == "done" and r["result"]["ok"]["text"].startswith("echo: hello 2"), r
    assert client.low("m2") < m2
    assert d.request(ALICE, sid, "m3")["status"] == "unknown"  # after the restore point
    assert client.raw({"op": "release", "lane": lane, "below": m2 + 1})[0] == 202
    until(lambda: client.low("m2") == m2 + 1, 30, "released again")


@pytest.mark.skipif(os.environ.get("ENTELIA_LONG") != "1", reason=(
    "long (about 7 minutes): opt-in with ENTELIA_LONG=1"))
@pytest.mark.oracle_history_mb(800)  # every step records the Agent's and Model's whole state: ~3.2 MB a turn
@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_200_turn_conversation_measures_the_complete_durable_state(deployment):
    """The directive's long-conversation verification in a deployment: 200 turns of one
    conversation through the User API. Measured at turns 50, 100, 150 and 200: the Agent's state
    (bounded: no growth with turns), U's state, the Model service's Tool record and the physical
    journal. The client releases what it has read every 10 turns (I0′), so U's record is bounded,
    as the Tool record is by T0′."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    rows, sizes = [], []
    turns = int(os.environ.get("ENTELIA_LONG_TURNS", "200"))  # smaller only to diagnose
    for k in range(1, turns + 1):
        out = post(d, sid, f"m{k}", op="message", conversation="c1", text=f"note {k} " + "n" * 200)
        assert "ok" in out, out
        if k % 10 == 0:  # every result up to k read: released
            assert d.release(ALICE, sid, f"m{k}")[0] == 202
            until(lambda: d.request(ALICE, sid, f"m{k}")["status"] == "retired", 30, "the release committed")
        if k % 10 == 0:  # the Agent's state, finely: it rises and falls with compaction
            sizes.append(len(json.dumps(next(x for _, t, x, _ in d.states() if t == "std.agent"), sort_keys=True)))
        if k % 50 == 0:
            st = {t: x for _, t, x, _ in d.states() if t in ("std.agent", "std.session", "std.model")}
            journal = d.records()
            rows.append({"turn": k, "agent": len(json.dumps(st["std.agent"], sort_keys=True)),
                         "session": len(json.dumps(st["std.session"], sort_keys=True)),
                         "model_record": len(st["std.model"]["record"]),
                         "model_bytes": len(json.dumps(st["std.model"], sort_keys=True)),
                         "journal_records": len(journal), "journal_bytes": sum(len(json.dumps(r)) for r in journal)})
    for r in rows:
        print("measure:", json.dumps(r))
    print("agent every 10 turns:", sizes)
    # Bounded by construction (agent.md §5.4): events beyond 2 × context_chars refuse a turn, the
    # summary is clipped to summary_chars, the rest (catalog, services, bookkeeping) is fixed.
    lim = harness.LIMITS
    bound = 2 * lim["context_chars"] + lim["summary_chars"] + 16000
    assert max(sizes) <= bound, (sizes, bound)
    session = [r["session"] for r in rows]
    assert max(session) - min(session) <= 4000, session  # bounded (I0′): no growth with turns
    assert post(d, sid, "x1", op="close", conversation="c1") == {"ok": {}}


@pytest.mark.storage("s3")
@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_conversation_runs_on_s3_storage_with_no_local_fallback(deployment):
    """C2 in a deployment: the Workspace Worker binds S3 (MinIO) by its configuration alone; the
    Agent reads the user's file from the bucket and its transcript is written there; nothing is
    written to the local folder (no silent fallback). No other package or the Agent changed."""
    from entelia_workspace.s3 import S3Storage
    d = deployment
    sid = d.session(ALICE)
    c1 = opened(d, sid, "c1")
    out = post(d, sid, "m1", op="message", conversation="c1", text=f"read {PLAN}")["ok"]["text"]
    assert out == "Plan: ship the standard library", out
    assert post(d, sid, "m2", op="message", conversation="c1", text="hello")["ok"]["text"].startswith("echo: hello")
    s3 = S3Storage({"s3": d.storage["s3"]})
    root = f"/users/alice/.entelia/conversations/{sid}/{c1}/transcript"

    def archived() -> list[dict]:
        files = {n: s3.read("users", "/", f"{root}/{n}") for n in s3.list("users", "/", root)}
        return harness.transcript(files) if files else []
    # the archive is written by calls of its own, after the answer: both turns, each ended by its answer
    until(lambda: sum(e["kind"] == "answer" for e in archived()) >= 2, 30, "the transcript archived in the bucket")
    events = archived()
    assert [e["text"] for e in events if e["kind"] == "user"] == [f"read {PLAN}", "hello"]
    assert not (d.dir / "ws" / "users" / "alice" / ".entelia").exists()  # nothing on the local disk



def _runtime_keeps_files_and_writes_back(d):
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    say = lambda key, text: post(d, sid, key, op="message", conversation="c1", text=text)["ok"]["text"]  # noqa: E731
    assert say("m1", "sh echo one > made.txt; mkdir -p out; echo written > out/w.txt; echo done") == "done"
    assert say("m2", "sh cat made.txt") == "one"  # the runtime kept the file between runs
    assert say("m3", "read /users/alice/out/w.txt") == "written"  # written back to the Workspace
    runs = [json.loads(r) for r in (d.dir / "sandbox.log").read_text().splitlines()]
    assert len({r["runtime"] for r in runs}) == 1, runs  # one persistent runtime for the session


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_the_sessions_sandbox_runtime_persists_and_writes_back(deployment):
    """C3: the session's Sandbox has one persistent runtime (its id committed at bind): a file made
    by one run is there for the next, and an rw scope's changes reach the Workspace."""
    _runtime_keeps_files_and_writes_back(deployment)


@pytest.mark.sandbox("container")
@pytest.mark.storage("s3")
@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_persistent_container_runtime_over_s3(deployment):
    """The same on a container runtime over a Workspace on S3, by configuration only."""
    _runtime_keeps_files_and_writes_back(deployment)



def short_credentials(doc: dict) -> None:
    """Auth's references last 1 s (its ``credential_ttl_s``, fixed at creation: auth.md)."""
    doc["services"]["auth"]["init"]["credential_ttl_s"] = 1


@pytest.mark.definition(short_credentials, {"model": "chat"})
def test_an_expired_credential_reference_is_replaced_and_the_call_sent_again(deployment):
    """C5 scoped credentials: a reference expires (here after 1 s). The conversation's Agent keeps
    its reference across turns; the expired one is refused bad_credential before anything runs, and
    the Agent asks Auth for a new one and sends the call again, once."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    say = lambda key, text: post(d, sid, key, op="message", conversation="c1", text=text)["ok"]["text"]  # noqa: E731
    assert "words: 3" in say("m1", "mcp a b c")
    time.sleep(1.5)
    assert "words: 2" in say("m2", "mcp d e")
    calls = [json.loads(r) for r in (d.dir / "mcp.log").read_text().splitlines()]
    assert len(calls) == 2, calls  # each ran once
    # settled records may be dropped from state (T0'); the recorded history keeps the refusal
    assert secret_leaks(d, ["bad_credential"]) != []  # the expired reference was refused, then replaced


@pytest.mark.storage("s3")
@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_replaced_tools_worker_reaches_the_same_bucket_resource(deployment):
    """C2 (production.md: several Workers on one backend; a replaced Worker reaching the same
    resource, the target kept in the executor): turn 1 writes a file through the Sandbox's write
    back into the Workspace on S3; a second tools Worker, configured on the same bucket, starts and
    the first is killed; turn 2 is served by the second, which reads the file from the resource the
    Workspace executor recorded. The executors' targets are unchanged by the replacement."""
    from entelia_workspace.s3 import S3Storage
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    say = lambda key, text: post(d, sid, key, op="message", conversation="c1", text=text)["ok"]["text"]  # noqa: E731
    assert say("m1", "sh mkdir -p out; echo written-before > out/w.txt; echo done") == "done"
    targets = lambda: sorted((x["driver"], x["resource"]) for _, t, x, *_ in d.states() if t == "std.workspace")  # noqa: E731
    before = targets()
    assert before and all(drv == "s3" and res for drv, res in before), before
    d.start_worker("tools-2", "tools")  # the same configuration: the same bucket
    d.kill_worker("tools-1")
    assert say("m2", "read /users/alice/out/w.txt") == "written-before"
    assert say("m3", "sh cat out/w.txt") == "written-before"
    assert targets() == before
    s3 = S3Storage({"s3": d.storage["s3"]})
    assert s3.read("users", "/", "/users/alice/out/w.txt").strip() == "written-before"
    commits = [json.loads(line)["send"]["body"] for line in (d.server.dir / "recorded.jsonl").read_text().splitlines()
               if json.loads(line).get("send", {}).get("path") == "/v1/engine/commit"]
    assert any(c["worker"] == "tools-2" and c["steps"] for c in commits)  # the second Worker served


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_runtime_lost_with_its_worker_is_recreated_and_recorded(deployment):
    """C3 recovery (sandbox-runtime-lifecycle.md §2.2): the tools Worker is killed and the session's
    runtime destroyed with it (as on another host); the replacement Worker reaches the runtime by
    its committed id, finds it gone, recreates it from the Workspace, and the Sandbox commits the
    loss (``lost``: the run that found it). Files written back are there again; nothing else is."""
    import shutil
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    say = lambda key, text: post(d, sid, key, op="message", conversation="c1", text=text)["ok"]["text"]  # noqa: E731
    assert say("m1", "sh echo kept > kept.txt; echo done") == "done"
    sandbox = lambda: next(x for _, t, x, *_ in d.states() if t == "std.sandbox" and x.get("runtime"))  # noqa: E731
    until(lambda: sandbox()["runtime"].get("backend_id"), 30, "the runtime provisioned")  # a runtime confirmed (sandbox.md §5.2)
    rid = sandbox()["runtime"]["id"]
    assert not sandbox()["runtime"].get("lost")
    d.kill_worker("tools-1")
    shutil.rmtree(d.dir / "sandboxes" / rid)
    d.start_worker("tools-2", "tools")
    assert say("m2", "sh cat kept.txt") == "kept"  # the Workspace's copy, materialized again
    until(lambda: sandbox()["runtime"].get("lost") == 1, 30, "the loss committed")
    assert sandbox()["runtime"]["id"] == rid
    assert say("m3", "sh cat kept.txt") == "kept"
    assert sandbox()["runtime"]["lost"] == 1 and sandbox()["runtime"]["last_lost"]["key"] is not None  # reused since


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_an_asynchronous_run_is_started_cancelled_and_observed_across_a_worker_replacement(deployment):
    """C3 (sandbox-runtime-lifecycle.md §2.2): a long command is started and answered at once; it is
    cancelled while it runs and then observed ``cancelled`` with what it did written back. Another
    started run outlives its tools Worker: the replacement polls it to its end."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    say = lambda key, text: json.loads(post(d, sid, key, op="message", conversation="c1", text=text)["ok"]["text"])  # noqa: E731
    started = say("m1", "bg echo begun > begun.txt; sleep 60; echo never > never.txt")
    run = started["ok"]["run"]
    until(lambda: any((d.dir / "sandboxes").glob("*/work/begun.txt")), 30, "the run started")  # in its runtime
    assert say("m2", f"cancel {run}") == {"ok": {"cancelled": True}}
    ended = until(lambda: (g := say(f"q{time.monotonic_ns()}", f"poll {run}"))["ok"]["status"] != "running" and g, 30, "its end")
    assert ended["ok"]["status"] == "cancelled", ended
    assert (d.dir / "ws" / "users" / "alice" / "begun.txt").read_text() == "begun\n"  # written back
    assert not (d.dir / "ws" / "users" / "alice" / "never.txt").exists()

    second = say("m3", "bg sleep 3; echo after > after.txt")["ok"]["run"]
    d.kill_worker("tools-1")
    d.start_worker("tools-2", "tools")
    done = until(lambda: (g := say(f"r{time.monotonic_ns()}", f"poll {second}"))["ok"]["status"] != "running" and g, 60, "the run's end")
    assert done["ok"]["status"] == "exited" and done["ok"]["exit"] == 0, done
    assert (d.dir / "ws" / "users" / "alice" / "after.txt").read_text() == "after\n"


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_ending_a_session_disposes_its_sandbox_and_ends_its_started_runs(deployment):
    """C3 lifecycle: each Agent makes its own Sandbox (programs.md §10) and disposes of it before it
    ends (agent.md II.5.26); ending the session closes its conversations, so their Sandboxes go first.
    A run started in the background and never polled is ended with it; the runtime's files are
    removed; ``end`` is answered only after the disposal."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    started = post(d, sid, "m1", op="message", conversation="c1", text="bg echo begun > begun.txt; sleep 60")
    run = json.loads(started["ok"]["text"])["ok"]["run"]
    pids = list((d.dir / "sandboxes").rglob(f"runs/{run}/identity"))  # the run's process identity
    assert len(pids) == 1, pids
    pid = json.loads(pids[0].read_text())["pid"]
    runtime = pids[0].parents[2]  # <root>/<runtime id>/runs/<run>/identity
    until(lambda: _gone(pid) is False, what="the run is running")
    assert post(d, sid, "e1", op="end") == {"ok": {}}
    assert _gone(pid) and not runtime.exists()
    disposed = [e["out"] for _, t, x, _ in d.states() if t == "std.sandbox" for e in x.get("record", [])
                if e["job"]["req"]["op"] == "dispose"]
    assert disposed in ([], [{"ok": {"disposed": True}}]), disposed  # disposed (an ended Sandbox keeps no state)
    assert not any(t == "std.agent" for _, t, *_ in d.states())


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_closing_a_conversation_cancels_the_runs_its_agent_started(deployment):
    """Gate item 11 (C3): the Agent stops what its calls started (Sandbox ``start`` declares
    ``on_stop: cancel``). Closing the conversation cancels its background run, then the Agent
    disposes of its own Sandbox (agent.md II.5.26), while the session goes on."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    started = post(d, sid, "m1", op="message", conversation="c1", text="bg echo begun > begun.txt; sleep 60")
    run = json.loads(started["ok"]["text"])["ok"]["run"]
    [pid_file] = list((d.dir / "sandboxes").rglob(f"runs/{run}/identity"))
    pid, runtime = json.loads(pid_file.read_text())["pid"], pid_file.parents[2]
    until(lambda: _gone(pid) is False, what="the run is running")
    assert post(d, sid, "x1", op="close", conversation="c1") == {"ok": {}}
    until(lambda: _gone(pid), 30, "the run cancelled")
    until(lambda: not runtime.exists(), 30, "the Agent's Sandbox disposed")  # cancelled first: dispose waits for it
    ops = [e["req"]["op"] for snap in d.history() for x in snap.of("std.sandbox").values() for e in x["record"]
           if e["st"] == "done"]
    assert "cancel" in ops and ops.index("cancel") < (ops.index("dispose") if "dispose" in ops else len(ops)), ops
    opened(d, sid, "c2")  # the session goes on


def _gone(pgid: int) -> bool:
    """No live process is left in the process group (a zombie waiting for its parent is gone)."""
    for stat in pathlib.Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
        except OSError:
            continue
        if int(fields[2]) == pgid and fields[0] != "Z":  # state, ppid, pgrp
            return False
    return True


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_paused_worker_resumed_after_its_lease_starts_nothing_and_writes_nothing(deployment):
    """Finding #3, fault injection: the Worker hosting the Sandbox is paused (SIGSTOP), not
    killed, after its activation checked it may invoke and before the command's process starts.
    Its lease expires; a replacement answers the call uncertain (H_NR 4: never repeated). Resumed
    (SIGCONT), the paused Worker checks again right before the process would start: nothing runs,
    so nothing is written to the user's storage, and the oracle finds the history conforming."""
    import signal
    d = deployment
    hold, log = d.dir / "hold", d.dir / "sandbox.log"
    hold.write_text("")
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    d.post(ALICE, sid, "m1",
           {"op": "message", "conversation": "c1", "text": "sh echo stale > paused.txt"})
    until(lambda: log.exists() and log.read_text().strip(), 60, "the run about to start")
    [name] = [n for n in d.workers if "entelia/sandbox" in d.pools[n.rsplit("-", 1)[0]]]
    pool, paused = name.rsplit("-", 1)[0], d.workers[name]
    paused.send_signal(signal.SIGSTOP)
    try:
        assert d.rights(name)  # it holds the Sandbox's right, mid-activation
        until(lambda: not d.rights(name), 30, "the paused Worker's lease over")  # lease_ms 2000, no renewal
        d.start_worker(f"{pool}-2", pool)
        out = d.done(ALICE, sid, "m1")["result"]["ok"]
        assert [u["what"]["tool"] for u in out.get("unknown", [])] == ["sandbox__run"], out
    finally:
        hold.unlink()
        paused.send_signal(signal.SIGCONT)
    time.sleep(3.0)  # the resumed Worker goes on from where it was
    assert len(log.read_text().splitlines()) == 1  # the replacement never started it
    assert not (d.dir / "ws" / "users" / "alice" / "paused.txt").exists()
    assert not list((d.dir / "sandboxes").rglob("work/paused.txt"))  # it never ran at all


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_session_over_and_released_ends_what_was_made_for_it(deployment):
    """F.4 (decided 2026-12-15): once a session is ended and the client has released every
    request, its User executor ends itself and what was made for it: its registry, its UI, its
    own provider of subagents and its Sandbox (disposed, then unreachable). Before the release nothing ends (a retry still gets its result);
    after, the session reads as gone. The services it used are untouched."""
    d = deployment

    def by_type() -> dict:
        out: dict = {}
        for _, t, _, _ in d.states():
            out[t] = out.get(t, 0) + 1
        return out
    def channels() -> int:
        import httpx
        r = httpx.get(f"{d.server.direct_url}/v1/admin/channels", timeout=30,
                      headers={"Authorization": f"Bearer {d.server.token('admin.token')}"}).json()
        return len(r["channels"])
    def bindings() -> tuple:
        st = {t: x for _, t, x, _ in d.states() if t in ("std.auth", "std.workspace")}
        return len(st["std.auth"]["bound"]), len(st["std.workspace"]["scopes"])
    before, chans, bound = by_type(), channels(), bindings()
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    assert "ok" in post(d, sid, "m1", op="message", conversation="c1", text="hello")
    assert post(d, sid, "e1", op="end") == {"ok": {}}
    until(lambda: agents(d) == 0, what="the Agent ended")
    during = by_type()
    assert during["std.session"] == before.get("std.session", 0) + 1  # ended, not released: kept
    assert d.request(ALICE, sid, "m1")["result"]["ok"]  # a retry still reads its result
    assert d.release(ALICE, sid)[0] == 202  # every lane, through its last request
    per_session = ("std.session", "std.registry", "std.ui", "std.sandbox")
    # U's own term is the first commit of a later activation; an exposed executor (its alias stays
    # bound, engine.md §13) is offered again within the scheduler's idle_offer_interval_ms (60 s)
    until(lambda: all(by_type().get(t, 0) == before.get(t, 0) for t in per_session), 150,
          "the session's own executors ended")
    after = by_type()
    assert after.get("std.provider", 0) == before.get("std.provider", 0), after  # the session's own provider ended
    for t in ("std.model", "std.workspace", "std.auth", "std.mcp", "std.sessions"):
        assert after.get(t) == before.get(t), (t, after)
    until(lambda: channels() == chans, WAIT_GONE_S, "no channel of the session left")   # an Agent's Waits too
    until(lambda: bindings() == bound, 30, "its Auth binding and Workspace scopes forgotten")
    assert d.call("GET", f"/v1/sessions/{sid}", ALICE)[0] == 404  # gone


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_partitioned_worker_healed_after_its_lease_starts_nothing_and_writes_nothing(deployment):
    """Finding #3, network partition: the Worker hosting the Sandbox reaches the Engine through a
    proxy, which cuts every connection (nothing passes; nothing is refused) after the activation
    checked it may invoke and before the command's process starts. The Worker runs on, unable to
    renew its lease; a replacement answers the call uncertain (H_NR 4: never repeated). When the
    command would start, the partitioned Worker finds its lease over (H_NR 3): nothing runs, so
    nothing is written to the user's storage. Healed, it commits nothing stale, and the oracle
    finds the history conforming."""
    from fixtures.partition import Partition
    from urllib.parse import urlsplit
    d = deployment
    hold, log = d.dir / "hold", d.dir / "sandbox.log"
    [name] = [n for n in d.workers if "entelia/sandbox" in d.pools[n.rsplit("-", 1)[0]]]
    pool = name.rsplit("-", 1)[0]
    engine = urlsplit(d.server.url)
    net = Partition(engine.hostname, engine.port)
    try:
        d.kill_worker(name)  # the pool's Worker, from now on behind the partition
        d.start_worker(f"{pool}-p", pool, url=net.url)
        hold.write_text("")
        sid = d.session(ALICE)
        opened(d, sid, "c1")
        d.post(ALICE, sid, "m1",
               {"op": "message", "conversation": "c1", "text": "sh echo stale > partitioned.txt"})
        until(lambda: log.exists() and log.read_text().strip(), 60, "the run about to start")
        net.cut()
        assert d.rights(f"{pool}-p")  # it holds the Sandbox's right, mid-activation
        until(lambda: not d.rights(f"{pool}-p"), 30, "the partitioned Worker's lease over")  # lease_ms 2000, no renewal
        d.start_worker(f"{pool}-2", pool)
        out = d.done(ALICE, sid, "m1")["result"]["ok"]
        assert [u["what"]["tool"] for u in out.get("unknown", [])] == ["sandbox__run"], out
        hold.unlink()  # the partitioned Worker goes on: its lease is over
        time.sleep(3.0)
        net.heal()
        time.sleep(3.0)  # healed: whatever it tries now is refused by the Engine
    finally:
        if hold.exists():
            hold.unlink()
        net.close()
    assert len(log.read_text().splitlines()) == 1  # the replacement never started it
    assert not (d.dir / "ws" / "users" / "alice" / "partitioned.txt").exists()
    assert not list((d.dir / "sandboxes").rglob("work/partitioned.txt"))  # it never ran at all


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_conversation_past_its_window_goes_on_from_the_models_summary(deployment):
    """SEL13 A1 in a deployment: past the context window the oldest rounds go, in the commit that reads
    the Model's answer to the summary request, and only that answer takes their place (``agent/A1``
    checks every commit of it)."""
    d = deployment
    sid = d.session(ALICE)
    post(d, sid, "s", op="file", action="write", path="/users/alice/.entelia/settings.json",
         text=json.dumps({"limits": {"context_chars": 400, "keep_chars": 100}}))
    d.open(ALICE, sid, "c1")
    for i in range(6):
        assert "text" in post(d, sid, f"m{i}", op="message", conversation="c1", text=f"message {i}: " + "word " * 20)["ok"]
    [a] = [x for _, t, x, _ in d.states() if t == "std.agent"]
    assert a["summary"] and min(e["seq"] for e in a["events"]) > a["summary_through"] >= 0, a
