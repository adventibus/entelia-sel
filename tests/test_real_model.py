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

ALICE = "tok-alice"
PLAN = "/users/alice/notes/plan.md"
MODEL = "openai/gpt-oss-20b"

pytestmark = pytest.mark.skipif(not (os.environ.get("ENTELIA_REAL_MODEL") == "1" and os.environ.get("OPENROUTER_KEY")),
                                reason="a real-model run: set ENTELIA_REAL_MODEL=1 and OPENROUTER_KEY")


def real_model(doc: dict) -> None:
    doc["services"]["model"]["init"] = {"target": {"driver": "openai-compatible", "service": "openrouter"},
                                        "model": MODEL, "options": {"maxTokens": 2048}}


def post(d, sid: str, key: str, **body) -> dict:
    status, out = d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": key, **body})
    assert status == 202, out
    return d.done(ALICE, sid, key, timeout=240)["result"]


@pytest.mark.definition(real_model, {})
def test_gpt_oss_uses_discovered_tools_and_keeps_the_conversation(deployment):
    d = deployment
    sid = d.session(ALICE)
    assert post(d, sid, "c1", op="open") == {"ok": {"conversation": "c1"}}
    lines = (d.dir / "ws" / PLAN.lstrip("/")).read_text().splitlines()

    first = post(d, sid, "m1", op="message", conversation="c1", text=(
        f"Count the lines of the file {PLAN} by running `wc -l plan.md` in the sandbox with dir "
        "/users/alice/notes. Do not ask me anything. Answer with the number only."))
    assert "ok" in first, first
    assert str(len(lines)) in first["ok"]["text"], first
    runs = [json.loads(r)["argv"] for r in (d.dir / "sandbox.log").read_text().splitlines()]
    assert runs and runs[0][0] == "wc", runs  # the command ran, through the Sandbox service

    second = post(d, sid, "m2", op="message", conversation="c1", text=(
        "Now read that same file with the workspace tool and tell me its first line, exactly."))
    assert "ok" in second, second
    assert lines[0].strip("# ").strip() in second["ok"]["text"], second  # "that same file": the context

    assert post(d, sid, "x1", op="close", conversation="c1") == {"ok": {}}
    root = d.dir / "ws" / "users" / "alice" / ".entelia" / "conversations" / "c1" / "transcript"
    events = [json.loads(f.read_text()) for f in sorted(root.glob("*.json"))]
    called = {c["name"] for e in events if e["kind"] == "assistant" for c in e["calls"]}
    assert "sandbox__run" in called and "workspace__read" in called, called
    print(f"\n{MODEL}: {first['ok']['text']!r} / {second['ok']['text']!r}; calls {sorted(called)}")
