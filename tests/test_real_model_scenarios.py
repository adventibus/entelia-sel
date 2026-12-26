"""The Agent's scenarios with a real model (docs/plans/completion-goal.md of ``entelia``): those that
``test_real_model.py`` (plain conversation, files, Sandbox, close) does not have.

Opt-in and billed, as there. The model is free in what it says, so a scenario that needs it to make a
call tries up to three conversations; what the system guarantees is checked each time."""

from __future__ import annotations

import json
import re
import time

import pytest
from deployment import until
from entelia_agent import harness

import test_real_model as real
from invocations import invoked_once, same_command
from test_external_effects import listed, lose_a_run, resolve, runs

ALICE, MODEL = real.ALICE, real.MODEL
PLAN = real.PLAN
pytestmark = real.pytestmark


def with_approval(doc: dict) -> None:
    real.real_model(doc)
    doc["services"]["sessions"]["init"]["target"]["init"]["approval"] = ["sandbox__run"]


def agents(d) -> dict[str, dict]:
    return {x: s for x, t, s, _ in d.states() if t == "std.agent"}


def waiting(d, purpose: str) -> bool:
    """A call the Agent sent for ``purpose`` (agent.md II.3: ``pending``) is open."""
    return any(c["purpose"] == purpose for s in agents(d).values() for c in s.get("pending", {}).values())


def opened(d, sid: str, key: str) -> None:
    assert "ok" in real.post(d, sid, key, op="open")


def say(d, sid: str, key: str, text: str, conversation: str = "c1") -> dict:
    out = real.post(d, sid, key, op="message", conversation=conversation, text=text)
    print(f"{key}: {json.dumps(out)[:300]}")
    return out


@pytest.mark.definition(real.real_model, {})
def test_several_tools_in_one_turn(deployment):
    d = deployment
    sid = d.session(ALICE)
    for n in range(3):
        opened(d, sid, f"c{n}")
        out = say(d, sid, f"m{n}", f"Do these three things with your tools, all in the same step if you can: read {PLAN} with "
                  "the workspace tool; run `echo blue-42` in the sandbox with dir /users/alice/notes; count the words of "
                  "'one two three' with the word statistics tool. Do not ask me anything. Then give the three results.", f"c{n}")
        called = {c["name"] for e in real.transcript(d) if e["kind"] == "assistant" for c in e["calls"]}
        if {"workspace__read", "sandbox__run"} <= called and "blue-42" in out.get("ok", {}).get("text", ""):
            break
        real.post(d, sid, f"x{n}", op="close", conversation=f"c{n}")
    else:
        raise AssertionError((called, out))
    most = max(sum(w["status"] == "SENT" for w in (x.get("work") or {}).values()) for snap in d.history() for x in snap.of("std.agent").values())
    print("calls outstanding at once:", most)


@pytest.mark.definition(with_approval, {})
def test_an_approval_holds_no_worker_however_long_the_user_is_silent(deployment):
    """The user is silent for half a minute; no right on the Agent is held meanwhile, and every Worker is
    replaced before the answer."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    d.post(ALICE, sid, "m1", {"op": "message", "conversation": "c1", "text":
                              "Run exactly `echo approved-7` in the sandbox, with dir /users/alice/notes, and tell me its output."})
    [ask] = until(lambda: d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"], 240, "the question")
    assert (ask["kind"], ask["tool"]) == ("approve", "sandbox__run"), ask
    [agent] = agents(d)
    admin, held, began = d.server.admin(), 0, time.monotonic()
    time.sleep(3)  # what was still being committed when the question appeared
    before = agents(d)[agent]
    while time.monotonic() - began < 30:
        held += any(r["executor"] == agent for r in admin.rights())
        time.sleep(0.1)
    assert held == 0 and agents(d)[agent] == before and not runs(d)
    for name in list(d.workers):
        d.kill_worker(name)
    d.start_pools(generation=2)
    n = 0
    while True:  # the model may ask to run something once more
        assert d.respond(ALICE, sid, ask["prompt"], f"a{n}", {"choice": "approve"})[0] == 202
        n += 1

        def step(done=ask["prompt"]):
            r = d.request(ALICE, sid, "m1")
            more = [p for p in d.call("GET", f"/v1/sessions/{sid}/prompts", ALICE)[1]["prompts"] if p["prompt"] != done]
            return r if r.get("status") == "done" else more and more[0]
        got = until(step, 240, "the answer")
        if got.get("status") == "done":
            break
        ask = got
    assert "approved-7" in got["result"]["ok"]["text"], got
    assert 1 <= len(runs(d)) <= n


@pytest.mark.definition(real.real_model, {})
def test_a_subagent_with_less_than_its_parent(deployment):
    d = deployment
    sid = d.session(ALICE)
    for n in range(3):
        opened(d, sid, f"c{n}")
        out = say(d, sid, f"m{n}", f"Call agent__task with the text 'read {PLAN} and report its first line exactly', the prefix "
                  "/users/alice/notes and allow [\"workspace__read\"]. Then tell me what the helper reported.", f"c{n}")
        children = {who: x for snap in d.history() for who, x in snap.of("std.agent").items() if x.get("once")}
        if children and "ok" in out:
            break
    else:
        raise AssertionError(out)
    for x in children.values():  # what it may call is what it was given, and no more
        assert x["allow"] == ["workspace__read"], x
    until(lambda: not [s for s in agents(d).values() if s.get("once")], 60, "the subagent ended")


@pytest.mark.pools({"agents": ["entelia/agent"], "rest": ["entelia/core", "entelia/session", "entelia/model", "entelia/interaction",
                                                            "entelia/auth", "entelia/workspace", "entelia/sandbox", "entelia/mcp"]})
@pytest.mark.definition(real.real_model, {})
def test_the_agents_worker_is_killed_while_the_model_thinks_and_while_a_tool_runs(deployment):
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    d.post(ALICE, sid, "m1", {"op": "message", "conversation": "c1", "text":
                              "Run exactly `echo survived-9` in the sandbox, with dir /users/alice/notes, and tell me its output."})
    hold = d.dir / "hold"
    hold.write_text("")
    until(lambda: waiting(d, "infer"), 60, "an inference under way")
    d.kill_worker("agents-1")
    d.start_worker("agents-2", "agents")
    until(lambda: waiting(d, "invoke") and runs(d), 240, "a tool call under way")
    d.kill_worker("agents-2")
    hold.unlink()
    d.start_worker("agents-3", "agents")
    out = d.done(ALICE, sid, "m1", timeout=240)["result"]
    assert "survived-9" in out["ok"]["text"], out
    made = invoked_once(d)  # no call was invoked twice, whatever the model asked for anew
    print(f"runs: {len(made)}; asked for again by the model: {same_command(made)}")  # the model's measure


@pytest.mark.definition(real.real_model, {})
def test_an_unknown_effect_is_told_and_settled(deployment):
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    out = lose_a_run(d, sid, "m1", "Run exactly `sh -c 'echo once > made.txt'` in the sandbox, with dir /users/alice, once. "
                     "If its effect is uncertain, do not run anything else: tell me so.")
    print("told:", out["text"][:300])
    [u] = out["unknown"]
    assert [e["call_id"] for e in listed(d, sid)["unresolved"]] == [u["call_id"]] and len(runs(d)) == 1
    assert "ok" in resolve(d, sid, "r1", u["call_id"], "not_happened", "made.txt is not there")
    until(lambda: listed(d, sid)["unresolved"] == [], 60, "settled")
    assert "ok" in say(d, sid, "m2", "I checked the directory myself and recorded it: the command did not happen, so it is safe. I decide "
                       "that it is to be run now, as a new call. Call sandbox__run with the same command and dir.")
    assert len(runs(d)) >= 2 and (d.dir / "ws" / "users" / "alice" / "made.txt").read_text() == "once\n"
    invoked_once(d)  # the uncertain call never ran again; what ran after is a call of its own


@pytest.mark.definition(real.real_model, {})
def test_a_long_conversation_does_not_grow(deployment):
    """40 turns over a small window: the Agent's state stays within its limits, and the model's own summaries
    take the place of what left it. The first turn's fact is asked for once it is in a summary only. (How many
    summaries of summaries a model carries a fact through is the model's; the whole conversation is in the archive.)"""
    d = deployment
    sid = d.session(ALICE)
    window = 4000
    real.post(d, sid, "s", op="file", action="write", path="/users/alice/.entelia/settings.json",
              text=json.dumps({"limits": {"context_chars": window, "keep_chars": 1500}}))
    opened(d, sid, "c1")
    say(d, sid, "m0", "Remember this for later, it is important: my project's code name is HERON-31. Answer only: noted.")
    sizes, recalled = [], None
    for n in range(1, 40):
        assert "ok" in say(d, sid, f"m{n}", f"Note {n}: the meeting of day {n} is about topic number {n * 7}. " + "It is short. " * 12
                           + "Answer in five words at most, without any tool.")
        [a] = agents(d).values()
        sizes.append(len(json.dumps(a)))
        if recalled is None and a["summary_through"] >= 1:
            recalled = say(d, sid, "q", "What is my project's code name?")["ok"]["text"]
            assert "HERON31" in re.sub(r"[^A-Z0-9]", "", recalled), (recalled, a["summary"])
    print("agent state, bytes:", sizes)
    assert a["summary"] and recalled
    assert max(sizes) <= 2 * window + harness.LIMITS["summary_chars"] + 16000, sizes  # agent.md §5.4: whatever the turns
    assert sorted(sizes[20:])[10] <= sorted(sizes[:20])[10] + window, sizes  # and it does not grow with them
