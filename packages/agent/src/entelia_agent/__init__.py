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
"""

from __future__ import annotations

from typing import Any

from entelia import Endpoint, transition
from entelia_std import protocol as P
from entelia_std.base import Std, StdState, free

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
    if not isinstance(act.get("op"), str):
        return "give_up"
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
    return lambda g: free(g) and next_move(g) == name


class Agent(Std):
    type = "std.agent"
    State = AgentState
    PARAMS = {"model_source": MODEL_SOURCE}  # what a provider's policy may let a requester choose

    def accept(self, c: Any, req: dict) -> str | None:
        if req["op"] != "task" or not isinstance(req.get("text"), str):
            return "unknown_op"
        return None if c.state.task is None and c.state.result is None else "busy"

    def admitted(self, c: Any, job: dict) -> None:
        """The task is taken in the step that admits it: a second task call, read in the same commit
        or later, finds it and is refused ``busy`` (construction-review.md F1)."""
        c.state.task = job
        c.state.transcript = [{"role": "user", "text": job["req"]["text"]}]

    def serve(self, tx: Any, job: dict) -> None:
        """Nothing more: the task was taken at admission."""

    @transition(when=move("lookup"))
    def lookup(self, tx: Any) -> None:
        """Asks the registry for the end of a service the Agent needs (A1)."""
        s, (name, key) = tx.state, needed(tx.state)
        s.waiting = "lookup"
        self.send_call(tx, P.env_ref(s.env), {"op": "lookup", "name": name}, tag="lookup", name=name, keep=key)

    @transition(when=move("provision"))
    def provision(self, tx: Any) -> None:
        """Asks its Model provider for a Model executor of its definition (SEL16, provisioning)."""
        s, src = tx.state, tx.state.model_source
        s.waiting = "provision"
        self.send_call(tx, s.tools[src["provider"]], {"op": "prov", "type": "std.model", "def": src["def"]},
                       tag="provision")

    @transition(when=move("infer"))
    def infer(self, tx: Any) -> None:
        """Asks the Model for the next action on the transcript."""
        s = tx.state
        s.waiting = "infer"
        self.send_call(tx, s.tools["model"], harness.request(s.transcript), tag="infer")

    @transition(when=move("finish"))
    def finish(self, tx: Any) -> None:
        """Answers the task with the final action's text."""
        s = tx.state
        job, text = s.task, s.action.get("text")
        s.task, s.result = None, text
        self.answer(tx, job, P.ok({"text": text}))

    @transition(when=move("give_up"))
    def give_up(self, tx: Any) -> None:
        """An action naming no tool or no operation ends the task with that reason."""
        act = tx.state.action
        why = "the model gave no tool" if not isinstance(act.get("tool"), str) else "the model gave no operation"
        tx.state.action = {"action": "final", "text": why}

    @transition(when=move("call_tool"))
    def call_tool(self, tx: Any) -> None:
        """Calls the action's tool with the action's input (data only: no end goes with it)."""
        s, act = tx.state, tx.state.action
        tool = act["tool"]
        s.waiting = "tool"
        self.send_call(tx, s.tools[tool], {**(act.get("input") or {}), "op": act["op"]}, tag="tool", tool=tool,
                       id=act.get("id"))

    def on_reply(self, c: Any, call: dict, m: P.Reply) -> None:
        s, tag, out = c.state, call.get("tag"), m.out
        s.waiting = None
        end = P.ep(P.ok_end(out))
        if tag == "lookup":
            key = call.get("keep", call["name"])
            model_needed = "model" not in s.tools and key in ("model", s.model_source.get("provider"))
            if c.owns(end):
                s.tools[key] = end
            else:
                s.transcript.append({"role": "tool", "tool": call["name"], "op": "lookup", "out": out})
                s.action = {"action": "final", "text": "no model"} if model_needed else None
        elif tag == "provision":
            if c.owns(end):
                s.tools["model"] = end
            else:
                s.action = {"action": "final", "text": f"no model: {P.outcome(out)}"}
        elif tag == "infer":
            s.action = harness.action(out)
        elif tag == "tool":
            req = call["req"]
            s.transcript.append({"role": "tool", "tool": call["tool"], "op": req["op"], "req": req, "out": out,
                                 "id": call.get("id")})
            s.action = None
