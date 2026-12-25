"""Agent Worker failure at the harness's boundaries (docs/plans/sel-target.md §13, item 19). The
Agent runs alone in its pool (``agent``); its Worker is killed while the Agent waits for the
model, while it waits for a tool, and after the tool has answered but before the Agent read the
answer. Each time a new Agent Worker resumes from the committed state and the task completes, with
the tool's external effect made once: each call invoked at most once (``invocations.py``), while every task asks
for the same command anew, a call of its own that runs."""

from __future__ import annotations

import json

from deployment import until
from invocations import invoked_once, same_command

ALICE = "tok-alice"
TASK = "summarize /users/alice/notes/plan.md"


def test_agent_worker_recovers_at_each_harness_boundary(deployment):
    d = deployment
    d.kill_worker("agents-1")  # the Agent alone in its pool, the model and the user's part in another
    d.start_worker("agent-1", "agent")
    d.start_worker("assist-1", "assist")
    sid = d.session(ALICE)
    model_hold, hold = d.dir / "model-hold", d.dir / "hold"
    sandbox_log, model_log = d.dir / "sandbox.log", d.dir / "model.log"

    def lines(p) -> int:
        return len(p.read_text().splitlines()) if p.exists() else 0

    def waiting(what: str) -> bool:
        """The Agent has a call outstanding for ``what`` (an inference, a tool call)."""
        purpose = {"infer": "infer", "tool": "invoke"}[what]  # the Agent's purposes (agent.md II.3)
        return any(c["purpose"] == purpose for _, t, x, _ in d.states() if t == "std.agent" for c in x.get("calls", {}).values())

    def sandbox_done() -> set[str]:
        """The runs recorded done, by end and key (an ended Agent's go with its channels, T0″)."""
        return {json.dumps([e["job"]["via"], e["job"]["key"]]) for _, t, x, _ in d.states() if t == "std.sandbox"
                for e in x["record"] if e["st"] == "done" and e["job"]["req"]["op"] == "run"}

    def submit(key: str) -> None:
        status, body = d.post(ALICE, sid, key, {"text": TASK})
        assert status == 202, body

    answered: set[str] = set()

    def finished(key: str) -> str:
        """The task's result, answering the question the script asks the user on the way."""
        def step() -> dict | None:
            r = d.request(ALICE, sid, key)
            if r.get("status") == "done":
                return r
            for p in d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"]:
                if p["prompt"] not in answered:
                    answered.add(p["prompt"])
                    d.respond(ALICE, sid, p["prompt"], f"r-{p['prompt']}", "yes")
            return None
        return until(step, 90, f"{key} done")["result"]["ok"]["text"]

    # 1. waiting for the model: the inference is held; the Agent's Worker dies; a new one resumes
    model_hold.write_text("")
    n = lines(model_log)
    submit("t1")
    until(lambda: waiting("infer") and lines(model_log) > n, what="the inference held")
    d.kill_worker("agent-1")
    d.start_worker("agent-2", "agent")
    model_hold.unlink()
    assert "lines: 3" in finished("t1")

    # 2. waiting for a tool: the Sandbox run is held; the Agent's Worker dies; a new one resumes
    hold.write_text("")
    runs = lines(sandbox_log)
    submit("t2")
    until(lambda: lines(sandbox_log) == runs + 1 and waiting("tool"), what="the run held")
    d.kill_worker("agent-2")
    d.start_worker("agent-3", "agent")
    hold.unlink()
    assert "lines: 3" in finished("t2")
    assert lines(sandbox_log) == runs + 1  # the command ran once

    # 3. taking a result in: the tool answers while no Agent Worker runs; a new one reads it
    hold.write_text("")
    runs, done = lines(sandbox_log), sandbox_done()
    submit("t3")
    until(lambda: lines(sandbox_log) == runs + 1 and waiting("tool"), what="the run held")
    d.kill_worker("agent-3")
    hold.unlink()
    until(lambda: len(sandbox_done() - done) == 1, what="the Sandbox answered")
    assert waiting("tool")  # the answer is on its channel, unread
    d.start_worker("agent-4", "agent")
    assert "lines: 3" in finished("t3")
    assert lines(sandbox_log) == runs + 1
    assert all(json.loads(r)["call_id"] for r in sandbox_log.read_text().splitlines())
    made = invoked_once(d)  # no call of the three invoked twice
    assert len(made) == 3 and same_command(made) == 2  # one command, asked for by three calls: each ran
