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
            v = test()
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
        home = f"/users/{user}/.entelia/conversations/{conv}/transcript"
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
    out = c.say("alice", sid, "c1", "m2", "Use the PDF tool to read /users/alice/report.pdf (read its bytes with "
                "encoding base64 first) and tell me the text of page 2.")
    out2 = c.say("alice", sid, "c1", "m3", "Use the word_stats tool on the text 'one two three four' and tell me the count.")
    called = c.tools_called("alice", sid, "c1")
    assert "docs__text" in called and any(t.startswith("mcp__") for t in called), called
    return f"docs__text and {sorted(t for t in called if t.startswith('mcp__'))}; {out['ok']['text'][:60]!r} / {out2['ok']['text'][:60]!r}"


def s6_sandbox(c: Client, ctx: dict) -> str:
    sid = ctx["sid"]
    out = c.say("alice", sid, "c1", "m4", "Run the command `wc -l notes/plan.md` in the sandbox and tell me the number.")
    called = c.tools_called("alice", sid, "c1")
    assert "sandbox__run" in called, called
    return f"sandbox__run used; {out.get('ok', {}).get('text', out)!r:.80}"


def s7_subagent(c: Client, ctx: dict) -> str:
    sid = ctx["sid"]
    out = c.say("alice", sid, "c1", "m5", "Delegate to a subagent the task of reading /users/alice/notes/plan.md and "
                "counting its lines: give it the prefix /users/alice/notes and the tool workspace__read. Then tell "
                "me the number it found, as a digit.", timeout=600)
    events = c.transcript("alice", sid, "c1")
    calls = [x for e in events if e["kind"] == "assistant" for x in e["calls"] if x["name"] == "agent__delegate"]
    assert calls and any("workspace__read" in x["input"].get("tools", []) for x in calls), calls
    assert "4" in out.get("ok", {}).get("text", ""), out  # the plan's 4 lines, found by the subagent
    return f"agent__delegate with workspace__read; {out['ok']['text']!r:.80}"


SCENARIOS = [s1_built_from_m0, s2_session_by_real_authentication, s3_workspace_and_model, s4_skills,
             s5_package_and_mcp_tools, s6_sandbox, s7_subagent]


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
