"""The Agent's harness (SEL13): what it tells the Model and how it reads the answer. The Model's
inference contract (``entelia_model.protocol``) is neutral; the prompt, the tool the Model may
call and the meaning of a call are the Agent's.

One tool, ``use``, names a service, an operation and its input; an answer without a call is the
final text. The transcript is rebuilt into messages at every inference (the Agent's committed state
holds it; the Model is stateless). The harness's own steps (``lookup``, ``narrow``) are not shown.
Discovery of each service's operations and schemas replaces the single ``use`` tool in M2-C."""

from __future__ import annotations

from typing import Any

SYSTEM = ("You carry out the user's task with the services you can call through the `use` tool. "
          "Each tool result is the service's answer (ok, refused or uncertain). When the task "
          "is done, or cannot be done, answer in plain text without calling a tool.")

USE = {
    "name": "use",
    "description": "Call one of the task's services: `tool` is the service name (e.g. workspace, "
                   "sandbox, mcp, ui), `op` its operation, `input` the operation's input object.",
    "input_schema": {"type": "object", "additionalProperties": False, "required": ["tool", "op", "input"],
                     "properties": {"tool": {"type": "string"}, "op": {"type": "string"},
                                    "input": {"type": "object"}}},
}

OWN_STEPS = ("lookup", "narrow")


def request(transcript: list[dict]) -> dict:
    """The inference request for the transcript (ids ``s<i>`` unless the Model gave one, so the
    same transcript is the same request)."""
    messages: list[dict] = [{"role": "user", "text": transcript[0]["text"]}]
    for i, t in enumerate(transcript[1:]):
        if t.get("op") in OWN_STEPS:
            continue
        cid = t.get("id") or f"s{i}"
        messages.append({"role": "assistant", "calls": [{"id": cid, "name": "use", "input": {
            "tool": t["tool"], "op": t["op"], "input": {k: v for k, v in t.get("req", {}).items() if k != "op"}}}]})
        messages.append({"role": "tool", "id": cid, "content": t["out"]})
    return {"op": "infer", "system": SYSTEM, "messages": messages, "tools": [USE]}


def action(out: Any) -> dict:
    """The Agent's next action from the Model's answer: a call to make, or the final text. A refusal
    or an unusable answer is a final text saying so, never a guessed action."""
    if not isinstance(out, dict) or "ok" not in out or not isinstance(out["ok"], dict):
        return {"action": "final", "text": "the model failed"}
    r = out["ok"]
    if r.get("stop") == "refusal":
        return {"action": "final", "text": "the model declined the task"}
    for c in r.get("calls") or []:
        i = c.get("input")
        if c.get("name") == "use" and isinstance(i, dict) and isinstance(i.get("tool"), str) \
                and isinstance(i.get("op"), str):
            return {"action": "tool", "tool": i["tool"], "op": i["op"], "input": i.get("input") or {},
                    "id": c.get("id")}
        return {"action": "final", "text": "the model gave an invalid call"}
    if r.get("stop") == "max_tokens":
        return {"action": "final", "text": "the model ran out of output"}
    return {"action": "final", "text": r.get("text", "")}
