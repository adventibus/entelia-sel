"""The Agent's harness (SEL13; docs/spec/agent.md §5.3–§5.6): pure functions of its committed
state. What it tells the Model, how it reads the answer, which tools exist (the catalog, from the
services' descriptions alone), how large the context window is and which events compaction may
remove. The Model's inference contract (``entelia_model.protocol``) is neutral; everything here is
the Agent's."""

from __future__ import annotations

import json
import re
from typing import Any

from entelia_std import protocol as P

LIMITS = {"turn_tool_calls": 32, "parallel_calls": 4, "context_chars": 24000, "keep_chars": 8000,
          "result_chars": 4000, "subagents": 2, "depth": 1}

SYSTEM = ("You carry out the user's requests with the tools you are given. Each tool result is the "
          "service's answer: ok, refused (with the reason) or uncertain (the effect may or may not have "
          "happened: do not assume either, and do not repeat it). When the request is done, or cannot "
          "be done, answer in plain text without calling a tool.")

SUMMARIZE = ("Summarize the conversation below for your own later use: what the user asked, what was "
             "done, the results that matter, and what is still open. Keep names, paths and numbers "
             "exactly. Answer with the summary only.")

NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SKILL_LOAD, DELEGATE = "skill__load", "agent__delegate"


def limits(s: Any) -> dict:
    """The Agent's limits: the defaults, with its own (an initialization parameter) over them."""
    own = s.limits if isinstance(s.limits, dict) else {}
    return {k: own[k] if isinstance(own.get(k), int) and own[k] >= 0 else v for k, v in LIMITS.items()}


# ---- Discovery: the catalog ------------------------------------------------------------------------

def mcp_services(s: Any) -> list[str]:
    """The registry's services that serve MCP tools (their description's ``interface``)."""
    return sorted(n for n, d in s.services.items() if isinstance(d, dict) and d.get("interface") == "mcp")


def agents_provider(s: Any) -> str | None:
    """The registry's provider of subagents (its description's ``kind``), if any."""
    return next((n for n, d in sorted(s.services.items()) if isinstance(d, dict) and d.get("kind") == "agents"), None)


def catalog(s: Any) -> dict[str, dict]:
    """The Model's tools, by name: one per operation a description declares (``<service>__<op>``),
    one per MCP tool the server listed (``<service>__<tool>``), and the Agent's own ``skill__load``
    and ``agent__delegate``. Built from descriptions and listings only: no tool name is in the
    Agent's code but its own. ``allow`` (a subagent's) keeps only the tools it names."""
    out: dict[str, dict] = {}
    for svc, d in sorted({**s.services, **s.descs}.items()):
        ops = d.get("operations") if isinstance(d, dict) else None
        for op, spec in sorted((ops or {}).items()) if isinstance(ops, dict) else []:
            name = f"{svc}__{op}"
            if NAME.match(name) and isinstance(spec, dict):
                out[name] = {"service": svc, "op": op, "description": str(spec.get("description", "")),
                             "input_schema": schema(spec.get("input_schema"))}
    for svc, tools in sorted(s.mcp.items()):
        for t in tools if isinstance(tools, list) else []:
            name = f"{svc}__{t.get('name')}" if isinstance(t, dict) and isinstance(t.get("name"), str) else ""
            if NAME.match(name):
                out[name] = {"service": svc, "op": "invoke", "tool": t["name"], "mcp": True,
                             "description": str(t.get("description", "")),
                             "input_schema": schema(t.get("input_schema"))}
    if s.skill_index:
        out[SKILL_LOAD] = {"own": "skill", "description": "Load a skill's full instructions by its name.",
                           "input_schema": {"type": "object", "required": ["name"],
                                            "properties": {"name": {"type": "string"}}}}
    if limits(s)["depth"] > 0 and agents_provider(s) is not None and "workspace" in s.tools:
        out[DELEGATE] = {"own": "delegate", "description": (
            "Give a self-contained task to a subagent. It works only inside `prefix` of your workspace "
            "(read-only unless `write`), with the tools named in `tools` (default: all of yours but "
            "this one), and answers with its result."),
            "input_schema": {"type": "object", "required": ["task", "prefix"], "properties": {
                "task": {"type": "string"}, "prefix": {"type": "string"}, "write": {"type": "boolean"},
                "tools": {"type": "array", "items": {"type": "string"}}}}}
    if s.allow is not None:
        out = {n: t for n, t in out.items() if n in s.allow}
    return out


def schema(v: Any) -> dict:
    return v if isinstance(v, dict) and v.get("type") == "object" else {"type": "object"}


def front_matter(text: str) -> dict | None:
    """A skill's ``name`` and ``description`` from its SKILL.md front matter (``---`` lines)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return meta if meta.get("name") and meta.get("description") else None
        k, sep, v = line.partition(":")
        if sep:
            meta[k.strip()] = v.strip().strip('"')
    return None


# ---- Context: events, window, compaction -----------------------------------------------------------

def clip(content: Any, n: int) -> Any:
    """A result as the window holds it: at most ``n`` characters of its JSON text."""
    text = json.dumps(content, sort_keys=True)
    return content if len(text) <= n else {"truncated": text[:n], "chars": len(text)}


def size(e: dict) -> int:
    return len(json.dumps({k: v for k, v in e.items() if k != "arch"}, sort_keys=True))


def window(s: Any) -> int:
    """The context window's size: the summary and the recent events, in characters."""
    return len(s.summary) + sum(size(e) for e in s.events)


def cut(s: Any) -> int:
    """How many of the oldest events compaction removes: whole rounds only (a call with all its
    results), every one archived and acknowledged, enough to bring the window to ``keep_chars`` or
    as many as can go. 0 when none can."""
    keep = limits(s)["keep_chars"]
    open_calls: set[str] = set()
    best, rest = 0, window(s) - len(s.summary)
    for i, e in enumerate(s.events):
        if e.get("arch") != "acked":
            break
        if e["kind"] == "assistant":
            open_calls |= {c["id"] for c in e.get("calls", [])}
        elif e["kind"] == "result":
            open_calls.discard(e["cid"])
        rest -= size(e)
        if not open_calls:
            best = i + 1
            if rest <= keep:
                break
    return best


def transcript_text(summary: str, events: list[dict]) -> str:
    parts = [f"Earlier summary:\n{summary}"] if summary else []
    for e in events:
        if e["kind"] in ("user", "answer"):
            parts.append(f"{'User' if e['kind'] == 'user' else 'Assistant'}: {e['text']}")
        elif e["kind"] == "assistant":
            calls = "; ".join(f"{c['name']}({json.dumps(c['input'], sort_keys=True)})" for c in e.get("calls", []))
            parts.append(f"Assistant: {e.get('text', '')} [calls: {calls}]")
        else:
            parts.append(f"Result {e['cid']}: {json.dumps(e['content'], sort_keys=True)}")
    return "\n\n".join(parts)


def summarize_request(summary: str, events: list[dict]) -> dict:
    return {"op": "infer", "system": SUMMARIZE, "tools": [],
            "messages": [{"role": "user", "text": transcript_text(summary, events)}]}


# ---- Reasoning ----------------------------------------------------------------------------------------

def request(s: Any) -> dict:
    """The inference request: the summary, then the window's events, each call followed by its
    result (a call whose result has not come, e.g. after a Stop, shows ``not_run``)."""
    n = limits(s)["result_chars"]
    results = {e["cid"]: e["content"] for e in s.events if e["kind"] == "result"}
    messages: list[dict] = []
    if s.summary:
        messages.append({"role": "user", "text": f"Summary of the conversation so far:\n{s.summary}"})
    for e in s.events:
        if e["kind"] == "user":
            messages.append({"role": "user", "text": e["text"]})
        elif e["kind"] == "answer":
            messages.append({"role": "assistant", "text": e["text"], "calls": []})
        elif e["kind"] == "assistant":
            messages.append({"role": "assistant", "text": e.get("text", ""), "calls": e["calls"]})
            messages += [{"role": "tool", "id": c["id"], "content": clip(results.get(c["id"], P.refused("not_run")), n)}
                         for c in e["calls"]]
    tools = catalog(s)
    system = SYSTEM
    if s.skill_index:
        system += "\n\nSkills (load one with skill__load before following it):\n" + "\n".join(
            f"- {k['name']}: {k['description']}" for k in s.skill_index)
    return {"op": "infer", "system": system, "messages": messages,
            "tools": [{"name": k, "description": t["description"], "input_schema": t["input_schema"]}
                      for k, t in sorted(tools.items())]}


def answer(out: Any) -> dict:
    """The Model's answer read: ``{"calls": [...], "text"}`` to make, or ``{"end": text}`` that ends
    the turn. A refusal or an unusable answer ends the turn saying so, never a guessed action."""
    if not isinstance(out, dict) or not isinstance(out.get("ok"), dict):
        return {"end": f"the model failed: {P.outcome(out) if isinstance(out, dict) and out else out}"}
    r = out["ok"]
    if r.get("stop") == "refusal":
        return {"end": "the model declined"}
    calls = r.get("calls") or []
    if calls:
        if not all(isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str)
                   and isinstance(c.get("input"), dict) for c in calls):
            return {"end": "the model gave an invalid call"}
        return {"calls": calls, "text": r.get("text", "") if isinstance(r.get("text"), str) else ""}
    if r.get("stop") == "max_tokens":
        return {"end": "the model ran out of output"}
    return {"end": r.get("text", "") if isinstance(r.get("text"), str) else ""}
