"""What the Agent commits (SEL13; docs/spec/agent.md): the conversation, and the work it has others do.

``phase`` is the conversation's. Work, subagents and effects of unknown outcome are in tables of their own, because
they outlast it: a turn may end (Stop, Close) while a Tool still runs or a subagent is being made."""

from __future__ import annotations

import enum
from typing import Any

from entelia.raw import Endpoint
from entelia.standard import State
from entelia_std import protocol as P
from entelia_std.keyed import Job, ServiceState


class Phase(enum.Enum):
    STARTING = "starting"                   # the environment, the Model and the tools are being found, or found again
    IDLE = "idle"
    WORKING = "working"                     # a turn
    CLOSING = "closing"                     # nothing new begins; what was begun is waited for
    ENDED = "ended"                         # every end given back


class For:
    """What a call of ours is for, and what its ``about`` names."""
    LOOKUP = "lookup"                       # the name in ``tools`` (or ``missing``)
    MODEL = "env.model"
    LIST = "disc.list"
    TOOLS = "disc.mcp"                      # an MCP service
    SKILLS = "disc.skills"
    SKILL = "disc.skill"                    # a skill
    ARCHIVE = "ctx.archive"                 # an event's ``seq``
    SUMMARY = "ctx.summarize"               # the ``seq`` of the last event it stands for
    INFER = "reasoning.infer"               # the turn
    APPROVE = "tool.approve"                # a piece of work, as the next three
    AUTHORIZE = "tool.authorize"
    INVOKE = "tool.invoke"
    CREDENTIAL = "tool.credential"          # an MCP service
    STOP_STARTED = "tool.stop"              # the service
    PROVISION = "dlg.prov"                  # a subagent, as all that follow
    NARROW = "dlg.narrow"
    DERIVE = "dlg.derive"
    TASK = "dlg.task"
    REST = "dlg.rest"
    TELL = "dlg.ack"
    RESOLVER = "effect.resolver"            # a service
    CHECK = "effect.check"                  # a ``call_id``
    RECORD = "effect.record"                # a ``call_id``


ASKS = (For.APPROVE, For.AUTHORIZE)         # what is asked of the user


class Found(enum.Enum):
    DUE = "due"
    ASKED = "asked"
    DONE = "done"
    FAILED = "failed"


class Step(State):
    """A step of discovery: ``list``, ``mcp:<service>``, ``skills``, ``skill:<name>``."""
    omit_defaults = ("why",)
    st: Found
    why: str = ""                           # it, or a part of it, could not be had


class Turn(State):
    job: Job                                # the message it answers
    seq: int                                # of its first event: the turn's name
    calls: int = 0
    inferences: int = 0
    stopped: bool = False
    end: str | None = None                  # its answer


class Plan(State):
    """The plan the user approved, for the rest of its turn."""
    turn: int
    tools: list[str]


class Status(enum.Enum):
    UNAPPROVED = "unapproved"               # the user is asked first
    READY = "ready"
    UNAUTHORIZED = "unauthorized"           # a credential is asked for, and perhaps the user's consent
    SENT = "sent"
    DELEGATED = "delegated"                 # to the subagent of the same name


class Work(State):
    """A call of the Model's, until its result is in the transcript."""
    omit_defaults = ("mcp", "digest", "asked", "shown", "steps", "only", "on_stop", "authorize", "consents", "renewed")
    cid: str                                # the transcript's name for it
    turn: int
    tool: str
    service: str
    req: dict
    status: Status
    mcp: bool = False
    digest: str = ""                        # what makes another call the same effect
    asked: bool = False                     # the user, for what ``status`` waits for
    shown: dict | None = None               # the call as the user reads it
    steps: list[dict] | None = None         # a proposed plan: there is nothing to send
    only: str | None = None                 # of the names in the answer, those that contain this
    on_stop: dict | None = None             # how what it starts is stopped: ``{op, field}``
    authorize: str | None = None            # where the user consents
    consents: int = 0
    renewed: bool = False                   # its credential was refused once, and asked for again


class Started(State):
    """What a call started: it is stopped with its turn."""
    turn: int
    service: str
    req: dict
    due: bool = False


class Stage(enum.Enum):                     # of a subagent; only forward
    PROVISION = "provision"
    NARROW = "narrow"
    DERIVE = "derive"
    START = "start"
    RUN = "run"
    REST = "rest"                           # it answered, and has more unknown effects to name
    RETURN = "return"                       # it answered, or was told to close: its end comes back


class Child(State):
    omit_defaults = ("waiting", "stop", "told", "end", "files", "auth", "registry")
    task: str
    prefix: str
    write: bool
    allow: list[str] | None
    stage: Stage = Stage.PROVISION
    waiting: bool = False                   # for the answer that moves ``stage`` on
    stop: bool = False
    told: bool = False
    end: Endpoint | None = None
    files: Endpoint | None = None           # the narrowed workspace, until it is given
    auth: Endpoint | None = None            # the derived Auth end, until it is given
    registry: Endpoint | None = None


class Unknown(State):
    """An effect whose outcome nobody told us (external-effects.md X4). It stays, and the same call is not made
    again, until somebody says what happened, the Tool finds that this can be said, and the Tool's ledger has it."""
    omit_defaults = ("call_id", "reported", "end", "asked_end", "given", "asked", "decision", "unrecorded")
    service: str
    req: Any                                # as it is told, cut
    digest: str
    call_id: str | None = None              # without one it can only be told
    reported: bool = False
    end: Endpoint | None = None             # a channel that can only settle it; without one, the Tool's own
    asked_end: bool = False
    given: bool = False                     # ``end``, with our last answer: it is not ours to settle any more
    asked: Job | None = None                # the ``resolve`` being looked at
    decision: dict | None = None            # ours, once committed; then the ledger is told
    unrecorded: str | None = None           # the ledger did not take it, and why: the call stays blocked


class AgentState(ServiceState):
    format: int = 4
    phase: Phase = Phase.STARTING

    # ---- given by the creator
    model_source: dict = {"mode": "service", "name": "model"}
    tools: dict[str, Endpoint] = {}         # by service name; those not given are looked up, or provisioned
    descs: dict = {}                        # descriptions of the given tools (the session's scoped services)
    home: str = ""                          # the conversation's Workspace directory (its archive); "" for none
    skills: str = ""                        # the principal's skills directory (<skill>/SKILL.md); "" for none
    limits: dict = {}                       # over ``harness.LIMITS``
    once: bool = False                      # a one-shot task: the Agent ends after its answer
    stream: str = ""                        # the conversation's stream reference, sent with each inference
    approve: list = []                      # tools (``<service>__<op>``, ``<service>__*``) whose calls wait for the user's yes
    preapproved: list = []                  # a subagent's: the tools of its parent's approved plan (it cannot ask)
    env: dict | None = None                 # the registry's end, or the channel it will come on (C6.0)

    # ---- the environment and what was found in it
    joined: bool = False                    # the member notice is written (SEL5.4)
    found: dict[str, Step] = {}
    services: dict = {}                     # the registry's names and descriptions
    mcp: dict = {}                          # MCP service → its listed tools
    skill_index: list = []                  # [{name, description, path}]
    skills_more: int = 0                    # installed beyond the index (named in the prompt, found by ``skill__search``)
    missing: dict[str, str] = {}            # name → why its end could not be had
    failed: str | None = None               # no turn can be served, and why
    refresh: Job | None = None              # asked for what is being found again

    # ---- the conversation
    inbox: list[Job] = []                   # served in the order they were accepted
    turn: Turn | None = None
    answered: bool = False                  # ``once``: it has had its answer
    allow: list | None = None               # the only tools, by name (a parent's choice)
    closer: Job | None = None               # answered last
    askers: list[Job] = []                  # ``unresolved``, not answered yet
    heir: Endpoint | None = None            # who got the last answer

    # ---- the transcript
    events: list = []                       # [{seq, kind: user|assistant|result|answer, …, arch: new|sent|acked|failed|none}]
    next_seq: int = 0
    summary: str = ""                       # stands for every event up to ``summary_through``
    summary_through: int = -1
    archived_through: int = -1
    archive_head: str = ""                  # the digest of the latest archived event: this execution's chain
    compact_failed: int = -2                # the turn (-1: between turns) in which a summary failed; tried again in the next, or at the next message

    # ---- what others do for it
    work: dict[str, Work] = {}
    next_work: int = 0
    plan: Plan | None = None
    started: list[Started] = []
    creds: dict = {}                        # service → credential reference (never a secret)
    withdrawn: list[int] = []               # questions to the user nobody waits for any more: the service was told
    children: dict[str, Child] = {}
    uncertain: list[Unknown] = []
    settled: list[str] = []                 # the last settled effects, to say ``already_resolved``

    # all that no creator sets: in no initial state, and in no descriptor
    omit_defaults = (*ServiceState.omit_defaults,
                     "joined", "found", "services", "mcp", "skill_index", "skills_more", "missing", "failed", "refresh", "inbox", "turn",
                     "answered", "allow", "closer", "askers", "heir", "events", "next_seq", "summary", "summary_through",
                     "archived_through", "archive_head", "compact_failed", "work", "next_work", "plan", "started", "creds", "withdrawn",
                     "children", "uncertain", "settled")

    @property
    def running(self) -> Turn:
        assert self.turn is not None, "only while a turn runs"
        return self.turn


def environment(s: AgentState) -> Endpoint | None:
    """The end to the registry, once it was given."""
    return P.ep(P.env_ref(s.env)) if P.env_kind(s.env) == "endpoint" else None


def outstanding(s: AgentState, purpose: str, about: str | None = None) -> bool:
    return any(c.purpose == purpose and about in (None, c.about) for c in s.calls.values())


def turn_seq(s: AgentState) -> int:
    return s.turn.seq if s.turn is not None else -1


def number(name: str) -> int:
    """The order of ``work``: its names are ``i<n>``."""
    return int(name[1:])
