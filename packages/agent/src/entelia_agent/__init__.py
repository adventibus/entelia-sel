"""The standard Agent (SEL13, SEL14; docs/spec/programs.md §13): a pure, step-local program.

Its only interaction is through Engine steps: keyed calls to services it looks up in its
environment registry (A1–A3), each answer appended to its transcript. The harness loop
(``harness``): ask the Model, through its neutral inference contract, what to do next; a call names
a Tool, an operation and its input; an answer without a call is the final text. The Agent transfers no end with a call: the session's Sandbox is
bound to the session's Workspace scope when it is made (services.py, ``Sandbox``). Everything outside the Engine — the model, the files, the commands, the MCP
server, the user — is reached only through services (H_pure, H_svc).

**Model selection** (``model_source``; sel-target.md §6.3, SEL16's two patterns): an existing Model
service by its name in the environment registry (``{"mode": "service", "name": "model"}``, the
default), or a new Model executor from a provider it finds there (``{"mode": "provision",
"provider": name, "def": {...}}``: one ``prov(std.model, def)``, the Model end handed over and kept
for the Agent's life). The Agent's Worker never connects to inference.

**Construction** (construction-review.md R3; replaced by the General Agent, production.md B):
the task is taken by ``take_task`` in the step that admits it (a second one is refused ``busy``);
``next_move`` names the one transition that may go (``lookup``, ``provision``, ``infer``,
``call_tool``, ``give_up``, ``finish``), each writing at most one call, whose purpose names the
handler that reads its answer (``looked_up``, ``provisioned``, ``inferred``, ``tool_answered``).
``waiting`` holds the purpose while a call is outstanding. The environment comes through
``Environment``.
"""

from __future__ import annotations

from typing import Any

from entelia import OWN, Endpoint, handle, transition
from entelia_std import protocol as P
from entelia_std.base import Standard, StdState
from entelia_std.fragments import Answers, Caller, Environment, Invalid, Server

from . import harness


MODEL_SOURCE = {"oneOf": [
    {"type": "object", "properties": {"mode": {"const": "service"}, "name": {"type": "string", "maxLength": 128}},
     "required": ["mode", "name"], "additionalProperties": False},
    {"type": "object", "properties": {"mode": {"const": "provision"}, "provider": {"type": "string", "maxLength": 128},
                                      "def": {"type": "object"}},
     "required": ["mode", "provider", "def"], "additionalProperties": False}]}


class AgentState(StdState):
    model_source: dict = {"mode": "service", "name": "model"}  # how it gets its Model (above)
    task: dict | None = None  # the job being worked on
    transcript: list = []
    tools: dict[str, Endpoint] = {}  # by name: ends given at creation (scoped access) and lookups
    action: dict | None = None  # the Model's next action, until done
    waiting: str | None = None  # the tag of the outstanding call
    result: Any = None


MAX_TOOL_CALLS = 32  # tool calls per task: past it the task ends (a Model that loops cannot run forever)


def tool_steps(s: Any) -> list[dict]:
    """The transcript's tool calls and declined calls (the harness's own steps excluded)."""
    return [t for t in s.transcript[1:] if t.get("role") == "tool" and t.get("op") not in harness.OWN_STEPS]


def uncertain_before(s: Any, act: dict) -> bool:
    """Whether the same call (tool, operation, input) was answered ``uncertain`` in this task: it is
    not made again (production.md decision 1: an uncertain effect is never repeated
    automatically; whether to try again is the user's decision)."""
    req = {**(act.get("input") or {}), "op": act["op"]}
    return any(t["tool"] == act["tool"] and t.get("req") == req and t.get("out") == P.UNCERTAIN
               for t in tool_steps(s))


def next_move(a: Any) -> str | None:
    """The Agent's next move, from its state and the ends it owns (``a``: a guard or a
    transaction): the name of the transition that makes it, or ``None`` while it waits (a call
    outstanding, or an end it needs not owned). The order of the tests is the Agent's priority."""
    s = a.state
    if s.task is None or s.waiting is not None:
        return None
    if s.action is not None and s.action.get("action") == "final":  # decided, e.g. no Model to be had
        return "finish"
    if "model" not in s.tools:
        src = s.model_source
        if src.get("mode") == "provision" and src["provider"] in s.tools:
            return "provision" if a.owns(s.tools[src["provider"]]) else None
        return lookup_or_wait(a)
    act = s.action
    if act is None:
        return "infer"
    if act.get("action") == "final":
        return "finish"
    if not isinstance(act.get("tool"), str):
        return "give_up"
    if act["tool"] not in s.tools:
        return lookup_or_wait(a)
    if not isinstance(act.get("op"), str) or len(tool_steps(s)) >= MAX_TOOL_CALLS:
        return "give_up"
    if uncertain_before(s, act):
        return "decline"
    return "call_tool" if a.owns(s.tools[act["tool"]]) else None


def lookup_or_wait(a: Any) -> str | None:
    return "lookup" if a.owns(P.ep(P.env_ref(a.state.env))) else None


def needed(s: AgentState) -> tuple[str, str]:
    """The registry name the Agent looks up next, and the name it keeps the end under: its Model
    service (kept as ``model``) or Model provider, the action's tool, or the workspace."""
    if "model" not in s.tools:
        src = s.model_source
        return (src["provider"], src["provider"]) if src.get("mode") == "provision" else (src["name"], "model")
    name = s.action["tool"] if s.action["tool"] not in s.tools else "workspace"
    return name, name


def move(name: str) -> Any:
    """The guard of the transition that makes the move ``name``."""
    return lambda g: Environment.settled(g) and next_move(g) == name


class Agent(Standard):
    type = "std.agent"
    State = AgentState
    PARAMS = {"model_source": MODEL_SOURCE}  # what a provider's policy may let a requester choose
    fragments = (Server({"task"}), OWN, Caller, Environment, Invalid)

    @handle(P.Call, when=lambda c, m: P.is_call(m) and m.req["op"] == "task")
    def take_task(self, c: Any, m: P.Call) -> None:
        """The task is taken in the step that admits it: a second task call, read in the same
        commit or later, finds it and is refused ``busy`` (construction-review.md F1)."""
        s = c.state
        if not isinstance(m.req.get("text"), str):
            return Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused("unknown_op"))
        if s.task is not None or s.result is not None:
            return Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused("busy"))
        s.task = {"via": P.ref(c.via), "key": m.key, "req": m.req}
        s.transcript = [{"role": "user", "text": m.req["text"]}]

    @transition(when=move("lookup"))
    def lookup(self, tx: Any) -> None:
        """Asks the registry for the end of a service the Agent needs (A1)."""
        s, (name, key) = tx.state, needed(tx.state)
        s.waiting = "lookup"
        Caller.send(tx, P.env_ref(s.env), {"op": "lookup", "name": name}, "lookup", name=name, keep=key)

    @transition(when=move("provision"))
    def provision(self, tx: Any) -> None:
        """Asks its Model provider for a Model executor of its definition (SEL16, provisioning)."""
        s, src = tx.state, tx.state.model_source
        s.waiting = "provision"
        Caller.send(tx, s.tools[src["provider"]], {"op": "prov", "type": "std.model", "def": src["def"]}, "provision")

    @transition(when=move("infer"))
    def infer(self, tx: Any) -> None:
        """Asks the Model for the next action on the transcript."""
        s = tx.state
        s.waiting = "infer"
        Caller.send(tx, s.tools["model"], harness.request(s.transcript), "infer")

    @transition(when=move("finish"))
    def finish(self, tx: Any) -> None:
        """Answers the task with the final action's text."""
        s = tx.state
        job, text = s.task, s.action.get("text")
        uncertain = [{"tool": t["tool"], "req": t["req"]} for t in tool_steps(s) if t.get("out") == P.UNCERTAIN]
        s.task, s.result = None, text
        Answers.reply(tx, job, P.ok({"text": text, **({"uncertain": uncertain} if uncertain else {})}))

    @transition(when=move("give_up"))
    def give_up(self, tx: Any) -> None:
        """An action naming no tool or no operation ends the task with that reason."""
        act = tx.state.action
        why = "the model gave no tool" if not isinstance(act.get("tool"), str) else \
            "the model gave no operation" if not isinstance(act.get("op"), str) else \
            f"stopped after {MAX_TOOL_CALLS} tool calls"
        tx.state.action = {"action": "final", "text": why}

    @transition(when=move("decline"))
    def decline(self, tx: Any) -> None:
        """A call answered ``uncertain`` before, asked again: not made; the Model is told so."""
        s, act = tx.state, tx.state.action
        s.transcript.append({"role": "tool", "tool": act["tool"], "op": act["op"],
                             "req": {**(act.get("input") or {}), "op": act["op"]},
                             "out": P.refused("uncertain_not_repeated"), "id": act.get("id")})
        s.action = None

    @transition(when=move("call_tool"))
    def call_tool(self, tx: Any) -> None:
        """Calls the action's tool with the action's input (data only: no end goes with it)."""
        s, act = tx.state, tx.state.action
        tool = act["tool"]
        s.waiting = "tool"
        Caller.send(tx, s.tools[tool], {**(act.get("input") or {}), "op": act["op"]}, "tool", tool=tool,
                    id=act.get("id"))

    @handle(P.Reply, when=Caller.replies("lookup"))
    def looked_up(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        s.waiting = None
        end = P.ep(P.ok_end(m.out))
        key = call.get("keep", call["name"])
        model_needed = "model" not in s.tools and key in ("model", s.model_source.get("provider"))
        if c.owns(end):
            s.tools[key] = end
        else:
            s.transcript.append({"role": "tool", "tool": call["name"], "op": "lookup", "out": m.out})
            s.action = {"action": "final", "text": "no model"} if model_needed else None

    @handle(P.Reply, when=Caller.replies("provision"))
    def provisioned(self, c: Any, m: P.Reply) -> None:
        s = c.state
        Caller.take(c, m)
        s.waiting = None
        end = P.ep(P.ok_end(m.out))
        if c.owns(end):
            s.tools["model"] = end
        else:
            s.action = {"action": "final", "text": f"no model: {P.outcome(m.out)}"}

    @handle(P.Reply, when=Caller.replies("infer"))
    def inferred(self, c: Any, m: P.Reply) -> None:
        Caller.take(c, m)
        c.state.waiting = None
        c.state.action = harness.action(m.out)

    @handle(P.Reply, when=Caller.replies("tool"))
    def tool_answered(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        s.waiting = None
        req = call["req"]
        s.transcript.append({"role": "tool", "tool": call["tool"], "op": req["op"], "req": req, "out": m.out,
                             "id": call.get("id")})
        s.action = None
