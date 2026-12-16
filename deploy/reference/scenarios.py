"""The scenarios of production.md E, run by a test client against a running reference deployment
(``launch.py up``): ``python deploy/reference/scenarios.py <dir>/deployment.json [scenario …]``.

Every request goes through the gateway with a user token from Keycloak (password grant); the
administrator's checks read the Admin's committed data. The model is real, so a scenario is
checked by what happened (the tools in the archived transcript, the files, the committed answers),
never by the model's wording. Each scenario prints ``PASS`` or ``FAIL`` with its evidence; the exit
status is the number of failures.
"""

from __future__ import annotations

import base64
import json
import sys
import time
import traceback
from pathlib import Path

import httpx

SEL = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SEL / "tests"))
from fixtures.pdf import document  # noqa: E402
from entelia_session.client import SessionClient  # noqa: E402

PLAN = "Plan: ship the standard library\n- protocol\n- sessions\n- packages\n"
SKILL = "---\nname: haiku\ndescription: Answer in the form of a haiku.\n---\nWrite exactly three lines.\n"


class Client:
    def __init__(self, deployment: dict) -> None:
        self.d = deployment
        self.http = httpx.Client(timeout=120)
        self.tokens: dict[str, str] = {}
        self.sessions: dict[tuple[str, str], SessionClient] = {}  # (user, session) → its lane client

    def token(self, user: str) -> str:
        if user not in self.tokens:
            r = self.http.post(f"{self.d['issuer']}/protocol/openid-connect/token",
                               data={"grant_type": "password", "client_id": self.d["client_id"], "username": user,
                                     "password": "password", "scope": "openid"})
            r.raise_for_status()
            self.tokens[user] = r.json()["access_token"]
        return self.tokens[user]

    def call(self, user: str, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        r = self.http.request(method, self.d["gateway"] + path, json=body or {},
                              headers={"Authorization": f"Bearer {self.token(user)}"})
        return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else {})

    def until(self, test, timeout: float, what: str):
        deadline = time.monotonic() + timeout
        while True:
            try:
                v = test()
            except httpx.TransportError:  # a server being started again: not yet
                v = None
            if v:
                return v
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out: {what}")
            time.sleep(0.5)

    def session(self, user: str) -> str:
        status, out = self.call(user, "POST", "/v1/sessions")
        assert status == 202, (status, out)
        sid = out["session"]
        self.until(lambda: self.call(user, "GET", f"/v1/sessions/{sid}")[1].get("ready"), 120, "the session ready")
        return sid

    def of(self, user: str, sid: str) -> SessionClient:
        """The user's numbered requests in the session (proposals/request-identity.md §4)."""
        if (user, sid) not in self.sessions:
            self.sessions[user, sid] = SessionClient(
                lambda method, path, body: self.call(user, method, f"/v1/sessions/{sid}{path}", body))
        return self.sessions[user, sid]

    def post(self, user: str, sid: str, key: str, **body) -> tuple[int, dict]:
        return self.of(user, sid).post(key, body)

    def status(self, user: str, sid: str, key: str) -> dict:
        return self.of(user, sid).status(key)

    def request(self, user: str, sid: str, key: str, timeout: float = 300, **body) -> dict:
        status, out = self.post(user, sid, key, **body)
        assert status == 202, (status, out)

        def done():
            r = self.status(user, sid, key)
            return r if r.get("status") == "done" else None
        return self.until(done, timeout, f"request {key}")["result"]

    def open(self, user: str, sid: str, key: str) -> str:
        """Opens a conversation (labelled ``key`` here); its id is the one ``U`` gave it."""
        out = self.request(user, sid, key, op="open")
        conv = self.of(user, sid).conversation(key)
        assert out == {"ok": {"conversation": conv}}, out
        return conv

    def answer_prompts(self, user: str, sid: str, answer: str = "yes") -> None:
        for p in self.call(user, "GET", f"/v1/sessions/{sid}/prompts")[1].get("prompts", []):
            if p["status"] == "pending":
                self.of(user, sid).respond(f"a-{p['prompt'][-12:]}-{time.monotonic_ns()}", p["prompt"], answer)

    def say(self, user: str, sid: str, conv: str, key: str, text: str, timeout: float = 300) -> dict:
        """A message; prompts (approvals) answered yes while it runs."""
        status, out = self.post(user, sid, key, op="message", conversation=conv, text=text)
        assert status == 202, (status, out)

        def done():
            self.answer_prompts(user, sid)
            r = self.status(user, sid, key)
            return r if r.get("status") == "done" else None
        return self.until(done, timeout, f"message {key}")["result"]

    def file(self, user: str, sid: str, key: str, **req) -> dict:
        return self.request(user, sid, key, op="file", **req)

    def transcript(self, user: str, sid: str, conv: str) -> list[dict]:
        from entelia_agent.harness import transcript
        conv = self.of(user, sid).conversations.get(conv, conv)  # a label of this client, or an id
        home = f"/users/{user}/.entelia/conversations/{sid}/{conv}/transcript"
        names = self.file(user, sid, f"ls-{conv}-{time.monotonic_ns()}", action="list", path=home)["ok"]["names"]
        files = {n: self.file(user, sid, f"rd-{conv}-{i}-{time.monotonic_ns()}", action="read", path=f"{home}/{n}")["ok"]["text"]
                 for i, n in enumerate(names)}
        return transcript(files)

    def tools_called(self, user: str, sid: str, conv: str) -> set[str]:
        return {c["name"] for e in self.transcript(user, sid, conv) if e["kind"] == "assistant" for c in e["calls"]}

    def admin_states(self) -> dict:
        token = Path(self.d["admin_token_file"]).read_text().strip()
        r = self.http.get(f"{self.d['engine']}/v1/external/admin/data", headers={"Authorization": f"Bearer {token}"})
        from entelia_std.protocol import state_of
        return state_of(r.json()["data"])[1]


# ---- the scenarios ---------------------------------------------------------------------------------

def s1_built_from_m0(c: Client, ctx: dict) -> str:
    results = c.admin_states()["results"]
    run = results["bootstrap:run"]["ok"]
    assert run["phase"] == "done" and all(v == "done" for v in run["steps"].values()), run
    return f"{len(run['steps'])} steps done from M0"


def s2_session_by_real_authentication(c: Client, ctx: dict) -> str:
    ctx["sid"] = c.session("alice")
    r = httpx.post(f"{c.d['gateway']}/v1/sessions", headers={"Authorization": "Bearer not-a-token"})
    assert r.status_code == 401
    return f"session {ctx['sid']} for alice's Keycloak token; a bad token refused"


def s3_workspace_and_model(c: Client, ctx: dict) -> str:
    sid = ctx["sid"]
    assert "ok" in c.file("alice", sid, "up-plan", action="write", path="/users/alice/notes/plan.md", text=PLAN)
    c.open("alice", sid, "c1")
    out = c.say("alice", sid, "c1", "m1", "Read the file /users/alice/notes/plan.md and tell me its first line.")
    assert "ok" in out, out
    called = c.tools_called("alice", sid, "c1")
    assert "workspace__read" in called, called
    return f"workspace__read used; answer {out['ok']['text'][:80]!r}"


def s4_skills(c: Client, ctx: dict) -> str:
    sid = ctx["sid"]
    assert "ok" in c.file("alice", sid, "up-skill", action="write", path="/users/alice/.entelia/skills/haiku/SKILL.md", text=SKILL)
    out = c.request("alice", sid, "r1", op="refresh", conversation="c1")
    assert "haiku" in json.dumps(out), out
    return "the skill haiku discovered after a refresh"


def s5_package_and_mcp_tools(c: Client, ctx: dict) -> str:
    sid = ctx["sid"]
    pdf = base64.b64encode(document(["Quarterly report", "Revenue grew in Q3"])).decode()
    assert "ok" in c.file("alice", sid, "up-pdf", action="write", path="/users/alice/report.pdf", encoding="base64", data=pdf)
    for attempt in range(3):  # the model copies the base64 data between tools and sometimes garbles it
        out = c.say("alice", sid, "c1", f"m2-{attempt}", "Call workspace__read with path /users/alice/report.pdf and "
                    "encoding base64, then call docs__text with that data, and tell me the text of page 2.")
        if "Revenue grew" in out.get("ok", {}).get("text", ""):
            break
    assert "Revenue grew" in out.get("ok", {}).get("text", ""), out
    out2 = c.say("alice", sid, "c1", "m3", "Use the word_stats tool on the text 'one two three four' and tell me the count.")
    called = c.tools_called("alice", sid, "c1")
    # exact names: gpt-oss sometimes leaks format tokens into a name ("mcp__word_stats<|channel|>…"),
    # which the Agent refuses unknown_tool; such a call is no evidence
    assert {"docs__text", "mcp__word_stats"} <= called and "4" in out2["ok"]["text"], (called, out2)
    return f"docs__text and mcp__word_stats; {out['ok']['text'][:60]!r} / {out2['ok']['text'][:60]!r}"


def s6_sandbox(c: Client, ctx: dict) -> str:
    sid = ctx["sid"]
    out = c.say("alice", sid, "c1", "m4", "Run the command `wc -l notes/plan.md` in the sandbox and tell me the number.")
    events = c.transcript("alice", sid, "c1")
    runs = {x["id"] for e in events if e["kind"] == "assistant" for x in e["calls"] if x["name"] == "sandbox__run"}
    assert runs, {x["name"] for e in events if e["kind"] == "assistant" for x in e["calls"]}
    # the command ran: some run's answer is an exit of 0 whose output counts the plan's 4 lines
    # (a run that could not start answers an error or a nonzero exit, and must not pass)
    def parsed(content):
        if isinstance(content, str):
            try:
                return json.loads(content)
            except ValueError:
                return content
        return content
    results = [parsed(e["content"]) for e in events if e["kind"] == "result" and e["cid"] in runs]
    ran = [r for r in results if isinstance(r, dict) and r.get("ok", {}).get("exit") == 0
           and r["ok"].get("stdout", "").split()[:1] == ["4"]]
    assert ran, results
    assert "4" in out.get("ok", {}).get("text", ""), out
    return f"sandbox__run ran (exit 0, 4 lines); {out['ok']['text']!r:.80}"


def s7_subagent(c: Client, ctx: dict) -> str:
    sid = ctx["sid"]
    for attempt in range(1, 4):  # the model may answer without delegating: a fresh conversation each time
        conv = f"c7-{attempt}-{time.monotonic_ns()}"
        c.open("alice", sid, conv)
        out = c.say("alice", sid, conv, f"m5-{attempt}", "Call agent__delegate with the task 'read "
                    "/users/alice/notes/plan.md and count its lines', the prefix /users/alice/notes and the tools "
                    "[\"workspace__read\"]. Then tell me the number the subagent found, as a digit.", timeout=600)
        events = c.transcript("alice", sid, conv)
        calls = [x for e in events if e["kind"] == "assistant" for x in e["calls"] if x["name"] == "agent__delegate"]
        if calls and any("workspace__read" in (x["input"].get("tools") or []) for x in calls) \
                and "4" in out.get("ok", {}).get("text", ""):  # the plan's 4 lines, found by the subagent
            return f"agent__delegate with workspace__read (attempt {attempt}); {out['ok']['text']!r:.80}"
    raise AssertionError((calls, out))


def _procs_running(marker: str) -> set[int]:
    """The process ids whose command line is ``marker`` (read from /proc): the command itself."""
    found = set()
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            except OSError:
                continue
            if cmd.strip() == marker:  # the sleep itself, not the shell or bwrap around it
                found.add(int(d.name))
    return found


def s8_s9_killed_during_execution(c: Client, ctx: dict) -> str:
    """While a Sandbox command runs: the Agent's, the Sandbox's and the Model's Workers are killed
    (SIGKILL; the Model's container docker-killed) and MinIO with them; then all are started again.
    The message completes; the command ran once (it is never repeated automatically), and the
    answer reports the uncertain call."""
    import threading
    sys.path.insert(0, str(Path(__file__).parent))
    from launch import Reference
    ref = Reference(Path(c.d["config"]))
    sid = ctx["sid"]
    c.open("alice", sid, "c8")
    marker = f"sleep {17 + int(time.time()) % 7}.5"
    key = f"m8-{time.monotonic_ns()}"
    status, out = c.post("alice", sid, key, op="message", conversation="c8",
                         text=f"Run this command in the sandbox, once, with argv exactly "
                              f"[\"/bin/sh\", \"-c\", \"{marker} && echo finished\"]. Then tell me its output.")
    assert status == 202, (status, out)
    seen: set[int] = set()
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            seen.update(_procs_running(marker))
            time.sleep(0.2)
    threading.Thread(target=watch, daemon=True).start()
    c.until(lambda: seen, 180, "the command under way")
    killed = [n for n in ("worker-agent", "worker-sandbox", f"entelia-{c.d.get('name', 'ref')}-worker-model", "minio")
              if n in ref.procs or n in ref.containers]  # MinIO when the storage is S3
    for n in killed:
        ref.kill(n)
    time.sleep(2)
    for n in killed:
        ref.start(n)

    def done():
        c.answer_prompts("alice", sid)
        r = c.status("alice", sid, key)
        return r if r.get("status") == "done" else None
    result = c.until(done, 900, "the message after the kills")["result"]
    time.sleep(3)
    stop.set()
    assert "ok" in result, result
    assert len(seen) == 1, f"the command ran {len(seen)} times: {seen}"
    ctx["s8"] = {"result": result, "seen": seen}
    calls = [e for e in c.transcript("alice", sid, "c8") if e["kind"] == "result"]
    reported = result["ok"].get("uncertain") or []
    return (f"{', '.join(killed)} killed and started; the message completed; the command ran once "
            f"(pid {next(iter(seen))}); uncertain reported: {[u['tool'] for u in reported]}; results "
            f"{[next(iter(e['content'])) + ('/' + e['content']['refused'] if 'refused' in e['content'] else '') for e in calls]}")


def _engine(c: Client, path: str) -> dict:
    token = (Path(c.d["admin_token_file"]).parent / "engine" / "admin.token").read_text().strip()
    return c.http.get(c.d["engine"] + path, headers={"Authorization": f"Bearer {token}"}).json()


def _agent_sizes(c: Client) -> dict[str, int]:
    """Every Agent's committed state, in bytes, by executor (the engine's administration API)."""
    from entelia import codec
    from entelia.wire import Payload
    out = {}
    for i, e in enumerate(_engine(c, "/v1/admin/executors")["executors"]):
        got = codec.decode_typed(Payload.from_json(e["data"]))
        if got and got[0] == "std.agent":
            out[json.dumps(e.get("id", i))] = sum(len(base64.b64decode(d["msg"])) * d["count"] for d in e["data"])
    return out


def _inference_requests(c: Client, start: int, end: int) -> list[int]:
    """The sizes (JSON characters) of the Model requests read in journal records [start, end)."""
    import cbor2
    sizes = []
    while start < end:
        page = _engine(c, f"/v1/admin/journal?from={start}&limit=200")["records"]
        if not page:
            break
        for r in page:
            for step in r["steps"]:
                if step.get("op") != "write":  # a message is written once (then read, and held in states)
                    continue
                for m in step.get("value") or []:
                    try:
                        v = cbor2.loads(base64.b64decode(m["msg"]))
                    except Exception:  # noqa: BLE001 — not a map message
                        continue
                    req = v.get("req") if isinstance(v, dict) else None
                    if isinstance(req, dict) and req.get("op") == "infer":
                        sizes.append(len(json.dumps(req, sort_keys=True, default=str)))
        start = page[-1]["index"] + 1
    return sizes


def s10_long_conversation_bounded(c: Client, ctx: dict) -> str:
    """A long conversation, each turn a tool call, with the user's settings lowering the window so
    compaction runs many times: the Agent's committed state and every Model request stay bounded
    (no growth with the number of turns); the journal grows by a steady amount per turn. Measured
    from committed data: the engine's executors and journal."""
    import os
    turns = int(os.environ.get("S10_TURNS", "30"))
    sid = ctx["sid"]
    settings = {"limits": {"context_chars": 4000, "keep_chars": 1500}}
    assert "ok" in c.file("alice", sid, f"set-{time.monotonic_ns()}", action="write",
                          path="/users/alice/.entelia/settings.json", text=json.dumps(settings))
    c.open("alice", sid, "c10")
    before = _agent_sizes(c)
    length = _engine(c, "/v1/admin/journal?limit=1")["journal_length"]
    filler = "Some context for this turn, kept short but not empty. " * 5
    states, requests, journal = [], [], [length]
    ours = None
    for k in range(turns):
        out = c.say("alice", sid, "c10", f"t10-{k}-{time.monotonic_ns()}",
                    f"Turn {k}. {filler}Read /users/alice/notes/plan.md with the workspace tool and answer with "
                    f"only the number of its lines plus {k}.")
        assert "ok" in out, (k, out)
        sizes = _agent_sizes(c)
        if ours is None:
            ours = next(e for e, n in sizes.items() if before.get(e) != n)
        states.append(sizes[ours])
        n = _engine(c, "/v1/admin/journal?limit=1")["journal_length"]
        requests += _inference_requests(c, journal[-1], n)
        journal.append(n)
    third = max(1, turns // 3)
    # Bounded by the limits, whatever the number of turns: the state before the first turn, plus the
    # window (context_chars), the summary, one turn's tool results (parallel_calls × result_chars)
    # and the answer (output_chars). A real model's turns differ, so no statistic over the turns is
    # asserted; the strict no-growth check is the scripted 200-turn test's (tests/test_agent.py).
    from entelia_agent.harness import LIMITS
    lim = {**LIMITS, **settings["limits"]}
    bound = before[ours] + lim["context_chars"] + lim["summary_chars"] + lim["parallel_calls"] * lim["result_chars"] \
        + lim["output_chars"]
    assert max(states) <= bound, f"the Agent's state over its bound {bound}: {states}"
    early, late = sum(states[third:2 * third]) / third, sum(states[2 * third:]) / len(states[2 * third:])
    assert requests and max(requests) <= LIMITS["request_chars"], max(requests)
    per = [b - a for a, b in zip(journal, journal[1:])]
    assert max(per[2 * third:]) <= 3 * max(per[third:2 * third]), per
    return (f"{turns} turns: Agent state max {max(states)} B (bound {bound} B from its limits), mean {early:.0f} B in "
            f"the middle third, {late:.0f} B in the last; "
            f"{len(requests)} Model requests, max {max(requests)} chars (bound {LIMITS['request_chars']}); "
            f"journal +{min(per)}..{max(per)} records per turn, {journal[-1]} in all")


def _admin(c: Client, key: str, to: str, req: dict, timeout: float = 120) -> dict:
    """One keyed call by the Admin User (the operator) through its end ``to``; its answer."""
    token = Path(c.d["admin_token_file"]).read_text().strip()
    call = {"op": "call", "key": key, "to": to, "req": req}
    c.http.post(f"{c.d['engine']}/v1/external/admin/inputs", headers={"Authorization": f"Bearer {token}"},
                json={"input": base64.b64encode(json.dumps(call).encode()).decode()}).raise_for_status()
    return c.until(lambda: c.admin_states()["results"].get(key), timeout, f"admin {key}")


def _states(c: Client) -> list[tuple]:
    from entelia_std.protocol import state_of
    out = []
    for e in _engine(c, "/v1/admin/executors")["executors"]:
        got = state_of(e["data"])
        out.append((e["executor"], got[0] if got else None, got[1] if got else None))
    return out


def _export_lock(c: Client, dir_: Path) -> dict:
    """The Configurator's committed lock, written where the Workers read it (the operator's step)."""
    [lock] = [x["lock"] for _, t, x in _states(c) if t == "std.configurator"]
    (dir_ / "lock.json").write_text(json.dumps(lock))
    return lock


def _gone(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(") ")[1][0] == "Z"
    except OSError:
        return True


def _contracts(c: Client, start: int) -> tuple[int, list[str]]:
    """The contract checks over the journal window from ``start`` (at most 400 records): the
    states after each prefix in it and its records."""
    from entelia_conformance import checks
    from entelia_std.authz import LocalPolicy
    sys.path.insert(0, str(Path(__file__).parent))
    from launch import POLICY
    n = _engine(c, "/v1/admin/journal?limit=1")["journal_length"]
    start = max(start, n - 400)
    h = [checks.Snapshot(_engine(c, f"/v1/admin/snapshot?prefix={i}")) for i in range(start, n + 1)]
    records = []
    while len(records) < n - start:
        records += _engine(c, f"/v1/admin/journal?from={start + 1 + len(records)}&limit=200")["records"]
    return n - start, checks.all_checks(h, LocalPolicy({"policy": POLICY}).allow, records[:len(h) - 1])


def s11_update_restart_restore(c: Client, ctx: dict) -> str:
    """The supported contracts hold after a package update, an Engine restart and a restore:
    acme/pdf 0.2.0 (compatible) upgraded by the Configurator, the 0.1.0 Worker leaving and one from
    the new environment taking over; the Engine killed and started; then a restore to the journal
    from before the upgrade, the lock back at 0.1.0 and the Workers following it. After each, the
    independent package's tool serves the same session; the contract checks hold over the window."""
    import shutil
    import subprocess
    import yaml
    sys.path.insert(0, str(Path(__file__).parent))
    from launch import Reference
    ref = Reference(Path(c.d["config"]))
    [lock] = [x["lock"] for _, t, x in _states(c) if t == "std.configurator"]
    assert lock["acme/pdf"]["version"] == "0.1.0", "s11 needs the deployment as built (acme/pdf 0.1.0 locked): up again"
    sid = ctx["sid"]
    pdf = base64.b64encode(document(["Quarterly report", "Revenue grew in Q3"])).decode()
    assert "ok" in c.file("alice", sid, f"pdf-{time.monotonic_ns()}", action="write", path="/users/alice/report.pdf",
                          encoding="base64", data=pdf)
    uses = []

    def read_pdf(stage: str) -> None:
        """In a conversation of its own (no earlier answer to repeat): ``docs__text`` is called and
        answered by the package itself (``ok`` with pages, or its own ``not_a_pdf``), which is what
        shows the package served after the change. The model copies the base64 data between tools
        and sometimes garbles it: up to three attempts for the exact text, reported."""
        served = False
        for attempt in range(1, 4):
            conv = f"c11-{stage}-{time.monotonic_ns()}"
            c.open("alice", sid, conv)
            out = c.say("alice", sid, conv, f"p-{stage}-{time.monotonic_ns()}",
                        "Call workspace__read with path /users/alice/report.pdf and encoding base64, then call "
                        "docs__text with that data, and reply with the exact text of page 2 only.")
            events = c.transcript("alice", sid, conv)
            ids = {x["id"] for e in events if e["kind"] == "assistant" for x in e["calls"] if x["name"] == "docs__text"}
            answers = [e["content"] for e in events if e["kind"] == "result" and e["cid"] in ids]
            served |= any(isinstance(a.get("ok"), dict) and "pages" in a["ok"] or a == {"refused": "not_a_pdf"}
                          for a in answers)
            if served and "Revenue grew in Q3" in out.get("ok", {}).get("text", ""):
                uses.append(f"{stage}:exact@{attempt}")
                return
        assert served, (stage, out, answers)
        uses.append(f"{stage}:served")

    read_pdf("before")
    j = _engine(c, "/v1/admin/journal?limit=1")
    prefix, generation = j["journal_length"], j["generation"]

    # the package update: acme/pdf 0.2.0, a new operation and state version 2 accepting 1
    work = ref.dir / "acme-pdf-2"
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(SEL / "examples" / "acme-pdf", work / "project")
    py = work / "project" / "pyproject.toml"
    py.write_text(py.read_text().replace('version = "0.1.0"', 'version = "0.2.0"'))
    mf = work / "project" / "src" / "acme_pdf" / "entelia.yaml"
    manifest = yaml.safe_load(mf.read_text())
    manifest["metadata"]["version"] = "0.2.0"
    manifest["programs"][0]["state"] = {"version": 2, "accepts": [1, 2]}
    manifest["programs"][0]["description"]["operations"]["pages"] = {
        "description": "The number of pages of a PDF document.",
        "input_schema": {"type": "object", "required": ["data"], "properties": {"data": {"type": "string"}}}}
    mf.write_text(yaml.safe_dump(manifest))
    out2 = work / "artifacts"
    (out2 / "wheels").mkdir(parents=True)
    for w in (ref.artifacts / "wheels").glob("entelia*.whl"):
        shutil.copy(w, out2 / "wheels")
    subprocess.run([sys.executable, str(SEL / "scripts" / "artifacts.py"), "add", str(out2), str(work / "project")],
                   check=True, capture_output=True)
    digest = json.loads((out2 / "lock.json").read_text())["acme/pdf"]["digest"]
    got = _admin(c, f"up-{time.monotonic_ns()}", "bootstrap:lookup",
                 {"op": "upgrade", "package": "acme/pdf", "manifest": manifest, "digest": digest})
    assert got == {"ok": {"upgraded": "acme/pdf", "version": "0.2.0"}}, got
    assert _export_lock(c, ref.dir)["acme/pdf"]["version"] == "0.2.0"
    old = ref.procs["worker-acme-pdf"]
    c.until(lambda: _gone(old), 60, "the 0.1.0 Worker leaves")
    first = ref.how["worker-acme-pdf"]["argv"][0]
    ref.how["worker-acme-pdf"]["argv"][0] = str(out2 / "envs" / "acme-pdf" / "bin" / "python")
    ref.start("worker-acme-pdf")
    read_pdf("upgraded")

    # the Engine killed and started on its store
    ref.kill("engine")
    time.sleep(1)
    ref.start("engine")
    c.until(lambda: _engine(c, "/v1/admin/journal?limit=1").get("journal_length"), 60, "the engine back")
    read_pdf("restarted")

    # the restore: the journal before the upgrade; the lock back at 0.1.0, the Workers following it
    g = _engine(c, "/v1/admin/journal?limit=1")["generation"]
    token = (ref.dir / "engine" / "admin.token").read_text().strip()
    r = c.http.post(f"{c.d['engine']}/v1/admin/restore", json={"prefix": prefix, "expected_generation": g},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    restored = r.json()
    assert _export_lock(c, ref.dir)["acme/pdf"]["version"] == "0.1.0"
    check = subprocess.run([sys.executable, "-m", "entelia_packages", "--artifacts", str(ref.artifacts), "check-lock",
                            str(ref.dir / "lock.json")], capture_output=True, text=True)
    assert check.returncode == 0, check.stderr
    new = ref.procs["worker-acme-pdf"]
    c.until(lambda: _gone(new), 60, "the 0.2.0 Worker leaves")
    ref.how["worker-acme-pdf"]["argv"][0] = first
    ref.start("worker-acme-pdf")
    read_pdf("restored")
    window, violations = _contracts(c, prefix)
    assert not violations, violations[:5]
    return (f"0.2.0 upgraded and served; the engine restarted; restored to {prefix} (generation {generation} → "
            f"{restored['generation']}), the lock 0.1.0 again and served; docs__text answered by the package {uses}; "
            f"contracts hold over {window} records")


def _msgs(node, out: list[bytes]) -> None:
    """Every ``msg`` (base64 CBOR) under ``node``, decoded."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "msg" and isinstance(v, str):
                try:
                    out.append(base64.b64decode(v))
                except ValueError:
                    pass
            else:
                _msgs(v, out)
    elif isinstance(node, list):
        for v in node:
            _msgs(v, out)


def s12_isolation_and_no_secret_anywhere(c: Client, ctx: dict) -> str:
    """Security on the deployment: another user of the tenant (bob) reaches nothing of alice's
    session and his own session cannot read her files; a user of another tenant (erin) sees nothing
    and alice cannot delegate to her. Then no secret value (the store's: the model key, MCP's, the
    stream key, MinIO's) and no user bearer token is in any committed state, the journal, any
    process log or any container log of the deployment."""
    import subprocess
    sid = ctx["sid"]
    assert c.call("bob", "GET", f"/v1/sessions/{sid}")[0] == 404
    assert c.post("bob", sid, "x1", op="file", action="read", path="/users/alice/notes/plan.md")[0] == 404
    bobs = c.session("bob")
    got = c.file("bob", bobs, f"x2-{time.monotonic_ns()}", action="read", path="/users/alice/notes/plan.md")
    assert "refused" in got and str(got["refused"]).startswith("out_of_scope"), got
    assert c.call("erin", "GET", f"/v1/sessions/{sid}")[0] == 404
    assert c.call("erin", "POST", "/v1/sessions")[0] == 403  # no grant from her tenant here: refused at once
    assert c.post("alice", sid, f"g-{time.monotonic_ns()}", op="delegate", to="erin", scope=["respond"])[0] == 403

    d = Path(c.d["admin_token_file"]).parent
    secrets = {f"secret {k}": v for k, v in json.loads((d / "secrets.json").read_text()).items() if len(v) >= 12}
    secrets |= {f"token of {u}": t for u, t in c.tokens.items()}
    blobs: list[tuple[str, bytes]] = []
    states = _engine(c, "/v1/admin/executors")
    found: list[bytes] = []
    _msgs(states, found)
    blobs += [("states", b"\n".join(found) + json.dumps(states).encode())]
    n = _engine(c, "/v1/admin/journal?limit=1")["journal_length"]
    start, records = 1, 0
    while start <= n:
        page = _engine(c, f"/v1/admin/journal?from={start}&limit=500")
        if not page["records"]:
            break
        found = []
        _msgs(page, found)
        blobs.append((f"journal {start}", b"\n".join(found) + json.dumps(page).encode()))
        records += len(page["records"])
        start = page["records"][-1]["index"] + 1
    logs = sorted((d / "logs").glob("*.log"))
    blobs += [(f"log {f.name}", f.read_bytes()) for f in logs]
    containers = json.loads((d / "pids.json").read_text())["containers"]
    for name in containers:
        out = subprocess.run(["docker", "logs", name], capture_output=True)
        blobs.append((f"container {name}", out.stdout + out.stderr))
    # the scan's own control: what is legitimately committed is found in the decoded states and journal
    assert any(sid.encode() in b for w, b in blobs if w == "states"), "the scan cannot see the states"
    assert any(b"/users/alice/notes/plan.md" in b for w, b in blobs if w.startswith("journal")), "nor the journal"
    leaks = [(what, where) for what, v in secrets.items() for where, b in blobs if v.encode() in b]
    assert not leaks, leaks  # names only: never the values
    return (f"bob and erin reach nothing of alice's; {len(secrets)} secrets and tokens absent from the states, "
            f"{records} journal records, {len(logs)} process logs and {len(containers)} container logs")


def s13_backup_under_load_and_recovery(c: Client, ctx: dict) -> str:
    """Backup (store-sqlite.md): ``entelia-server backup`` taken while a message runs gives a copy
    that verifies (SQ-5). Disaster recovery as the Engine allows it: everything that uses the store
    stopped, a backup taken, the store lost, the Engine started from the copy, the rest started
    again. Then the same session's conversation goes on, and the journal is the copy's."""
    import shutil
    import subprocess
    sys.path.insert(0, str(Path(__file__).parent))
    from launch import Reference
    ref = Reference(Path(c.d["config"]))
    sid = ctx["sid"]
    engine = ref.dir / "engine"
    binary = ref.how["engine"]["argv"][0]
    c.open("alice", sid, "c13")
    key = f"m13-{time.monotonic_ns()}"
    assert c.post("alice", sid, key, op="message", conversation="c13",
                  text="Read /users/alice/notes/plan.md and tell me how many lines it has.")[0] == 202
    out = subprocess.run([binary, "backup", str(ref.dir / "backup-load.db"), "--config", "server.toml"], cwd=engine,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and "(verified)" in out.stdout, out.stderr
    c.until(lambda: c.status("alice", sid, key).get("status") == "done", 300,
            "the message under the backup")

    users = [n for n in ref.procs if n.startswith("worker-") or n == "gateway"] + \
        [n for n in ref.containers if "-worker-" in n]
    for n in users:  # nothing uses the store after the copy (the condition for putting it back)
        ref.kill(n)
    time.sleep(2)
    length = _engine(c, "/v1/admin/journal?limit=1")["journal_length"]
    out = subprocess.run([binary, "backup", str(ref.dir / "backup-dr.db"), "--config", "server.toml"], cwd=engine,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    ref.kill("engine")
    time.sleep(1)
    lost = ref.dir / "lost"
    lost.mkdir()
    for f in engine.glob("state.db*"):  # the store lost
        f.rename(lost / f.name)
    shutil.copy(ref.dir / "backup-dr.db", engine / "state.db")
    ref.start("engine")
    c.until(lambda: _engine(c, "/v1/admin/journal?limit=1").get("journal_length") is not None, 60, "the engine back")
    assert _engine(c, "/v1/admin/journal?limit=1")["journal_length"] == length
    for n in users:
        ref.start(n)
    c.until(lambda: c.call("alice", "GET", f"/v1/sessions/{sid}")[0] == 200, 120, "the gateway back")
    out = c.say("alice", sid, "c13", f"m13b-{time.monotonic_ns()}", "And what is its first line?", timeout=600)
    assert "ok" in out and "Plan" in out["ok"]["text"], out
    return (f"a backup under load verified; recovery from a quiesced backup ({length} records): the conversation "
            f"goes on ({out['ok']['text'][:50]!r})")


def _rss_mb(pid: int) -> float:
    """Resident memory of ``pid`` and its descendants, in MB (from /proc)."""
    kids = {pid}
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if int((d / "stat").read_text().split(") ")[1].split()[1]) in kids:
                    kids.add(int(d.name))
            except (OSError, ValueError, IndexError):
                pass
    total = 0
    for k in kids:
        try:
            total += int(next(x for x in (Path(f"/proc/{k}/status").read_text().splitlines()) if x.startswith("VmRSS")).split()[1])
        except (OSError, StopIteration):
            pass
    return total / 1024


def s14_concurrent_sessions_measured(c: Client, ctx: dict) -> str:
    """Operational measurement (no pass line before data): eight sessions at once (alice and bob),
    each a conversation and a message using the Workspace; every one completes. Reported:
    latency per message (p50, max), the journal's growth, and resident memory per process."""
    import concurrent.futures as cf
    import os
    sys.path.insert(0, str(Path(__file__).parent))
    from launch import Reference
    ref = Reference(Path(c.d["config"]))
    n = int(os.environ.get("S14_SESSIONS", "8"))
    users = ["alice" if i % 2 == 0 else "bob" for i in range(n)]
    for u in set(users):  # bob's own plan, in his scope
        sid = c.session(u)
        assert "ok" in c.file(u, sid, f"p-{u}-{time.monotonic_ns()}", action="write",
                              path=f"/users/{u}/notes/plan.md", text=PLAN)
    before = _engine(c, "/v1/admin/journal?limit=1")["journal_length"]

    def one(i: int) -> float:
        u = users[i]
        cl = Client(c.d)
        cl.tokens = dict(c.tokens)
        t = time.monotonic()
        sid = cl.session(u)
        cl.open(u, sid, "c14")
        out = cl.say(u, sid, "c14", "m14", f"Call workspace__read with path /users/{u}/notes/plan.md and tell me "
                     "its first line.", timeout=600)
        assert "ok" in out and "Plan" in out["ok"]["text"], (u, out)
        return time.monotonic() - t
    t0 = time.monotonic()
    with cf.ThreadPoolExecutor(n) as pool:
        lat = sorted(pool.map(one, range(n)))
    wall = time.monotonic() - t0
    after = _engine(c, "/v1/admin/journal?limit=1")["journal_length"]
    mem = {k: round(_rss_mb(v)) for k, v in sorted(ref.procs.items()) if k.startswith(("engine", "gateway", "worker-"))}
    return (f"{n} sessions at once in {wall:.0f} s; per session (create, open, message) p50 {lat[n // 2]:.1f} s, "
            f"max {lat[-1]:.1f} s; journal +{after - before} records ({(after - before) / wall:.0f}/s); RSS MB {mem}")


SCENARIOS = [s1_built_from_m0, s2_session_by_real_authentication, s3_workspace_and_model, s4_skills,
             s5_package_and_mcp_tools, s6_sandbox, s7_subagent, s8_s9_killed_during_execution,
             s10_long_conversation_bounded, s11_update_restart_restore,
             s12_isolation_and_no_secret_anywhere, s13_backup_under_load_and_recovery,
             s14_concurrent_sessions_measured]


def main() -> None:
    deployment = json.loads(Path(sys.argv[1]).read_text())
    only = set(sys.argv[2:])
    c, ctx, failed = Client(deployment), {}, 0
    for s in SCENARIOS:
        if only and s.__name__.split("_")[0] not in only:
            continue
        t = time.monotonic()
        try:
            evidence = s(c, ctx)
            print(f"PASS {s.__name__} ({time.monotonic() - t:.1f}s): {evidence}", flush=True)
        except Exception as e:  # noqa: BLE001 — every scenario reported
            failed += 1
            print(f"FAIL {s.__name__} ({time.monotonic() - t:.1f}s): {e!r}", flush=True)
            traceback.print_exc(limit=3)
    sys.exit(failed)


if __name__ == "__main__":
    main()
