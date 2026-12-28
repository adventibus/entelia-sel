"""What the General Agent commits (docs/spec/executors/agent.md Part II §3): the conversation, the ends it holds for
each role, what each call it sent is for, and the duties it carries.

Every record here is plain data. Handlers digest messages into it; state functions act on it (``agent.py``). The
statuses are short strings, named as in the specification (``WANTED``, ``CHECKED``, …)."""

from __future__ import annotations

import enum
from typing import Any, ClassVar

from entelia.raw import Endpoint
from entelia.standard import State
from entelia_std.keyed import Job, ServiceState
from entelia_std.timing import WaitRec


class Phase(enum.Enum):
    """The control states of agent.md II.5.0: four selectors, the specialised states (one responsibility each), and the
    two ending states."""
    # selectors: read the state and enter the one state that has work; they send nothing
    IDLE = "idle"                           # no turn: intake or background duty
    PREPARE = "prepare"                     # a turn (or refresh) with no open work: what the next inference needs
    ACT = "act"                             # a turn with open work: the next step of that work
    CLOSING = "closing"                     # closer set: what must end before, and after, the last answer
    # specialised
    MAKE_ENDS = "make_ends"                 # the admin and handover ends
    TAKE_JOB = "take_job"                   # the inbox head
    DISCOVER = "discover"                   # ends for wanted roles; the services list; member
    LOAD_TOOLS = "load_tools"               # describe and listing pages
    LOAD_INSTRUCTIONS = "load_instructions"  # project instructions
    DISCOVER_SKILLS = "discover_skills"     # the Skill index
    LOAD_SKILL = "load_skill"               # Skill bodies
    PREPARE_SANDBOX = "prepare_sandbox"     # the Agent's own Sandbox: make, narrow, bind
    INFER = "infer"                         # the turn's inference: send it, take its answer
    COMPACT = "compact"                     # the summary of the oldest rounds
    APPROVE = "approve"                     # approval and plan questions
    AUTHORIZE = "authorize"                 # credentials and consent
    INVOKE_TOOLS = "invoke_tools"           # ready tool calls
    RUN_HELPERS = "run_helpers"             # the Model's agent__* calls
    RELAY = "relay"                         # helpers' questions to interaction
    ANSWER = "answer"                       # the job served
    # duties
    ARM_WAIT = "arm_wait"                   # a tracked std.wait for the next due, and none that is not needed
    CANCEL_WORK = "cancel_work"             # stop what was started
    WITHDRAW_QUESTIONS = "withdraw_questions"
    SETTLE_EFFECTS = "settle_effects"       # unknown effects: evidence steps, resolver ends, the retry policy
    ARCHIVE = "archive"                     # archive writes
    CLOSE_HELPERS = "close_helpers"         # close, its repeats and giving up; unresolved; release
    DISPOSE_SANDBOX = "dispose_sandbox"     # dispose an owned Sandbox, its repeats and giving up
    # ending
    HANDOVER = "handover"                   # the last answer, unresolved answers, handover, the final give-back
    ENDED = "ended"                         # everything handed over: end once no peer holds an end


SELECTORS = (Phase.IDLE, Phase.PREPARE, Phase.ACT, Phase.CLOSING)
DUTIES = (Phase.ARM_WAIT, Phase.CANCEL_WORK, Phase.WITHDRAW_QUESTIONS, Phase.RELAY, Phase.SETTLE_EFFECTS, Phase.CLOSE_HELPERS,
          Phase.DISPOSE_SANDBOX, Phase.ARCHIVE)


# The timed settings of I.9 (README §8a policy defaults): committed at creation in ``timing``, never changed by
# ``configure``; each on by default, ``None`` to turn it off (that wait then has no bound).
TIMING = {"call_wait_ms": 600_000, "question_wait_ms": 600_000, "helper_wait_ms": 3_600_000, "resolver_wait_ms": 60_000,
          "close_waits_ms": [10_000, 30_000, 60_000]}

USE = ("converse", "configure", "observe", "offer", "settle", "manage")     # the creation end's rights (I.3.1)
RIGHTS = (*USE, "admin", "relay", "handover")


class P_:                                   # what a call the Agent sent is for (``PendingCall.purpose``)
    DESCRIBE, LOOKUP, PROV, LIST, REG_LIST, PROJECT = "describe", "lookup", "prov", "list", "reg_list", "project"
    SKILL_LOCATE, SKILL_INDEX, SKILL_BODY = "skill_locate", "skill_index", "skill_body"
    INFER, SUMMARY, ARCHIVE, APPROVE, PLAN, AUTHORIZE, CREDENTIAL = "infer", "summary", "archive", "approve", "plan", "authorize", "credential"
    INVOKE, STOP_STARTED, WS_NARROW, BIND, DISPOSE, HELPER, RELAY = "invoke", "stop_started", "ws_narrow", "bind", "dispose", "helper", "relay"
    HELPER_STOP, HELPER_CLOSE = "helper_stop", "helper_close"
    RESOLVER, CHECK, RECORD, RECONCILE = "resolver", "check", "record", "reconcile"


EFFECT_STEPS = (P_.RESOLVER, P_.CHECK, P_.RECORD, P_.RECONCILE)
QUESTIONS = (P_.APPROVE, P_.PLAN, P_.AUTHORIZE, P_.RELAY)

# Invariant 25 (II.5.0): the one state that may add a ``pending`` entry of each purpose. ``PROV`` and ``WS_NARROW`` are
# owned by ``PREPARE_SANDBOX`` for the ``sandbox`` role and by ``DISCOVER`` otherwise.
OWNER = {P_.LOOKUP: Phase.DISCOVER, P_.REG_LIST: Phase.DISCOVER, P_.DESCRIBE: Phase.LOAD_TOOLS, P_.LIST: Phase.LOAD_TOOLS,
         P_.PROJECT: Phase.LOAD_INSTRUCTIONS, P_.SKILL_LOCATE: Phase.DISCOVER_SKILLS, P_.SKILL_INDEX: Phase.DISCOVER_SKILLS,
         P_.SKILL_BODY: Phase.LOAD_SKILL, P_.BIND: Phase.PREPARE_SANDBOX, P_.INFER: Phase.INFER, P_.SUMMARY: Phase.COMPACT,
         P_.APPROVE: Phase.APPROVE, P_.PLAN: Phase.APPROVE, P_.CREDENTIAL: Phase.AUTHORIZE, P_.AUTHORIZE: Phase.AUTHORIZE,
         P_.INVOKE: Phase.INVOKE_TOOLS, P_.HELPER: Phase.RUN_HELPERS, P_.RELAY: Phase.RELAY,
         P_.STOP_STARTED: Phase.CANCEL_WORK, P_.HELPER_STOP: Phase.CANCEL_WORK, P_.ARCHIVE: Phase.ARCHIVE,
         P_.HELPER_CLOSE: Phase.CLOSE_HELPERS, P_.DISPOSE: Phase.DISPOSE_SANDBOX,
         **dict.fromkeys(EFFECT_STEPS, Phase.SETTLE_EFFECTS)}


class Binding(State):
    """An end held for one role (II.3.3). ``status``: WANTED ASKED ACTIVE RELEASING DISPOSE_DUE DISPOSING GIVEN_UP
    FAILED."""
    omit_defaults = ("end", "owned", "delegation", "rule", "offer", "name", "sandbox", "why", "dispose")
    role: str
    status: str
    end: Endpoint | None = None
    owned: bool = False                     # the Agent made the resource (a Sandbox): disposed of before giving back
    delegation: Any = "none"                # "none" | "same" | {narrow: {op, fields}}
    rule: dict | None = None                # a listing binding's rule (the binder's, or the source's published one)
    offer: str | None = None
    name: str | None = None                 # looked up by this name, or made by ``prov`` of this type
    sandbox: SandboxUse | None = None
    why: str | None = None
    dispose: dict | None = None             # {call, sent}: DISPOSE_SANDBOX's repeats; the deadline is pending[call].due


class SandboxUse(State):
    """The logical Sandbox's attachment (II.5.11). ``attach``: NONE NARROWING NARROWED BINDING BOUND FAILED."""
    ws: int | None = None                   # the Workspace binding it is attached to; None: standalone
    attach: str = "NONE"
    ws_end: Endpoint | None = None          # the narrowed Workspace end, until the ``bind`` that transfers it


class Source(State):
    """A context source (II.3.4): stale while ``held != gen``; due while stale and ``asked != gen``."""
    omit_defaults = ("supplier", "asked", "held", "version", "failed", "required", "cursor")
    gen: int = 0
    supplier: int | None = None
    asked: int | None = None
    held: int | None = None
    version: str | None = None
    failed: str | None = None
    required: bool = False
    cursor: str | None = None


class Offer(State):
    via: Endpoint
    source: str
    revision: int
    binding: int
    tools: list[str]
    follows: str | None = None
    stale: int | None = None


class ToolRec(State):
    """A tool by its Model-visible name. ``binding`` None: the Agent's own tool. ``rev`` +1 on every change."""
    omit_defaults = ("hidden",)
    entry: dict
    binding: int | None
    source: str
    rev: int = 1
    hidden: str | None = None


class Skill(State):
    """``state``: LISTED LOADING LOADED STALE."""
    omit_defaults = ("version", "body", "body_version")
    location: str
    description: str
    binding: int
    gen: int
    state: str = "LISTED"
    version: str | None = None
    body: str | None = None
    body_version: str | None = None


class Turn(State):
    omit_defaults = ("calls", "inferences", "stopped", "end", "reason", "steer", "compact_failed", "opaque")
    job: Job
    seq: int
    calls: int = 0
    inferences: int = 0
    stopped: bool = False
    end: str | None = None                  # its answer's text, once decided
    status: str = "completed"
    reason: str | None = None
    steer: list[str] = []
    compact_failed: bool = False
    opaque: dict | None = None              # the final answer's opaque parts and the Model binding that made them


class Inference(State):
    id: int
    turn: int
    shown: dict[str, list]                  # tool -> [binding, ToolRec.rev]
    instr: list[int]                        # [system rev, user rev]
    steer_shown: int
    obsolete: bool = False
    answer: dict | None = None


class Compaction(State):
    id: int
    through: int
    asked: bool = False
    answer: dict | None = None


class Approval(State):
    binding: str
    operation: str
    revision: str
    scope: Any
    expires: dict
    input_digest: str | None = None
    range: dict | None = None
    used: int = 0


class Work(State):
    """A call of the Model's until its result is an event. ``status``: CHECKED ASKING APPROVED CREDENTIAL CONSENT
    CONSENTING AUTHORIZED SENT LATE OWN. ``LATE``: sent and past its wait; ``{no_answer}`` was shown for it, its call is
    still pending and its answer is recorded late."""
    omit_defaults = ("binding", "tool_rev", "req", "digest", "input_digest", "scope", "approval", "consents", "auth_pending",
                     "helper", "cred", "renewed", "own")
    cid: str
    turn: int
    tool: str
    status: str
    binding: int | None = None
    tool_rev: int = 0
    req: dict = {}                          # the request to send, without its credential reference
    digest: str = ""                        # the effect: what makes another call the same one (I.6.3)
    input_digest: str = ""                  # of the request to be sent (README §6)
    scope: Any = None
    approval: Approval | None = None
    consents: int = 0
    auth_pending: Any = None
    helper: str | None = None
    cred: list | None = None                # [resource, scope] when the entry takes a credential
    renewed: bool = False                   # its credential was refused once, and asked for again
    own: dict | None = None                 # an Agent's own tool: its input, and the step it is at


class Sent(State):
    """What a call meant when it was sent (II.4, README §8c): set in the commit of the send, never changed; a reply is
    read against it, never against what is active when it comes."""
    omit_defaults = ("rev", "principal", "scope", "approval", "may_effect", "entry")
    rev: str | None = None                  # the tool revision shown (invoke), or the source's generation (reads)
    principal: str | None = None            # credential calls: the auth binding's principal; invoke: the credential's
    scope: Any = None                       # the authority it was sent under (README §6 scope)
    approval: int | None = None             # the uses of the approval it was sent under
    may_effect: bool = False                # harness.may_effect at the send (a Model's class, Auth's effect_free)
    entry: dict | None = None               # invoke: the entry's {stop?, files?, answer?} a result is read with


class PendingCall(State):
    """What a call the Agent sent is for. ``due``: its deadline by its wait class (II.5.2), set at the send (moved by a
    repeat's send); ``abandoned``: past it and acted on, kept for correlation only; ``sent``: its recorded meaning."""
    omit_defaults = ("binding", "gen", "work", "helper", "effect", "source", "started", "due", "abandoned")
    purpose: str
    binding: int | None = None
    gen: int = 0
    work: str | None = None
    helper: str | None = None
    effect: str | None = None               # the unsettled entry's call_id (or its event seq for an archive write)
    source: str | None = None
    started: int | None = None
    due: int | None = None
    abandoned: bool = False
    sent: Sent | None = None


class Unsettled(State):
    omit_defaults = ("call_id", "scope", "end", "asked_end", "told", "given", "fenced", "resolving", "decision", "reconciled",
                     "next", "candidate", "end_due", "end_refused", "end_wait", "end_next")
    binding: int
    what: dict                              # {tool, op, request (cut)}
    digest: str
    input_digest: str
    call_id: str | None = None
    scope: Any = None
    end: Endpoint | None = None             # a resolver end
    asked_end: bool = False
    told: bool = False
    given: bool = False
    fenced: bool = False
    resolving: Job | None = None
    decision: dict | None = None
    reconciled: bool = False
    next: str | None = None                 # RECONCILE | CHECK | RECORD
    candidate: str | None = None
    end_due: bool = False
    end_refused: bool = False
    end_wait: int = 0
    end_next: int | None = None


class Child(State):
    """A helper Agent. ``status``: MAKING READY WORKING CLOSING ENDED GIVEN_UP."""
    omit_defaults = ("end", "task", "progress", "result", "close_due", "stop_due", "unresolved_due", "close",
                     "release_due", "spec", "wants", "ends", "ws", "once")
    status: str
    end: Endpoint | None = None
    once: bool = False
    task: str | None = None                 # the work cid waiting on it
    progress: dict | None = None
    result: dict | None = None
    close_due: bool = False
    stop_due: bool = False
    unresolved_due: bool = False
    close: dict | None = None               # {call, sent}: the deadline is pending[call].due
    release_due: bool = False
    spec: dict | None = None                # what the Model asked: {text, input, allow, prefix, write}
    wants: list[str] = []                   # setup steps still to answer (roles whose narrowed or derived end is asked)
    ends: dict[str, Endpoint] = {}          # II.3.3 ``give_back``: role -> the end made for it, not yet passed or returned
    ws: int | None = None                   # the Workspace binding its narrowed end came from


class Started(State):
    id: int
    binding: int
    req: dict
    turn: int
    due: bool = False
    sent: bool = False


class Relay(State):
    helper: str
    job: Job
    call: int | None = None


class Closer(State):
    omit_defaults = ("job", "task", "result", "seq", "text", "stop", "opaque")
    job: Job | None = None                  # the ``close``
    task: Job | None = None                 # the ``task`` whose turn ended, answered last with ``result``
    result: dict | None = None
    seq: int | None = None                  # that turn's sequence, and its whole text: its answer event comes with
    text: str | None = None                 # the last answer (B3)
    stop: Endpoint | None = None            # a ``Stop``'s end
    opaque: dict | None = None              # that answer's opaque parts with their binding, kept in its event


class Narrow(State):
    job: Job
    rights: list[str]


class Refresh(State):
    job: Job
    stopped: bool = False


class Return(State):
    end: Endpoint
    via: Endpoint                           # given back over this channel (``end`` itself: to its service)


class Notice(State):
    to: Endpoint
    msg: dict
    end: Endpoint | None = None             # transferred with it


class Plan(State):
    work: str
    turn: int
    steps: list[dict]
    uses: int = 1
    status: str = "CANDIDATE"
    call: int | None = None


class AgentState(ServiceState):
    format: int = 9
    phase: Phase = Phase.IDLE
    clock: int = 0                                      # the committed time (ms): never decreases (II.5.0, Time)

    # ---- creation parameters (I.8.1; settings, II.3.3): committed, never read from a Worker's configuration
    bindings: dict[str, Endpoint] = {}                  # at creation: role -> end (the records are ``held``)
    tools: dict[str, Endpoint] = {}                     # session target: ``tools.<name>`` -> end
    delegation: dict[str, Any] = {}                     # role or ``tools`` name -> how that binding passes to helpers (I.3.3)
    descs: dict = {}                                    # session target: the services' descriptions
    env: dict | None = None                             # session target: the Registry's end, or the channel it comes on
    owner: Endpoint | None = None                       # the creation end, when the creator names it (a Provider's handover)
    lookups: dict[str, str] = {}                        # role -> name to look up through ``registry``
    system: str = ""
    user_instructions: str = ""
    features: dict = {}
    limits: dict = {}
    approval: list = []
    allow: list | None = None
    once: bool = False
    admin: Any = False                                  # false | true | "separate"
    handover: str = "none"                              # "none" | "creator" | "separate"
    timing: dict = TIMING
    stream: str = ""
    home: str = ""
    skills: list = []
    working_dir: str = ""
    disabled_skills: list = []

    # ---- who may ask what (I.3)
    started_up: bool = False
    rights: dict[Endpoint, list[str]] = {}
    admin_due: bool = False
    handover_due: bool = False
    handover_ep: Endpoint | None = None
    records: dict[Endpoint, dict[str, dict]] = {}       # key (JSON) -> {req: its digest, out}
    revision: int = 0
    instr_rev: list[int] = [0, 0]                       # [system, user]

    # ---- bindings, sources, tools
    held: dict[int, Binding] = {}                     # II.3.2 ``bindings``: every end held for a role, by BindingId
    active_bindings: dict[str, int] = {}
    next_binding: int = 0
    sources: dict[str, Source] = {}
    describes: dict[int, dict] = {}                     # binding -> what its describe said (kept parts)
    services: dict[str, dict] = {}                      # the Registry's names and descriptions
    project: list = []                                  # [{path, text, version}]
    offers: dict[str, Offer] = {}
    next_offer: int = 0
    tool_table: dict[str, ToolRec] = {}
    excluded: dict[str, str] = {}                       # listed or offered names not registered, and why
    skill_index: dict[str, Skill] = {}
    skill_notes: list[str] = []
    approvals: list[Approval] = []
    plan: Plan | None = None
    credentials: dict[str, dict] = {}                   # "<resource> <scope>" -> {ref, principal, binding}

    # ---- the conversation
    inbox: list[Job] = []
    refresh: Refresh | None = None
    turn: Turn | None = None
    inference: Inference | None = None
    next_inference: int = 0
    compaction: Compaction | None = None
    work: dict[str, Work] = {}
    next_work: int = 0
    pending: dict[int, PendingCall] = {}
    started: list[Started] = []
    next_started: int = 0
    helpers: dict[str, Child] = {}
    next_helper: int = 0
    relayed: dict[str, Relay] = {}
    withdrawals: list[int] = []                         # question calls to withdraw (U4)
    sent_withdrawals: list[int] = []                    # of those, the ones whose ``withdraw`` is out
    notices: list[Notice] = []
    returns: list[Return] = []
    narrows: list[Narrow] = []
    relay_ends: dict[Endpoint, str] = {}                # a relay end the Agent made -> its helper
    files_read: dict[str, dict] = {}
    located: dict[str, str] = {}                        # Skill names found by the locate step -> their location
    events: list = []
    next_seq: int = 0
    summary: str = ""
    summary_through: int = -1
    archived_through: int = -1
    archive_head: str = ""
    last_input: dict | None = None
    unsettled: list[Unsettled] = []
    settled: list[str] = []
    heir: Endpoint | None = None
    askers: list[Job] = []
    last_sent: bool = False
    closer: Closer | None = None
    leftovers: list[dict] = []
    joined: bool = False
    init_failed: str | None = None
    turns: int = 0                                      # turns served (the refused one-shot ``task`` rule, H6)
    waits: list[WaitRec] = []                           # the tracked std.wait wake-ups (II.5.3), ≤ limits.waits
    next_wait: int = 0                                  # the next Wait's id
    last_spawn_ms: int | None = None                    # when the last Wait was spawned (timing.md rule B3)
    slice_ms: int = 60_000                              # the slice in force at that spawn (timing.md §III.3): its gate

    INITS: ClassVar[tuple[str, ...]] = (
        "bindings", "tools", "delegation", "descs", "env", "owner", "lookups", "system", "user_instructions", "features", "limits",
        "approval", "allow", "once", "admin", "handover", "timing", "stream", "home", "skills", "working_dir",
        "disabled_skills")
    omit_defaults = (*ServiceState.omit_defaults, "delegation", "clock", "started_up", "rights", "admin_due", "handover_due", "handover_ep", "records",
                     "revision", "instr_rev", "held", "active_bindings", "next_binding", "sources", "describes", "services",
                     "project", "offers", "next_offer", "tool_table", "excluded", "skill_index", "skill_notes", "approvals", "plan",
                     "credentials", "inbox", "refresh", "turn", "inference", "next_inference", "compaction", "work", "next_work",
                     "pending", "started", "next_started", "helpers", "next_helper", "relayed", "withdrawals", "sent_withdrawals", "notices", "returns",
                     "narrows", "relay_ends", "files_read", "located", "events", "next_seq", "summary", "summary_through", "archived_through",
                     "archive_head", "last_input", "unsettled", "settled", "heir", "askers", "last_sent", "closer", "leftovers",
                     "joined", "init_failed", "turns", "waits", "next_wait", "last_spawn_ms", "slice_ms")
