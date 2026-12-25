"""The Agent's harness (SEL13; docs/spec/agent.md §5.3–§5.6): pure functions of its committed
state. What it tells the Model, how it reads the answer, which tools exist (the catalog, from the
services' descriptions alone), how large the context window is and which events compaction may
remove. The Model's inference contract (``entelia_model.protocol``) is neutral; everything here is
the Agent's."""

from __future__ import annotations

import hashlib

import json
import re
from typing import Any

from entelia_std import bounds, decimals
from entelia_std import protocol as P
from entelia_std import stream

from .state import AgentState, Unknown

LIMITS = {
    "turn_tool_calls": 32,  # tool calls in one turn
    "turn_inferences": 40,  # inference steps in one turn
    "parallel_calls": 4,  # tool calls outstanding at once
    "context_chars": 24000,  # the window (summary and recent events): compacted above it
    "keep_chars": 8000,  # what compaction keeps of the window
    "request_chars": 64000,  # the complete Model request: system, skills, tool schemas, window, output
    "output_chars": 8000,  # of request_chars, reserved for the Model's answer
    "result_chars": 4000,  # a tool result in the window
    "summary_chars": 4000,  # the summary
    "skills_chars": 4000,  # the skills index in the system instructions
    "skills_indexed": 64,  # skills whose front matter is read (others: skill__search)
    "message_chars": 16000,  # a user message
    "inbox": 8,  # messages waiting (backpressure: refused busy)
    "uncertain": 64,  # unresolved uncertain effects kept (at the limit no tool is invoked)
    "subagents": 2,  # subagents at once
    "depth": 1,  # delegation depth
}
CHARS_PER_TOKEN = 3  # a Model's token limits in characters, conservatively

SYSTEM = ("You carry out the user's requests with the tools you are given. Each tool result is the "
          "service's answer: ok, refused (with the reason) or uncertain (the effect may or may not have "
          "happened: do not assume either, and do not repeat it). When the request is done, or cannot "
          "be done, answer in plain text without calling a tool.")

SUMMARIZE = ("Summarize the conversation below for your own later use; only the summary is kept. Begin with "
             "what the user said to remember and what they told of themselves and their wishes, also from an "
             "earlier summary: carry it over unchanged. Then what the user asked, what was done, the results "
             "that matter, and what is still open; shorten what is finished. Keep names, paths and numbers "
             "exactly. Answer with the summary only.")

NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SKILL_LOAD, SKILL_SEARCH, DELEGATE, PLAN = "skill__load", "skill__search", "agent__delegate", "plan__propose"
PLAN_STEPS = 20  # steps of a proposed plan


def named(patterns: Any, tool: str) -> bool:
    """``tool`` is named by ``patterns``: exactly, or by ``<service>__*``."""
    return isinstance(patterns, list) and any(
        isinstance(p, str) and (p == tool or (p.endswith("__*") and tool.startswith(p[:-1]))) for p in patterns)


def needs_approval(s: AgentState, tool: str) -> bool:
    """A call of ``tool`` waits for the user's yes: the operator's ``approve`` names it, and neither the plan
    the user approved in this turn nor (a subagent's) ``preapproved`` does."""
    planned = s.plan.tools if s.plan is not None and s.plan.turn == s.running.seq else []
    return named(s.approve, tool) and not named(planned, tool) and not named(s.preapproved, tool)


ASKED = 10 << 10  # bytes of a question's field: the question says it again, and both fit in ``bounds.prompt``


def shorter(v: Any, n: int) -> Any:
    """``v`` with each text of more than ``n`` characters cut, saying how many are left out."""
    if decimals.is_number(v):
        return v
    if isinstance(v, dict):
        return {k: shorter(x, n) for k, x in v.items()}
    if isinstance(v, list):
        return [shorter(x, n) for x in v]
    return f"{v[:n]}… ({len(v) - n} more characters)" if isinstance(v, str) and len(v) > n else v


def readable(v: Any) -> Any:
    """``v`` as a user can read it within ``ASKED``: whole, or with its long texts cut, or (too many
    parts) the beginning of its JSON text."""
    for n in (1 << 20, 4000, 1000, 250, 100):
        out = shorter(v, n)
        if bounds.size(out) <= ASKED:
            return out
    text = decimals.dumps(v, sort_keys=True, ensure_ascii=False)
    return f"{bounds.cut(text, ASKED // 2)}… ({len(text)} characters in all)"


def steps_of(steps: list[dict]) -> list[dict]:
    """A proposed plan as it is asked and recorded: each step's tool and reason, in words."""
    whys = readable([str(x.get("why", "")) for x in steps])  # at most PLAN_STEPS texts: always a list
    return [{"tool": x["tool"][:128], "reason": w} for x, w in zip(steps, whys, strict=True)]


def conversation_of(s: AgentState) -> str | None:
    """The conversation this Agent works for, as its stream reference names it (entelia_std.stream)."""
    return stream.conversation_of(s.stream)


def asking(s: AgentState, question: Any, kind: str, about: dict | None = None) -> dict:
    """The call that asks the user. ``kind`` and ``about`` are the Agent's own words: a question of the
    Model's (``own_question``) never carries them."""
    conv = conversation_of(s)
    return {"op": "ask", "question": question, "kind": kind, **({"about": about} if about is not None else {}),
            **({"conversation": conv} if conv is not None else {})}


def own_question(s: AgentState, inp: dict) -> dict:
    """The Model's question (``ui__ask``): its text only, and always of kind ``question``, whatever
    else the Model put in the call."""
    return asking(s, inp.get("question"), "question")


def plan_question(steps: list[dict]) -> str:
    lines = [f"{i}. {st['tool']}: {st['reason']}" for i, st in enumerate(steps, 1)]
    return "The agent proposes this plan:\n" + "\n".join(lines) + "\nApprove it? Answer yes or no (with what to change)."


def call_question(tool: str, inp: Any) -> str:
    text = decimals.dumps(inp, sort_keys=True, ensure_ascii=False)
    return f"Allow {tool} with {text if len(text) <= 600 else shorter(text, 600)}? Answer yes or no."


APPROVED = ("yes", "y", "ok", "approve", "approved", "allow")


REFERENCE = 256  # bytes that name an uncertain effect in an answer: its tool, its ``call_id`` and how it is settled


def ceilings() -> dict:
    """The most a limit can be set to: beyond it the Agent's state, or the answers it waits for at
    once, could outgrow a commit (``entelia_std.bounds``)."""
    return {"parallel_calls": 5, "context_chars": 2 * bounds.result(), "request_chars": 2 * bounds.result(),
            "output_chars": bounds.result(), "result_chars": bounds.answer(), "summary_chars": bounds.answer(), "skills_chars": bounds.answer(),
            "skills_indexed": 256, "message_chars": bounds.result() // 4, "uncertain": bounds.answer() // 4 // REFERENCE, "subagents": 5,
            "turn_tool_calls": 256}


def limits(s: AgentState) -> dict:
    """The Agent's limits: the defaults, with its own (an initialization parameter, which a user's
    settings may overlay) over them, each up to its ceiling."""
    own, most = s.limits if isinstance(s.limits, dict) else {}, ceilings()
    return {k: min(own[k] if isinstance(own.get(k), int) and own[k] >= 0 else v, most.get(k, 1000000))
            for k, v in LIMITS.items()}


def budget(s: AgentState) -> tuple[int, int]:
    """``(request, output)`` characters: the limits, lowered by the Model's own declared
    ``context_tokens`` and ``output_tokens`` (its description) when it has them."""
    lim = limits(s)
    desc = s.services.get(s.model_source.get("name", "model")) if isinstance(s.model_source, dict) else None
    desc = desc if isinstance(desc, dict) else {}
    req, out = lim["request_chars"], lim["output_chars"]
    if isinstance(desc.get("context_tokens"), int):
        req = min(req, desc["context_tokens"] * CHARS_PER_TOKEN)
    if isinstance(desc.get("output_tokens"), int):
        out = max(out, desc["output_tokens"] * CHARS_PER_TOKEN)
    return req, out


def request_size(s: AgentState) -> int:
    return len(json.dumps(request(s), sort_keys=True))


def fits(s: AgentState) -> bool:
    """The complete request, with the output reserved, within the Model's budget."""
    req, out = budget(s)
    return request_size(s) <= req - out


# ---- Discovery: the catalog ------------------------------------------------------------------------

def mcp_services(s: AgentState) -> list[str]:
    """The registry's services that serve MCP tools (their description's ``interface``)."""
    return sorted(n for n, d in s.services.items() if isinstance(d, dict) and d.get("interface") == "mcp")


def kind_of(s: AgentState, service: str) -> str | None:
    """A service's kind, from its description."""
    d = s.services.get(service) or s.descs.get(service)
    return d.get("kind") if isinstance(d, dict) else None


def child_model(s: AgentState) -> tuple[str, str]:
    """``(name in the child's registry, the parent's tool key)`` of the end the child gets its
    model through: the Model service, or the provider it provisions one from."""
    src = s.model_source
    if src.get("mode") == "provision":
        return src["provider"], src["provider"]
    return src.get("name", "model"), "model"


def child_services(s: AgentState, allow: list | None) -> list[str]:
    """The services a subagent's own registry lists beside the model (agent.md §5.7): the MCP services of the tools
    ``allow`` names, every one without it. No other: a new end carries all its service may do, and only the
    Workspace and Auth make narrower ones. A Sandbox, under any name, works on its own Workspace scope, not on the
    subagent's."""
    allowed = None if allow is None else {n.split("__")[0] for n in allow}
    return [n for n in mcp_services(s) if n not in ("workspace", "auth", child_model(s)[0]) and (allowed is None or n in allowed)]


def not_for_subagents(s: AgentState, allow: list) -> list[str]:
    """The tools named for a subagent that are the Agent's and that no subagent is given."""
    ours, passed = catalog(s), {"workspace", *child_services(s, None)}
    return sorted({n for n in allow if isinstance(n, str) and "service" in ours.get(n, {}) and ours[n]["service"] not in passed})


def agents_provider(s: AgentState) -> str | None:
    """The registry's provider of subagents (its description's ``kind``), if any."""
    return next((n for n, d in sorted(s.services.items()) if isinstance(d, dict) and d.get("kind") == "agents"), None)


def subagent_type(s: AgentState) -> str:
    """The type of the subagents asked of the registry's ``agents`` provider: its description's ``type``, which the
    operator writes (``agents: {kind: agents, type: app.agent}``), ``std.agent`` by default. The provider's policy
    still decides whether it makes one; the type takes the child protocol of agent.md §5.7."""
    name = agents_provider(s)
    t = s.services[name].get("type") if name is not None else None
    return t if isinstance(t, str) and t else "std.agent"


def catalog(s: AgentState) -> dict[str, dict]:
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
                group, stop = spec.get("effect_group"), spec.get("on_stop")
                out[name] = {"service": svc, "op": op, "description": str(spec.get("description", "")),
                             "input_schema": schema(spec.get("input_schema")),
                             **({"group": group} if isinstance(group, str) and NAME.match(group) else {}),
                             **({"on_stop": {"op": stop["op"], "field": stop["field"]}}
                                if isinstance(ops, dict) and isinstance(stop, dict) and stop.get("op") in ops and isinstance(stop.get("field"), str)
                                else {})}
    for svc, tools in sorted(s.mcp.items()):
        for t in tools if isinstance(tools, list) else []:
            name = f"{svc}__{t.get('name')}" if isinstance(t, dict) and isinstance(t.get("name"), str) else ""
            if NAME.match(name):
                out[name] = {"service": svc, "op": "invoke", "tool": t["name"], "mcp": True,
                             "description": str(t.get("description", "")),
                             "input_schema": schema(t.get("input_schema"))}
    if s.skills and "workspace" in s.tools:
        out[SKILL_LOAD] = {"own": "skill", "description": "Load a skill's full instructions by its name.",
                           "input_schema": {"type": "object", "required": ["name"],
                                            "properties": {"name": {"type": "string"}}}}
        out[SKILL_SEARCH] = {"own": "skill_search", "description": (
            "Find installed skills whose name contains `query` (the list in your instructions may not "
            "show them all)."), "input_schema": {"type": "object", "required": ["query"],
                                                  "properties": {"query": {"type": "string"}}}}
    if limits(s)["depth"] > 0 and agents_provider(s) is not None and "workspace" in s.tools:
        out[DELEGATE] = {"own": "delegate", "description": (
            "Give a self-contained task to a subagent. It works only inside `prefix` of your workspace "
            "(read-only unless `write`), with the tools named in `tools`, and answers with its result. "
            "It can have your workspace and MCP tools, no others (it runs no commands and asks the user nothing). "
            "Omit `tools` to give it all of those; an empty list gives it no tool at all, "
            "so it cannot read or run anything."),
            "input_schema": {"type": "object", "required": ["task", "prefix"], "properties": {
                "task": {"type": "string"}, "prefix": {"type": "string"}, "write": {"type": "boolean"},
                "tools": {"type": "array", "items": {"type": "string"}}}}}
    if s.approve:
        out[PLAN] = {"own": "plan", "description": (
            "Propose a plan of tool calls to the user before making them. Some tools need the user's "
            "approval for each call; once the user approves a plan, the tools it names run without "
            "asking again for the rest of this request. The answer says whether it was approved, and "
            "the user's words if not."),
            "input_schema": {"type": "object", "required": ["steps"], "properties": {"steps": {
                "type": "array", "maxItems": PLAN_STEPS, "items": {"type": "object", "required": ["tool"], "properties": {
                    "tool": {"type": "string"}, "why": {"type": "string"}}}}}}}
    if s.allow is not None:
        out = {n: t for n, t in out.items() if n in s.allow}
    return out


def unlisted(s: AgentState) -> list[str]:
    """The MCP services whose tools, or some of them, could not be listed, with why."""
    return [f"- {k.removeprefix('mcp:')}: {step.why}" for k, step in sorted(s.found.items()) if k.startswith("mcp:") and step.why]


def skill_path(s: AgentState, name: str) -> str:
    return f"{s.skills.rstrip('/')}/{name}/SKILL.md"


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
    text = decimals.dumps(content, sort_keys=True)
    return content if len(text) <= n else {"truncated": text[:n], "chars": len(text)}


def size(e: dict) -> int:
    return len(json.dumps({k: v for k, v in e.items() if k != "arch"}, sort_keys=True))


def window(s: AgentState) -> int:
    """The context window's size: the summary and the recent events, in characters."""
    return len(s.summary) + sum(size(e) for e in s.events)


def cut(s: AgentState) -> int:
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
            calls = "; ".join(f"{c['name']}({decimals.dumps(c['input'], sort_keys=True)})" for c in e.get("calls", []))
            parts.append(f"Assistant: {e.get('text', '')} [calls: {calls}]")
        else:
            parts.append(f"Result {e['cid']}: {decimals.dumps(e['content'], sort_keys=True)}")
    return "\n\n".join(parts)


def summarize_request(summary: str, events: list[dict], chars: int) -> dict:
    return {"op": "infer", "system": f"{SUMMARIZE} Use at most {chars} characters.", "tools": [],
            "messages": [{"role": "user", "text": transcript_text(summary, events)}]}


def summary_of(out: Any) -> str | None:
    """The summary a Model's answer gives. ``None``: it gives none, or not all of it (refused, cut off, calls)."""
    r = out.get("ok") if isinstance(out, dict) else None
    if not (isinstance(r, dict) and r.get("stop") == "end" and not r.get("calls") and isinstance(r.get("text"), str)):
        return None
    return r["text"] or None


# ---- Reasoning ----------------------------------------------------------------------------------------

def request(s: AgentState) -> dict:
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
    if s.skill_index or s.skills_more:
        room, lines = limits(s)["skills_chars"], []
        for k in s.skill_index:
            line = f"- {k['name']}: {k['description']}"
            if len(line) + 1 > room:
                break
            room -= len(line) + 1
            lines.append(line)
        more = len(s.skill_index) - len(lines) + s.skills_more
        if more:
            lines.append(f"- … and {more} more: find them with {SKILL_SEARCH}")
        system += "\n\nSkills (load one with skill__load before following it):\n" + "\n".join(lines)
    if lines := unlisted(s):
        system += "\n\nTools that could not be had (say so if the task needs one):\n" + "\n".join(lines)
    return {"op": "infer", "system": system, "messages": messages,
            "tools": [{"name": k, "description": t["description"], "input_schema": t["input_schema"]}
                      for k, t in sorted(tools.items())]}


def answer(out: Any) -> dict:
    """The Model's answer read: ``{"calls": [...], "text"}`` to make, or ``{"end": text}`` that ends
    the turn. A refusal or an unusable answer ends the turn saying so, never a guessed action."""
    if not isinstance(out, dict) or not isinstance(out.get("ok"), dict):
        why = out.get("refused") if isinstance(out, dict) and isinstance(out.get("refused"), str) else None
        kind = P.outcome(out) if isinstance(out, dict) and out else out
        return {"end": f"the model failed: {kind}" + (f" ({why})" if why else "")}
    r = out["ok"]
    if r.get("stop") == "refusal":
        return {"end": "the model declined"}
    calls = r.get("calls") or []
    if calls:
        if not all(isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str)
                   and decimals.is_object(c.get("input")) for c in calls):
            return {"end": "the model gave an invalid call"}
        return {"calls": calls, "text": r.get("text", "") if isinstance(r.get("text"), str) else ""}
    if r.get("stop") == "max_tokens":
        return {"end": "the model ran out of output"}
    text = r.get("text") if isinstance(r.get("text"), str) else ""
    return {"end": text if text.strip() else "the model gave no answer"}


UNCERTAIN_NOTE = ("it may have run, or not, and its effects are unknown; it is not repeated automatically. "
                  "Ask the user before doing it again in any form.")


def resolution_note(effect: Unknown, resolution: dict, result: Any) -> str:
    """What the transcript says of a resolution: a statement by a person, never the tool's answer."""
    what = decimals.dumps({"tool": effect.service, "request": effect.req}, sort_keys=True)
    said = {"happened": "it happened", "not_happened": "it did not happen, and can no longer happen"}[resolution["disposition"]]
    lines = [f"[Statement by {resolution['by']} about the uncertain call {what}: {said}.]"]
    for k in ("evidence", "note"):
        if resolution.get(k):
            lines.append(f"{k.capitalize()}: {resolution[k]}")
    if result is not None:
        lines.append(f"The operator's record of what that call returned, not its answer: {decimals.dumps(clip(result, 2000), sort_keys=True)}")
    lines.append("It is not repeated automatically. A new call is yours to decide.")
    return "\n".join(lines)


def canonical(inp: Any, input_schema: Any) -> Any:
    """The input as one effect, at any depth: a property given its schema's declared ``default`` is
    the same call as the property left out (the Sandbox's ``dir: ""`` is no ``dir``), and equal
    numbers are the same (``0.5``, ``5e-1``)."""
    return _without_defaults(decimals.normal(inp), decimals.normal(input_schema))


def _without_defaults(v: Any, sch: Any) -> Any:
    if not isinstance(sch, dict):
        return v
    if isinstance(v, list):
        return [_without_defaults(x, sch.get("items")) for x in v]
    props = sch.get("properties")
    if not decimals.is_object(v) or not isinstance(props, dict):
        return v
    out = {}
    for k, x in v.items():
        own: dict = props[k] if isinstance(props.get(k), dict) else {}
        x = _without_defaults(x, own)
        if "default" not in own or _without_defaults(own["default"], own) != x:
            out[k] = x
    return out


def effect_digest(service: str, req: dict, group: str | None = None) -> str:
    """What makes two calls one effect (decision 1): the service and the request, or, for
    operations whose description declares one ``effect_group``, the service, the group and the
    input whichever of them is called (the Sandbox's ``run`` and ``start``: one command)."""
    req = decimals.normal(req)
    key = {"effect_group": group, **{k: v for k, v in req.items() if k != "op"}} if group else req
    return digest(json.dumps([service, key], sort_keys=True))


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def archived(home: str, event: dict, prev: str) -> tuple[str, str, str]:
    """An event's archive file ``(path, text, digest)``: ``{event, prev}`` as canonical JSON, at
    ``<home>/transcript/<seq:08d>-<digest>.json``. The digest names the content and, through
    ``prev``, everything archived before it in this execution (a hash chain)."""
    body = {k: v for k, v in event.items() if k != "arch"}
    text = decimals.dumps({**body, "prev": prev}, sort_keys=True)
    d = digest(text)
    return f"{home.rstrip('/')}/transcript/{event['seq']:08d}-{d}.json", text, d


def transcript(files: dict[str, str], head: str | None = None) -> list[dict]:
    """The transcript an execution archived, from its files (name → text): the chain back from
    ``head`` (the committed ``archive_head``), oldest first. Without ``head``, the single chain
    tip of the highest sequence (after a restore, other tips are abandoned executions' and may
    exist; then pass the head). A gap (an archive the Workspace refused) ends the chain."""
    by = {}
    for name, text in files.items():
        m = re.fullmatch(r"(\d{8})-([0-9a-f]{16})\.json", name.rsplit("/", 1)[-1])
        if m and digest(text) == m.group(2):
            by[m.group(2)] = decimals.loads(text)
    if head is None:
        tips = [d for d in by if not any(e["prev"] == d for e in by.values())]
        top = max((by[d]["seq"] for d in tips), default=None)
        best = [d for d in tips if by[d]["seq"] == top]
        if len(best) != 1:
            raise ValueError(f"{len(best)} transcript tips of sequence {top}: give the head")
        head = best[0]
    out = []
    while head in by:
        e = by[head]
        out.append({k: v for k, v in e.items() if k != "prev"})
        head = e["prev"]
    return out[::-1]
