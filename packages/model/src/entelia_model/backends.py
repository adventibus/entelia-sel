"""The Model's backends (SEL16): scripted models for tests and the Claude adapter."""

from __future__ import annotations

import json
from typing import Any, Callable

from entelia_std import runtime

SCRIPTS: dict[str, Callable[[list[dict]], dict]] = {}


def script(name: str) -> Callable:
    def register(f: Callable[[list[dict]], dict]) -> Callable:
        SCRIPTS[name] = f
        return f
    return register


def scripted_model(name: str, transcript: list[dict]) -> dict:
    """A deterministic model: the next action as a function of the transcript. ``model_log``
    (configuration) records every inference, ``model_hold_file`` holds one while the file exists
    (tests)."""
    cfg = runtime.config()
    if cfg.get("model_log"):
        with open(cfg["model_log"], "a") as f:
            f.write(json.dumps({"steps": len(transcript), "right": runtime.current_right()}) + "\n")
    runtime.hold_while(cfg.get("model_hold_file"))
    if name not in SCRIPTS:
        return {"action": "final", "text": f"no model script {name!r}"}
    return SCRIPTS[name](transcript)


@script("echo")
def _echo(transcript: list[dict]) -> dict:
    return {"action": "final", "text": transcript[0]["text"] if transcript else ""}


#
# The transcript is rebuilt into a Messages request at every inference (the Model is stateless: the
# Agent's state holds the transcript). One client tool, ``use``, names a service, an operation and
# its input; an answer without a tool call is the final text. The API credential is the SDK's own
# (``ANTHROPIC_API_KEY`` or an ``ant auth login`` profile in the Worker's environment): never in a
# state, a message or the journal (security.md §2).

CLAUDE_TOOL = {
    "name": "use",
    "description": "Call one of the task's services: `tool` is the service name (e.g. workspace, "
                   "sandbox, mcp, ui), `op` its operation, `input` the operation's input object.",
    "input_schema": {"type": "object", "additionalProperties": False, "required": ["tool", "op", "input"],
                     "properties": {"tool": {"type": "string"}, "op": {"type": "string"},
                                    "input": {"type": "object"}}},
    "strict": True,
}
CLAUDE_SYSTEM = ("You carry out the user's task with the services you can call through the `use` tool. "
                 "Each tool result is the service's answer (ok, refused or uncertain). When the task "
                 "is done, or cannot be done, answer in plain text without calling a tool.")

_claude_client: Any = None


def claude_client() -> Any:
    """The Anthropic client (credentials from the Worker's environment); replaceable in tests."""
    global _claude_client
    if _claude_client is None:
        import anthropic
        _claude_client = anthropic.Anthropic()
    return _claude_client


def claude_messages(transcript: list[dict]) -> list[dict]:
    """The transcript as Messages turns: the task, then for each recorded step the ``use`` call and
    its result (ids ``s<i>``, deterministic, so the same transcript is the same request)."""
    messages: list[dict] = [{"role": "user", "content": transcript[0]["text"]}]
    for i, t in enumerate(transcript[1:]):
        if t.get("op") in ("lookup", "narrow"):
            continue  # the harness's own steps, not the model's
        call = {"type": "tool_use", "id": f"s{i}", "name": "use",
                "input": {"tool": t["tool"], "op": t["op"],
                          "input": {k: v for k, v in t.get("req", {}).items() if k != "op"}}}
        messages.append({"role": "assistant", "content": [call]})
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"s{i}", "content": json.dumps(t["out"], sort_keys=True)}]})
    return messages


def claude_model(transcript: list[dict]) -> dict:
    """The next action from Claude: a ``use`` call, or the final text. A refusal or an unusable
    answer is a final text saying so (never a guessed action)."""
    cfg = runtime.config()
    response = claude_client().beta.messages.create(
        model=cfg.get("claude_model", "claude-opus-5-5"),
        max_tokens=16000,
        thinking={"type": "adaptive"},
        output_config={"effort": cfg.get("claude_effort", "medium")},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=CLAUDE_SYSTEM,
        tools=[CLAUDE_TOOL],
        messages=claude_messages(transcript),
    )
    if response.stop_reason == "refusal":
        return {"action": "final", "text": "the model declined the task"}
    for block in response.content:
        if block.type == "tool_use" and block.name == "use":
            i = block.input
            if isinstance(i, dict) and isinstance(i.get("tool"), str) and isinstance(i.get("op"), str):
                return {"action": "tool", "tool": i["tool"], "op": i["op"], "input": i.get("input") or {}}
            return {"action": "final", "text": "the model gave an invalid call"}
    if response.stop_reason == "max_tokens":
        return {"action": "final", "text": "the model ran out of output"}
    return {"action": "final", "text": "".join(b.text for b in response.content if b.type == "text")}
