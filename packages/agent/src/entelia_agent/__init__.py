"""The General Agent (SEL13, SEL14; docs/spec/agent.md): one long-lived Agent per conversation.

A pure, step-local program: its only interaction is through Engine steps, every external
interaction a call to a service (H_pure, H_svc). It is composed of subgraphs (``subgraphs``), each
an SDK ``Fragment`` with its own write scope: Environment and Discovery, Conversation, Context,
Reasoning, Invocation, Delegation and Ending. Its control is a projection of its state onto the
base graph ``Initializing → Idle ⇄ Working``, any of them ``→ Closing`` (``phase``), checked at
every rule by the SDK (P-2 refinement). The harness (``harness``) is pure: what the Model is told,
how its answer is read, the catalog of tools built from service descriptions.

**Model selection** (SEL16's two patterns): an existing Model service by its name in the
environment registry (``{"mode": "service", "name": "model"}``, the default), or a new Model from a
provider found there (``{"mode": "provision", "provider": name, "def": {...}}``).
"""

from __future__ import annotations

from entelia import Endpoint, Keyed, invariant
from entelia.program import Projection
from entelia_std import bounds
from entelia_std.base import INTERNAL, Standard, StdState
from entelia_std.fragments import Caller, Environment, Invalid, Server

from . import harness, resolution
from .harness import LIMITS
from .subgraphs import (Context, Conversation, Delegation, Discovery, Ending, Invocation, Reasoning,
                        Resolution, initialized)

MODEL_SOURCE = {"oneOf": [
    {"type": "object", "properties": {"mode": {"const": "service"}, "name": {"type": "string", "maxLength": 128}},
     "required": ["mode", "name"], "additionalProperties": False},
    {"type": "object", "properties": {"mode": {"const": "provision"}, "provider": {"type": "string", "maxLength": 128},
                                      "def": {"type": "object"}},
     "required": ["mode", "provider", "def"], "additionalProperties": False}]}
LIMITS_SCHEMA = {"type": "object", "additionalProperties": False,
                 "properties": {k: {"type": "integer", "minimum": 0, "maximum": 1000000} for k in LIMITS}}

AGENT_INTERNAL = ("boot", "services", "mcp", "skill_index", "missing", "failed", "inbox", "turn", "closing",
                  "closer", "events", "next_seq", "summary", "summary_through", "archived_through",
                  "compact_failed", "archive_head", "skills_more", "retiring", "invocations", "next_inv", "creds", "uncertain", "resolutions", "subagents", "allow", "plan_ok", "started")

PURPOSES = ("lookup", "env.model", "disc.list", "disc.mcp", "disc.skills", "disc.skill", "ctx.archive",
            "ctx.summarize", "reasoning.infer", "tool.credential", "tool.authorize", "tool.approve", "tool.invoke", "dlg.prov", "dlg.narrow", "dlg.derive",
            "dlg.task", "dlg.ack", "effect.check", "effect.record")


class AgentState(StdState):
    omit_defaults = (*INTERNAL, *AGENT_INTERNAL)

    format: int = 3
    # initialization parameters
    model_source: dict = {"mode": "service", "name": "model"}
    tools: dict[str, Endpoint] = {}  # by service name: given at creation, then looked up or provisioned
    descs: dict = {}  # descriptions of the given tools (the session's scoped services)
    home: str = ""  # the conversation's Workspace directory (transcript archive); "" for none
    skills: str = ""  # the principal's skills directory (<skill>/SKILL.md); "" for none
    limits: dict = {}  # over harness.LIMITS
    once: bool = False  # a one-shot task: the Agent ends after its first answer
    stream: str = ""  # the conversation's stream reference, sent with each inference (entelia_std.stream)
    approve: list = []  # tools (``<service>__<op>``, or ``<service>__*``) whose calls wait for the user's yes
    preapproved: list = []  # a subagent's: the tools its parent's approved plan named (it cannot ask)

    # Environment and Discovery
    boot: dict = {}  # step → {st: due|asked|done|failed}: list, mcp:<svc>, skills, skill:<name>
    services: dict = {}  # the registry's names and descriptions
    mcp: dict = {}  # MCP service → its listed tools
    skill_index: list = []  # [{name, description, path}]
    missing: dict = {}  # name → why its end could not be had
    failed: str | None = None  # why initialization failed
    allow: list | None = None  # a subagent's tool names (its parent's choice)
    # Conversation
    inbox: list = []  # [{id, via, key, req, st: queued|active}]
    turn: dict | None = None  # {msg, seq, calls, stopped, end}
    closing: str | None = None  # stopping|draining|ended
    closer: dict | None = None  # the close request, answered last
    # Context
    events: list = []  # [{seq, kind: user|assistant|result|answer, …, arch: new|sent|acked|failed|none}]
    next_seq: int = 0
    summary: str = ""
    summary_through: int = -1
    archived_through: int = -1
    archive_head: str = ""  # the digest of the latest archived event: this execution's transcript chain
    skills_more: int = 0  # installed skills beyond the index (named in the prompt, found by skill__search)
    retiring: list = []  # spawn ends of stopped child registries, until they come back (§5.7)
    compact_failed: int = -2  # the turn in which a summary was refused (retried at the next)
    # Invocation and Delegation
    invocations: dict = {}  # id → {st: approve|pending|cred|sent|delegated, cid, turn, service, req, mcp}
    plan_ok: dict | None = None  # the plan the user approved: {turn, tools} (that turn only)
    started: list = []  # [{turn, service, req}]: what to call to stop what a call started (``on_stop``)
    next_inv: int = 0
    creds: dict = {}  # service → credential reference (never a secret)
    uncertain: list = []  # [{service, req, reported, digest, call_id}]: effects not known, unresolved
    resolutions: list = []  # [{call_id, st, service, resolution}]: the principal's, one per call_id (resolution.py)
    subagents: dict = {}  # id → {st: due|prov|narrow|narrowing|derive|deriving|start|run|abort|wait, task, prefix, …}


def phase(s: AgentState) -> str:
    """The base graph's state: a projection of the Agent's state (π, P-2)."""
    if s.closing is not None:
        return "Closing"
    if s.turn is not None:  # a turn, or a refresh (rediscovery between turns)
        return "Working"
    return "Idle" if initialized(s) else "Initializing"


BASE = frozenset({("Initializing", "Idle"), ("Initializing", "Closing"), ("Idle", "Working"), ("Idle", "Closing"),
                  ("Working", "Idle"), ("Working", "Closing")})


class Agent(Standard):
    type = "std.agent"
    State = AgentState
    PARAMS = {"model_source": MODEL_SOURCE, "limits": LIMITS_SCHEMA, "once": {"type": "boolean"},
              "approve": {"type": "array", "maxItems": 64, "items": {"type": "string", "maxLength": 128}}, "preapproved": {"type": "array", "maxItems": 64, "items": {"type": "string", "maxLength": 128}}}
    keyed = (Keyed("inbox", status="st", key=lambda e: e["id"]), Keyed("invocations", status="st"),
             Keyed("subagents", status="st"), Keyed("resolutions", status="st", key=lambda r: r["call_id"]), Keyed("boot", status="st"),
             Keyed("events", status="arch", key=lambda e: e["seq"]))
    fragments = (Server({"message", "task", "stop", "close", "refresh", "resolve"}), Environment, Discovery, Delegation, Ending,
                 Conversation, Context, Invocation, Resolution, Reasoning, Caller, Invalid)
    projection = Projection(image=phase, base=BASE)

    def answer_bytes(self, req: dict) -> int:
        """A ``resolve`` is kept four times over: as asked, as decided, in the transcript, and in its answer."""
        return 4 * bounds.RESOLUTION if req.get("op") == "resolve" else super().answer_bytes(req)

    def owing(self, x: AgentState) -> int:
        return super().owing(x) + resolution.owing(x, self.room)

    @invariant(reads=("turn", "inbox"))
    def one_turn(self, s: AgentState) -> bool:
        active = [e for e in s.inbox if e["st"] == "active"]
        return (s.turn is None and not active) or (s.turn is not None and [e["id"] for e in active] == [s.turn["msg"]])

    @invariant(reads=("calls", "invocations"))
    def calls_by_purpose(self, s: AgentState) -> bool:
        purposes = [c["purpose"] for c in s.calls]
        sent = {i for i, v in s.invocations.items() if v["st"] == "sent"}
        return all(p in PURPOSES for p in purposes) and purposes.count("reasoning.infer") <= 1 \
            and purposes.count("ctx.summarize") <= 1 \
            and sorted(c["inv"] for c in s.calls if c["purpose"] == "tool.invoke") == sorted(sent)

    @invariant(reads=("calls", "boot"))
    def no_inference_before_discovery(self, s: AgentState) -> bool:
        return not any(c["purpose"] == "reasoning.infer" for c in s.calls) or \
            s.boot.get("list", {}).get("st") in ("done", "failed")

    @invariant(reads=("turn", "invocations"))
    def nothing_new_after_stop(self, s: AgentState) -> bool:
        t = s.turn
        return t is None or not t["stopped"] or not any(
            v["turn"] == t["seq"] and v["st"] in ("approve", "pending", "cred") and not v.get("stopping")
            for v in s.invocations.values())

    @invariant(reads=("summary_through", "archived_through", "events"))
    def archived_before_discarded(self, s: AgentState) -> bool:
        return s.summary_through <= s.archived_through and all(e["seq"] > s.summary_through for e in s.events)

    @invariant(reads=("events",))
    def rounds_whole(self, s: AgentState) -> bool:
        called = {c["id"] for e in s.events if e["kind"] == "assistant" for c in e["calls"]}
        return all(e["cid"] in called for e in s.events if e["kind"] == "result")

    @invariant(reads=("closing", "inbox"))
    def closing_is_final(self, s: AgentState) -> bool:
        return s.closing in (None, "stopping") or not any(e["st"] == "queued" for e in s.inbox)


__all__ = ["Agent", "AgentState", "LIMITS", "harness", "phase"]
