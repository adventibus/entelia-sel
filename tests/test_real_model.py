"""The General Agent with a real model (production.md B: the reference backend replaced without
changing the Agent): ``openai/gpt-oss-20b`` through OpenRouter, by the Model service's
``openai-compatible`` driver. The Agent discovers its tools from the services' descriptions, calls
the Workspace and the Sandbox, and keeps the conversation's context across turns.

Opt-in: runs only with ``ENTELIA_REAL_MODEL=1`` and ``OPENROUTER_KEY`` in the environment (the key
goes to the Worker's secrets file only, never into a state). Billed; a model's answers vary, so the
checks are on what the system guarantees and on facts any correct answer contains."""

from __future__ import annotations

import json
import os

import pytest
from entelia_agent import harness

ALICE = "tok-alice"
PLAN = "/users/alice/notes/plan.md"
MODEL = "openai/gpt-oss-20b"

pytestmark = pytest.mark.skipif(not (os.environ.get("ENTELIA_REAL_MODEL") == "1" and os.environ.get("OPENROUTER_KEY")),
                                reason="a real-model run: set ENTELIA_REAL_MODEL=1 and OPENROUTER_KEY")


def real_model(doc: dict) -> None:
    doc["services"]["model"]["init"] = {"target": {"driver": "openai-compatible", "service": "openrouter"},
                                        "model": MODEL, "options": {"maxTokens": 2048}}


def post(d, sid: str, key: str, **body) -> dict:
    status, out = d.post(ALICE, sid, key, {**body})
    assert status == 202, out
    try:
        return d.done(ALICE, sid, key, timeout=240)["result"]
    except AssertionError:  # what the Agent waits for, and the Model's last answers (states hold no secret)
        for _, t, x, _ in d.states():
            if t == "std.agent":
                print("agent:", {f: x.get(f) for f in ("phase", "work", "inbox", "found")})
            if t == "std.model":
                print("model:", [{f: e.get(f) for f in ("key", "st", "out")} for e in x["record"][-3:]])
        raise


def transcript(d) -> list[dict]:
    roots = list((d.dir / "ws" / "users" / "alice" / ".entelia" / "conversations").glob("*/*/transcript"))  # its one conversation
    return harness.transcript({f.name: f.read_text() for f in roots[0].glob("*.json")}) if roots else []  # one session


@pytest.mark.definition(real_model, {})
def test_gpt_oss_uses_discovered_tools_and_keeps_the_conversation(deployment):
    try:
        check(deployment)
    except AssertionError:  # the conversation so far, from its archive: what the model asked and got
        for e in transcript(deployment):
            print("event:", json.dumps(e)[:400])
        raise


def check(d) -> None:
    sid = d.session(ALICE)
    assert "ok" in post(d, sid, "c1", op="open")
    lines = (d.dir / "ws" / PLAN.lstrip("/")).read_text().splitlines()

    first = post(d, sid, "m1", op="message", conversation="c1", text=(
        f"Count the lines of the file {PLAN} by running `wc -l plan.md` in the sandbox with dir "
        "/users/alice/notes. Do not ask me anything. Answer with the number only."))
    assert "ok" in first, first
    assert str(len(lines)) in first["ok"]["text"], first
    runs = [json.loads(r)["argv"] for r in (d.dir / "sandbox.log").read_text().splitlines()]
    assert any("wc" in " ".join(argv) for argv in runs), runs  # it ran (directly or via a shell), in the Sandbox

    for n in range(3):  # a provider may refuse a call the model wrote wrongly (an input its schema does not allow)
        second = post(d, sid, f"m2-{n}", op="message", conversation="c1", text=(
            "Now read that same file with the workspace tool and tell me its first line, exactly."))
        if "backend_error" not in second["ok"]["text"]:
            break
    assert "ok" in second, second
    assert lines[0].strip("# ").strip() in second["ok"]["text"], second  # "that same file": the context

    assert post(d, sid, "x1", op="close", conversation="c1") == {"ok": {}}
    events = transcript(d)
    called = {c["name"] for e in events if e["kind"] == "assistant" for c in e["calls"]}
    assert "sandbox__run" in called and "workspace__read" in called, called
    # streamed output (entelia_std.stream): the model's deltas reached the principal, not committed;
    # the last turn's text deltas are the committed answer (its tool calls came as fragments)
    import httpx
    r = httpx.get(f"{d.gateway_url}/v1/sessions/{sid}/stream?from=0", headers={"Authorization": f"Bearer {ALICE}"})
    streamed = [json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: ")]
    assert streamed and all(e["committed"] is False for e in streamed), r.text[:300]
    last = max(e["turn"] for e in streamed)
    ends = [i for i, e in enumerate(streamed) if e.get("end") and e["turn"] == last]
    begin = ends[-2] + 1 if len(ends) > 1 else next(i for i, e in enumerate(streamed) if e["turn"] == last)
    assert "".join(e.get("delta", "") for e in streamed[begin:ends[-1]]) == second["ok"]["text"]
    print(f"\n{MODEL}: {first['ok']['text']!r} / {second['ok']['text']!r}; calls {sorted(called)}")
