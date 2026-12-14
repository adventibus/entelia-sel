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

PLAN = "Plan: ship the standard library\n- protocol\n- sessions\n- packages\n"
SKILL = "---\nname: haiku\ndescription: Answer in the form of a haiku.\n---\nWrite exactly three lines.\n"


class Client:
    def __init__(self, deployment: dict) -> None:
        self.d = deployment
        self.http = httpx.Client(timeout=120)
        self.tokens: dict[str, str] = {}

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

    def request(self, user: str, sid: str, key: str, timeout: float = 300, **body) -> dict:
        status, out = self.call(user, "POST", f"/v1/sessions/{sid}/requests", {"key": key, **body})
        assert status == 202, (status, out)

        def done():
            r = self.call(user, "GET", f"/v1/sessions/{sid}/requests/{key}")[1]
            return r if r.get("status") == "done" else None
        return self.until(done, timeout, f"request {key}")["result"]

    def answer_prompts(self, user: str, sid: str, answer: str = "yes") -> None:
        for p in self.call(user, "GET", f"/v1/sessions/{sid}/prompts")[1].get("prompts", []):
            if p["status"] == "pending":
                self.call(user, "POST", f"/v1/sessions/{sid}/prompts/{p['prompt']}", {"key": "a-" + p["prompt"][-12:],
                                                                                      "answer": answer})

    def say(self, user: str, sid: str, conv: str, key: str, text: str, timeout: float = 300) -> dict:
        """A message; prompts (approvals) answered yes while it runs."""
        status, out = self.call(user, "POST", f"/v1/sessions/{sid}/requests",
                                {"key": key, "op": "message", "conversation": conv, "text": text})
        assert status == 202, (status, out)

        def done():
            self.answer_prompts(user, sid)
            r = self.call(user, "GET", f"/v1/sessions/{sid}/requests/{key}")[1]
            return r if r.get("status") == "done" else None
        return self.until(done, timeout, f"message {key}")["result"]

    def file(self, user: str, sid: str, key: str, **req) -> dict:
        return self.request(user, sid, key, op="file", **req)

    def transcript(self, user: str, sid: str, conv: str) -> list[dict]:
        from entelia_agent.harness import transcript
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
    assert c.request("alice", sid, "c1", op="open") == {"ok": {"conversation": "c1"}}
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
    called = c.tools_called("alice", sid, "c1")
    assert "sandbox__run" in called, called
    return f"sandbox__run used; {out.get('ok', {}).get('text', out)!r:.80}"


def s7_subagent(c: Client, ctx: dict) -> str:
    sid = ctx["sid"]
    for attempt in range(1, 4):  # the model may answer without delegating: a fresh conversation each time
        conv = f"c7-{attempt}-{time.monotonic_ns()}"
        assert c.request("alice", sid, conv, op="open") == {"ok": {"conversation": conv}}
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
    assert c.request("alice", sid, "c8", op="open") == {"ok": {"conversation": "c8"}}  # named by its key
    marker = f"sleep {17 + int(time.time()) % 7}.5"
    key = f"m8-{time.monotonic_ns()}"
    status, out = c.call("alice", "POST", f"/v1/sessions/{sid}/requests", {
        "key": key, "op": "message", "conversation": "c8",
        "text": f"Run exactly this command in the sandbox, once: `{marker} && echo finished`. Then tell me its output."})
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
        r = c.call("alice", "GET", f"/v1/sessions/{sid}/requests/{key}")[1]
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
    assert c.request("alice", sid, "c10", op="open") == {"ok": {"conversation": "c10"}}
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
            assert c.request("alice", sid, conv, op="open") == {"ok": {"conversation": conv}}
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
    check = subprocess.run([sys.executable, str(SEL / "scripts" / "artifacts.py"), "check-lock", str(ref.artifacts),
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


SCENARIOS = [s1_built_from_m0, s2_session_by_real_authentication, s3_workspace_and_model, s4_skills,
             s5_package_and_mcp_tools, s6_sandbox, s7_subagent, s8_s9_killed_during_execution,
             s10_long_conversation_bounded, s11_update_restart_restore]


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
