"""Sandbox (``std.sandbox``, SEL12): runs commands in an isolated runtime; sandbox.md Part I is its contract, Part II
this design.

A Sandbox is ``standalone`` (its own files only) or attached to one Workspace scope, ``r`` or ``rw``, for its whole
life. Its **management end** is the creator's handover end (``handover``); ``narrow`` makes **execution ends**, each
a new channel. Any other end carries no role (``no_scope``). An execution end may ``poll`` and ``cancel`` only the
commands started through it: another end's run is ``unknown_run``, as one that never existed.

Handlers only digest into state; the state functions act (README §8a), one responsibility each (``step``; Part II
§5). ``SERVE`` only accepts and records: every backend operation kind has exactly one state that performs it.
``CHECK`` checks the policy once; ``RECOVER`` and ``ADOPT`` close what a lost activation or the operator left;
``ATTACH`` asks the Workspace for attachments; ``ALLOCATE`` makes, resumes or finds the runtime; ``EXECUTE`` starts the
oldest accepted command; ``OBSERVE`` notices which background commands have ended (a read); ``SYNC`` writes a finished
command's changes back, or the copy before a release; ``CANCEL`` stops runs; ``SUSPEND`` stops the runtime;
``RELEASE`` starts a release and decides its phase; ``REMOVE`` removes the runtime and records what is proven; ``WAKE``
keeps the Waits that bring the Sandbox back at its dues (timing.md Pattern B; nothing rests with a hint); ``ENDING``
gives every end back once nobody can reach it; ``ENDED`` terminates. Each runs in its own activation (``ctx.enter``
ends one), so waiting, writing back and removing are never chained in one."""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import re
from typing import Any

from entelia import Endpoint
from entelia.standard import HandlerContext, State, TransitionContext, state
from entelia_std import effects, process, runtime, timing
from entelia_std import protocol as P
from entelia_std import scope as S
from entelia_std.keyed import Job, Pending, mentioned
from entelia_std.record import Kept, St
from entelia_std.tool import ADOPT, ADOPTION, EFFECT_OPS, RECOVER, SERVE, Rejected, ToolService, ToolState

from .attachment import KINDS, NotAttachable
from .backend import POLICY, TIMED, Gone, NotWritten, SandboxBackend, UnknownRun, Unsupported, effective, unenforceable

log = logging.getLogger("entelia_sandbox")

# its own states (Part II §5)
CHECK, WAKE, ATTACH, ALLOCATE, EXECUTE, OBSERVE, SYNC, CANCEL, SUSPEND, RELEASE, REMOVE, ENDING, ENDED_ = (
    "CHECK", "WAKE", "ATTACH", "ALLOCATE", "EXECUTE", "OBSERVE", "SYNC", "CANCEL", "SUSPEND", "RELEASE", "REMOVE",
    "ENDING", "ENDED")
DRIVERS = {"process": "entelia_sandbox.runtimes:LocalRuntime", "bwrap": "entelia_sandbox.runtimes:BwrapRuntime",
           "container": "entelia_sandbox.runtimes:ContainerRuntime"}


class Unresolvable(runtime.NotHere):
    """This Worker cannot run the driver the executor selected: no answer, no fallback."""


def resolve(driver: str) -> SandboxBackend:
    """The Worker's runtime for ``driver`` (its ``sandbox_drivers`` may add or replace adapters)."""
    cfg = runtime.config()
    spec = {**DRIVERS, **(cfg.get("sandbox_drivers") or {})}.get(driver)
    if spec is None:
        raise Unresolvable(f"this Worker has no sandbox driver {driver!r}")
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)(cfg)


# ---- state (sandbox.md II §4), format 8 -----------------------------------------------------------------------------


class Policy(State):
    """The committed limits (Part I §9); each null field is the driver's default, stated in ``describe``."""
    omit_defaults = ("isolation", "cpu", "memory_mb", "disk_mb", "processes", "command_s", "background_s", "parallel",
                     "output_bytes", "copy_bytes", "network", "data")
    isolation: str | None = None    # none | namespaces | container | vm: the least required
    cpu: int | None = None
    memory_mb: int | None = None
    disk_mb: int | None = None
    processes: int | None = None
    command_s: int | None = None    # the longest ``run``
    background_s: int | None = None  # the longest ``start``
    parallel: int | None = None     # background runs at once
    output_bytes: int | None = None  # kept of each stream
    copy_bytes: int | None = None   # largest attached scope for ``copy``
    network: str | None = None      # none | open
    data: str | None = None         # standalone: kept (null) | disposable


class Timed(State):
    """The timed settings (Part I §8), each in ms or null (off): the Sandbox's own decisions, woken by its Waits."""
    omit_defaults = ("idle_ms", "lifetime_ms", "release_retry_ms")
    idle_ms: int | None = None
    lifetime_ms: int | None = None
    release_retry_ms: int | None = 60_000


class Call(State):
    via: Endpoint
    key: int | str


class Runtime(State):
    """The one runtime. ``id`` is fixed from the creation identity before any outside call (C0): every Worker reaches
    the same runtime by it, and never makes a second one."""
    omit_defaults = ("ready_ms", "active_ms", "cause", "data", "unsynced")
    id: str | None = None           # "sbx-" and 20 hex digits, from C0 on
    status: str = "unallocated"     # unallocated allocating ready suspended disposed (Part I §8)
    generation: int = 0
    backend_id: str | None = None   # set once an ``ensure`` confirmed a runtime ("had a runtime")
    ready_ms: int = 0               # when it was made or resumed (the lifetime's start)
    active_ms: int = 0              # when a command last left it (the idle time's start)
    cause: str | None = None        # disposed lost lifetime, iff ``disposed``
    data: str | None = None         # where its kept data is (standalone ``kept``), once released
    unsynced: list[str] = []        # paths a lifetime release could not write back; tried again after the next command
    lost: int = 0                   # how often it was found gone and made again (attached)
    last_lost: Call | None = None   # the command that found it so


class Command(State):
    """Every command (``run`` and ``start``), and its lifecycle: accepted → started → running (``start``) → finished →
    synced. ``result`` from ``finished`` on; from ``synced`` on it is what a ``poll`` reads."""
    omit_defaults = ("end", "result", "syncing", "reply_to", "found", "seen_ms", "attachment")
    via: Endpoint
    key: int | str
    call_id: str | None
    kind: str                       # run | start
    generation: int
    status: str                     # accepted started running finished synced
    started_ms: int
    timeout_s: int
    end: str | None = None          # exited cancelled lost unknown
    result: dict | None = None
    syncing: bool = False           # its write-back was begun (C9a)
    reply_to: Job | None = None     # a ``run``'s call, answered at ``synced``
    found: dict | None = None       # the runtime it ran on (``Found``)
    seen_ms: int = 0                # the last time ``OBSERVE`` read it running; 0: never since it started or was cancelled
    attachment: dict | None = None  # the attachment it runs with (``Kept.given``), kept with it for its write-back:
                                    # a ``start``'s record entry is released once its caller's later keys pass it


class Release(State):
    """The release under way (Part I §8) and the two facts of its last removal attempt."""
    omit_defaults = ("jobs", "discard", "attempts", "next_ms", "call_id", "asked", "attachment", "attach_failed",
                     "unsynced", "home", "processes")
    reason: str                     # dispose owner_gone lifetime
    phase: str = "start"            # start wait sync remove given_up
    jobs: list[Job] = []            # the ``dispose`` calls it answers
    discard: bool = False
    attempts: int = 0               # failed attempts of the phase under way
    next_ms: int = 0                # the phase's due
    call_id: str | None = None      # its own ledger call (class idempotent), from the first removal on
    asked: int | None = None        # the key of its ``attach``
    attachment: dict | None = None  # the attachment its write-back uses
    attach_failed: int = 0
    unsynced: list[str] = []
    home: str | None = None         # deleted kept
    processes: str | None = None    # ended unconfirmed


class Attaching(State):
    """A call that waits for its attachment: the Workspace's answer to an ``attach`` asked for it alone (H_K)."""
    job: Job
    asked: int | None = None        # the key of that call
    answer: dict | None = None      # read and checked: the call is in ``work``
    refused: bool = False           # the call was refused, its channel having come back unanswered; the ``attach``
                                    # stays outstanding (SEL-4: a call leaves the record only with its reply read)


class Return(State):
    """The Workspace end of a refused ``bind``, to go back to its requester over ``via`` (B6)."""
    end: Endpoint
    via: Endpoint


class SandboxState(ToolState):
    omit_defaults = (*ToolState.omit_defaults, "step", "attaching", "ends", "returns", "commands", "binding",
                     "effect_deadline_ms", "release", "cancel_next_ms", "cancel_attempts")
    format: int = 8
    step: str = CHECK               # the control state: first the policy check
    mode: str = "rw"                # standalone | r | rw, fixed at creation
    connection: str | None = "copy"  # copy | direct; null iff standalone
    policy: Policy = Policy()
    timed: Timed = Timed()
    driver: str = "bwrap"
    effect_deadline_ms: int | None = None   # the creator's: after it the backend guarantees a call lands no more (§6)
    handover: Endpoint | None = None  # the management end: the creator's handover end
    spawn: Endpoint | None = None   # its own end of its spawn channel (the provider's template: {$ref: self})
    ws: Endpoint | None = None      # the Workspace end, set once (at creation, or by an accepted ``bind``)
    setup: str = "unchecked"        # ok, or the policy field the driver can never enforce (C0)
    capabilities: dict = {}         # the driver's published capabilities, read at C0
    effective: dict = {}            # the policy in force, read at C0
    ends: dict[Endpoint, str] = {}  # execution ends made by ``narrow``
    binding: Endpoint | None = None  # the end of an accepted ``bind``, until its ``attach`` is answered
    returns: list[Return] = []
    runtime: Runtime = Runtime()
    commands: dict[str, Command] = {}
    attaching: list[Attaching] = []
    release: Release | None = None
    cancel_next_ms: int = 0         # a returned end's failed cancel is tried again from then on
    cancel_attempts: int = 0


RUN_ID = re.compile(r"^run-[0-9a-f]{16}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
ENV_BYTES = 4096                    # of a request's ``env``
MANAGE = frozenset({"bind", "suspend", "dispose", "narrow"})
COMMANDS = frozenset({"run", "start"})
RUNS = frozenset({"poll", "cancel"})
ANY_POLICY = frozenset({"describe", "status", "dispose"})   # served whatever the committed policy
ENDS_MAX = 64                       # execution ends at once
KEPT_ENDED = 256                    # ended commands kept
RETRY_MS = 60_000                   # a returned end's failed cancel: the first wait
CANCEL_WAITS = (1, 5)               # times RETRY_MS after the first and second failed cancel; the third gives up
CANCEL_TRIES = 3
RELEASE_WAITS = (1, 5, 15, 60)      # times release_retry_ms after each failed attempt; the fifth gives up
RELEASE_TRIES = 5
GRACE_MS = 5_000                    # a background command's waiter has ended it this long after its time limit
OBSERVE_AGAIN_MS = 60_000           # one still running past its due is read again this long after
DUE = "due"                         # the duty of ``WAKE``'s Waits: ``due:<n>``
IN_FLIGHT = ("accepted", "started", "running", "finished")
FIELDS = {"run": {"argv", "cwd", "timeout_s", "env"}, "start": {"argv", "cwd", "timeout_s", "env"}, "poll": {"run"},
          "cancel": {"run"}, "bind": {"ws"}, "dispose": {"discard"}}
WORKER_LIMITS = ("command_s", "background_s", "parallel", "output_bytes", "copy_bytes")
SHOWN = ("isolation", "network", "background", "suspend", "release", "proves_ended", "mount", "connections", "enforces")


def run_id(job: Job) -> str:
    """A command's name, from its call: the same on every Worker and every retry."""
    return "run-" + hashlib.sha256(json.dumps([P.ref(job.via), job.key], sort_keys=True).encode()).hexdigest()[:16]


def refusal_name(out: dict) -> str:
    """The reason's name of an issuer's ``refused`` answer (README §1: the name, or ``{why, …}`` as attachment.md §5 gives
    ``no_common_kind {offered}``); ``uncertain`` for an ``uncertain``."""
    return P.reason(out) or "uncertain"


def empty() -> dict:
    return {"text": "", "cut": False, "bytes": 0}


SCHEMAS = {
    "run": {"type": "object", "required": ["argv"], "properties": {
        "argv": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "cwd": {"type": "string"}, "timeout_s": {"type": "number"},
        "env": {"type": "object", "additionalProperties": {"type": "string"}}}},
    "poll": {"type": "object", "required": ["run"], "properties": {"run": {"type": "string"}}},
}
SCHEMAS["start"], SCHEMAS["cancel"] = SCHEMAS["run"], SCHEMAS["poll"]
OFFERED = {
    "run": "Run a command (argv, no shell) in the sandbox and wait for it; `cwd` is its working directory. Each "
           "command states its cwd and env: nothing carries over. Nonrepeatable: an uncertain run is not retried.",
    "start": "Start a long command (argv, no shell) in the background; answers its `run` id at once. Follow it with "
             "poll; stop it with cancel. Nonrepeatable.",
    "poll": "The state of a started run: `running`, or its end (`exited` or `cancelled`, with exit, stdout, stderr and "
            "its changes), or `lost` (its effects are unknown).",
    "cancel": "Stop a started run. A cancelled run may have had effects: poll it for what it left.",
}


class Sandbox(ToolService[SandboxState]):
    """Command execution in one runtime (SEL12), non-repeatable (H_NR); sandbox.md."""

    type = "std.sandbox"
    control_field = "step"
    effect = "nonrepeatable"
    LOCAL = frozenset({"bind", "status", "narrow", "poll"})
    OPS = COMMANDS | RUNS | LOCAL | {"suspend", "dispose"}
    INIT = ("mode", "connection", "policy", "timed", "driver", "handover", "spawn", "ws", "effect_deadline_ms")
    # Part I §2, §5: what a provider's policy may let a requester (an Agent's ``prov``) choose; the rest is the creator's
    PARAMS = {"mode": {"enum": ["standalone", "r", "rw"]}, "connection": {"enum": ["copy", "direct", None]}}
    PARAM_SCHEMAS = {"effect_deadline_ms": {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]}}
    EFFECT_FREE = frozenset({"status", "bind", "narrow", "poll"})
    REPEAT_SAFE = frozenset({"status", "bind", "narrow", "poll", "cancel", "suspend", "dispose"})
    SUPERSEDABLE = frozenset({"poll", "cancel", "suspend", "dispose"})
    HISTORY = (*ToolService.HISTORY, "handover", "ends", "commands", "runtime")

    # ---- what it declares of its effects (sandbox.md §6) ------------------------------------------------------

    @staticmethod
    def client_wait_ms(s: SandboxState) -> int:
        return int(s.effective.get("command_s") or 30) * 1000

    @staticmethod
    def effect_deadline_ms(s: SandboxState) -> int | None:
        return s.effect_deadline_ms

    def target(self, s: SandboxState, job: Job) -> dict:
        """The same resource (README §5): the same run (``poll``, ``cancel``), else the same runtime."""
        return {"runtime": s.runtime.id, **({"run": job.req.get("run")} if job.req["op"] in RUNS else {})}

    def gone(self, s: SandboxState, row: dict) -> bool | None:
        """``process_gone`` (§6): a command (``run``, ``start``) once the backend proves every process of the call
        ended, by the identity its processes carry (``ENTELIA_CALL``), and nothing it changed is left unwritten in the
        copy; a ``cancel`` once the backend proves the run ended; a ``dispose`` once the runtime is disposed. Never
        ``poll``. Only on the host the call ran on; a driver that cannot tell proves nothing."""
        op = row["identity"]["op"]
        if op == "dispose":
            return True if s.runtime.status == "disposed" else None
        if op not in ("cancel", *COMMANDS):
            return None
        if s.runtime.status == "disposed":
            return True                         # its release proved every process of the runtime ended
        if any((a["owner"] or {}).get("host") != process.host_id() for a in row["attempts"]):
            return None                         # its processes are, or were, on another host
        k = next((k for k in s.record if k.call_id == row["call_id"]), None)
        if k is None:
            return None
        rt = resolve(s.driver)
        try:
            if op == "cancel":
                return s.runtime.backend_id is not None and rt.run_ended(s.runtime.backend_id, k.job.req["run"]) is True or None
            bid = s.runtime.backend_id or rt.lookup(s.runtime.id)
            if getattr(rt, "ended", None) is None or rt.ended(bid or "", row["call_id"]) is not True:
                return None
            return bid is None or not rt.unwritten(bid, (k.given or {}).get("attachment")) or None
        except (Gone, UnknownRun):
            return None

    def reconcile(self, s: SandboxState, call_id: str, row: dict) -> str:
        """Only for ``dispose`` (§6): ``happened`` once a release confirmed the runtime absent; else ``unknown``. A
        command's own outcome is never reconciled here."""
        if row["identity"]["op"] == "dispose" and s.runtime.status == "disposed":
            return "happened"
        return "unknown"

    def achieved(self, s: SandboxState, wanted: dict, req: dict, result: Any) -> bool:
        """Superseding (§6): the later answer shows the effect achieved; never for ``run`` or ``start``."""
        op = wanted.get("op")
        if not isinstance(result, dict) or op != req.get("op"):
            return False
        if op == "poll":
            changes = result.get("changes")
            return wanted.get("run") == req.get("run") and result.get("status") in ("exited", "cancelled") \
                and (changes is None or changes.get("complete") is True)
        if op == "cancel":
            return wanted.get("run") == req.get("run")
        if op == "suspend":
            return result.get("status") == "suspended"
        return op == "dispose" and result.get("disposed") is True

    def op_schema(self, op: str) -> Any:
        return SCHEMAS.get(op)

    def described(self, s: SandboxState) -> dict:
        a = s.capabilities
        rw = s.mode == "rw"
        tools = []
        for op in ("run", "start", "poll", "cancel"):
            if op != "run" and not a.get("background"):
                continue
            tools.append({"name": op, "description": OFFERED[op], "operation": op, "input_schema": SCHEMAS[op],
                          "answer": "result", "revision": self.revision(s, op),
                          **({"paths": ["cwd"]} if op in COMMANDS else {}),
                          **({"files": "changes"} if rw and op in ("run", "poll") else {}),
                          **({"effect_group": "command"} if op in COMMANDS else {}),
                          **({"stop": {"op": "cancel", "field": "run"}} if op == "start" else {})})
        shared = super().described(s)
        return {**shared, "mode": s.mode, "connection": s.connection, "policy": s.effective,
                "capabilities": {k: a.get(k) for k in SHOWN},
                "worker_limits": {k: s.effective.get(k) for k in WORKER_LIMITS},
                "timed": {**shared["timed"], "idle_ms": s.timed.idle_ms, "lifetime_ms": s.timed.lifetime_ms,
                          "release_retry_ms": s.timed.release_retry_ms},
                "attachment": {"kinds": list(KINDS), "enforced": "holder"},
                "offer": {"tools": tools}}

    # ---- who may ask what (Part I §3) ---------------------------------------------------------------------------

    def role(self, s: SandboxState, e: Endpoint) -> str | None:
        return "manage" if s.handover is not None and e == s.handover else s.ends.get(e)

    def given_end(self, ctx: HandlerContext[SandboxState], job: Job) -> Endpoint | None:
        """The end a ``bind`` names, if it was transferred with it and is no end of ours already."""
        s, e = ctx.state, P.ep(job.req.get("ws")) if isinstance(job.req.get("ws"), dict) else None
        known = {s.ws, s.binding, s.handover, s.spawn, job.via, *s.ends, *s.resolvers, *(r.end for r in s.returns),
                 *(w.ep for w in s.waits)}
        return e if e is not None and e not in known and ctx.owns(e) and not ctx.owns(e.dual) else None

    def closing(self, s: SandboxState) -> bool:
        """A release that refuses new commands: by ``dispose`` or the owner gone, under way or given up; or the runtime
        disposed (Part I §5 ``disposed``)."""
        r = s.runtime
        return r.status == "disposed" and r.cause != "lost" or s.release is not None and s.release.reason != "lifetime"

    def form(self, s: SandboxState, job: Job, role: str) -> str | dict | None:
        """Why the call is refused from its form, its end's role and the committed state (H1–H6), or None. Asked when
        it is read, and again before its intent."""
        req, op = job.req, job.req["op"]
        if op in MANAGE and role != "manage":
            return "not_permitted"
        if extra := sorted(set(req) - {"op"} - FIELDS.get(op, set())):
            return P.why("bad_request", field=extra[0])
        if op not in ANY_POLICY and s.setup not in ("unchecked", "ok"):
            return P.why("unsupported_policy", policy=s.setup)
        if op == "bind":
            return "standalone" if s.mode == "standalone" else "not_bindable" if s.ws or s.binding else None
        if op == "dispose":
            if type(req.get("discard", False)) is not bool:
                return P.why("bad_request", field="discard")
            return "disposed" if s.release is not None and s.release.phase == "given_up" else None
        if op in RUNS:
            run = req.get("run")
            if not (isinstance(run, str) and RUN_ID.match(run)):
                return P.why("bad_request", field="run")
            c = s.commands.get(run)
            return "unknown_run" if c is None or role != "manage" and c.via != job.via else None
        if op in COMMANDS:
            return self.command_form(s, job)
        if op == "suspend" and self.closing(s):
            return "disposed"
        return None

    def command_form(self, s: SandboxState, job: Job) -> str | dict | None:
        req, op = job.req, job.req["op"]
        argv, cwd, timeout, env = req.get("argv"), req.get("cwd"), req.get("timeout_s"), req.get("env")
        if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a and "\0" not in a for a in argv)):
            return P.why("bad_request", field="argv")
        if not isinstance(cwd, str | None) or isinstance(cwd, str) and "\0" in cwd:
            return P.why("bad_request", field="cwd")
        if s.mode == "standalone" and cwd and (cwd.startswith("/") or ".." in cwd.split("/")):
            return P.why("bad_request", field="cwd")           # standalone: relative to the runtime's work directory
        if timeout is not None and (type(timeout) not in (int, float) or not timeout > 0):
            return P.why("bad_request", field="timeout_s")
        if env is not None and (not isinstance(env, dict) or not all(isinstance(k, str) and ENV_NAME.match(k)
                                                                     and isinstance(v, str) and "\0" not in v
                                                                     for k, v in env.items()) or "ENTELIA_CALL" in env):
            return P.why("bad_request", field="env")
        limit = s.effective.get("command_s" if op == "run" else "background_s")
        if timeout is not None and limit is not None and timeout > limit:
            return P.why("limit", name="timeout_s", max=limit)
        if env and len(json.dumps(env).encode()) > ENV_BYTES:
            return P.why("limit", name="env", max=ENV_BYTES)
        if s.mode != "standalone" and s.ws is None:
            return "unbound"                    # also while a ``bind`` is unanswered
        if s.mode == "standalone" and s.runtime.status == "disposed" and s.runtime.cause == "lost":
            return P.why("runtime_lost", generation=s.runtime.generation)
        if self.closing(s):
            return "disposed"
        return None

    def attaches(self, s: SandboxState, op: str) -> bool:
        """Whether the call needs an attachment before its intent: an attached command (a ``poll`` never does)."""
        return s.mode != "standalone" and op in COMMANDS

    # ---- what arrives (handlers H1–H14) --------------------------------------------------------------------------

    def waiting(self, s: SandboxState) -> list:
        return [*super().waiting(s), *(a.job for a in s.attaching if a.answer is None and not a.refused)]

    def needs(self, s: SandboxState) -> set:
        live = [a for a in s.attaching if not a.refused]
        return super().needs(s) | {s.ws, s.spawn, s.binding} | {a.job.via for a in live} \
            | mentioned([a.job.req for a in live]) | {r.end for r in s.returns} \
            | {c.via for c in s.commands.values() if c.status != "synced"} \
            | ({j.via for j in s.release.jobs} if s.release is not None else set())

    def asked(self, ctx: HandlerContext[SandboxState], job: Job) -> None:
        s, op = ctx.state, job.req["op"]
        if job.via in s.resolvers:
            return super().asked(ctx, job)          # H7: a resolver may do what it was given, and nothing else
        role = self.role(s, job.via)
        given = self.given_end(ctx, job) if op == "bind" else None

        def refuse(why: str | dict) -> None:
            if given is not None:                   # H5: the end goes back to the requester that sent it (B6)
                s.returns.append(Return(given, job.via))
            self.answer_later(ctx, job, P.refused(why))
        if role is None:
            return refuse("no_scope")               # H6: a duplicate made by anyone else carries no role
        if type(job.key) is int and job.key < s.low.get(job.via, 0):
            return refuse("released")               # H8
        if self.entry(s, job) is not None:          # H8: a repeat, answered from the record
            if given is not None:
                s.returns.append(Return(given, job.via))
            s.work.append(job)
            return
        if op in EFFECT_OPS:
            s.work.append(job)                      # H7: the settlement operations, through the call's own end
            return
        if why := self.form(s, job, role):
            return refuse(why)                      # H1–H6
        if op == "bind":
            if given is None:
                return refuse("not_bindable")       # the end named was not transferred with the call
            s.binding = given                       # H4
            s.attaching.append(Attaching(job))
        elif self.attaches(s, op):
            s.attaching.append(Attaching(job))      # H1
        else:
            s.work.append(job)                      # H1 (standalone), H2, H3

    def answered(self, ctx: HandlerContext[SandboxState], key: int, call: Pending, out: dict) -> None:
        """H10, H11: the answer to our ``attach``, checked against what was asked."""
        s = ctx.state
        got = out["ok"] if P.outcome(out) == "ok" else None
        why = self.unusable(s, got) if got is not None else refusal_name(out)
        if call.purpose == "release":               # the release's write-back (H10, H11)
            rel = s.release
            if rel is None or rel.asked != key:
                return                              # late: that release has moved on
            rel.asked = None
            if got is not None and why is None:
                rel.attachment = got["attachment"]
            else:
                rel.attach_failed += 1
                rel.attempts += 1
                rel.next_ms = timing.clock() + self.release_wait(s, rel.attempts)
            return
        a = next(a for a in s.attaching if a.asked == key)
        if a.refused:                               # answered late: its call was refused meanwhile
            s.attaching.remove(a)
            return
        if got is not None and why is None:
            a.answer = got                          # H10: the checked attachment; ``ws`` is not touched here
            s.work.append(a.job)
            return
        s.attaching.remove(a)                       # H11
        if a.job.req["op"] == "bind":
            self.answer_later(ctx, a.job, P.refused("not_attachable", cause=why))
            if s.binding is not None:
                s.returns.append(Return(s.binding, a.job.via))
            s.binding = None
        else:
            self.answer_later(ctx, a.job, P.refused(P.why("not_attachable", cause=why) if got is not None else "attach_failed"))

    def unusable(self, s: SandboxState, got: Any) -> str | None:
        """Why an ``ok`` attachment cannot be used (attachment.md "Holder"): kind not asked, mode not ours, connection
        not the one asked; else None."""
        att = got.get("attachment") if isinstance(got, dict) else None
        if not isinstance(att, dict) or not isinstance(att.get("resource"), str) or not isinstance(att.get("scope"), dict) \
                or not isinstance(att["scope"].get("prefix"), str):
            return "form"
        if att.get("kind") not in KINDS:
            return "kind"
        if att["scope"].get("mode") != s.mode:
            return "mode"
        return "connection" if att.get("connection") != s.connection else None

    # ---- the state check -----------------------------------------------------------------------------------------

    def check(self, before: SandboxState | None, after: SandboxState) -> bool:
        t = after.timed
        ok = super().check(before, after) and after.policy.data in (None, "kept", "disposable") \
            and all(v is None or type(v) is int and v > 0 for v in (t.idle_ms, t.lifetime_ms, t.release_retry_ms))
        if before is None or not ok:
            return ok
        r0, r1, rel0 = before.runtime, after.runtime, before.release
        return (before.step != ENDED_ or after.step == ENDED_) and before.effect_deadline_ms == after.effect_deadline_ms \
            and before.timed == after.timed and before.policy == after.policy \
            and (r0.status != "disposed" or r1.status == "disposed") \
            and (rel0 is None or rel0.phase != "given_up" or after.release == rel0)

    # ---- CHECK -------------------------------------------------------------------------------------------------

    @state(CHECK)
    def checking(self, ctx: TransitionContext[SandboxState]) -> None:
        """``CHECK``: whether the driver's published capabilities can ever enforce the committed choices (C0).
        Waits for: the first activation. Sends: nothing; the backend's ``describe()``. Next: ``SERVE``."""
        self.upkeep(ctx)
        self.check_setup(ctx.state)
        ctx.enter(SERVE)                            # C0

    def check_setup(self, s: SandboxState) -> None:
        """C0: whether the driver's published capabilities can ever enforce the committed choices and the timed
        settings, and the runtime's identity. A Worker whose installation gives less serves nothing (``NotHere``)."""
        rt = resolve(s.driver)                      # Unresolvable: not served here
        d, policy = rt.describe(), {name: getattr(s.policy, name) for name in POLICY}
        timed = {name: getattr(s.timed, name) for name in TIMED}
        why = unenforceable(d, policy, s.mode, s.connection, timed, s.policy.data)
        if why is None:
            rt.installed()
        s.capabilities, s.effective, s.setup = d, effective(d, policy), why or "ok"
        seed = json.dumps([runtime.executor() or "local", P.ref(s.handover) if s.handover else None], sort_keys=True)
        s.runtime.id = s.runtime.id or "sbx-" + hashlib.sha256(seed.encode()).hexdigest()[:20]

    # ---- SERVE: accept and record; answer local and settlement calls ---------------------------------------------

    @state(SERVE)
    def serving(self, ctx: TransitionContext[SandboxState]):
        """Accept each call in ``work`` once, one commit per call: a local or settlement call is answered here; a
        command, ``cancel``, ``suspend`` and ``dispose`` are recorded (their intent) for the state that does their work.
        Waits for: calls, answers owed, a Wait's ``woke``, a returned end. Sends: replies of local calls, refusals.
        Next: ``RECOVER`` when a lost activation left work half done; what ``select_own`` names; else rests (no hint)."""
        s = ctx.state
        if self.lost_intents(s):            # (a) a lost activation's local intent or started command
            return ctx.enter(RECOVER)
        self.upkeep(ctx)                    # (b)
        self.keep_what_came(ctx)
        fresh = bool(s.work)                # this activation brought calls: background ends are noticed in it too
        while (job := self.next_call(s)) is not None:      # (c) one commit per call
            s.work.remove(job)
            self.serve_call(ctx, job)
            ctx.commit()
        self.upkeep(ctx)                    # (d)
        if (then := self.select_own(ctx, fresh)) is not None:
            return ctx.enter(then)

    def select_own(self, ctx: TransitionContext[SandboxState], fresh: bool = False) -> str | None:
        """``SERVE`` (d), a pure lookup, in order (Part II §5): ``ATTACH``, ``RELEASE``, ``REMOVE``, ``CANCEL``,
        ``SUSPEND``, ``OBSERVE``, ``SYNC``, ``ALLOCATE``, ``EXECUTE``, ``ENDING``, ``ADOPT``, ``WAKE``."""
        now = timing.clock()
        for name, wanted in ((ATTACH, self.attach_wanted), (RELEASE, self.release_wanted), (REMOVE, self.remove_wanted),
                             (CANCEL, self.cancel_wanted), (SUSPEND, self.suspend_wanted)):
            if wanted(ctx, now):
                return name
        if self.observe_wanted(ctx.state, now, fresh):
            return OBSERVE
        for name, wanted in ((SYNC, self.sync_wanted), (ALLOCATE, self.allocate_wanted), (EXECUTE, self.execute_wanted)):
            if wanted(ctx, now):
                return name
        if self.unreachable(ctx):
            return ENDING
        if self.adopt_wanted(ctx):
            return ADOPT
        return WAKE if self.wake_wanted(ctx, now) else None

    def serve_call(self, ctx: TransitionContext[SandboxState], job: Job) -> None:
        """C3: a repeat from the record; a local call (``describe``, ``status``, ``narrow``, ``bind``, ``poll``, the
        settlement calls) intended and answered; any other accepted: its intent, its ledger identity and the attachment
        it runs with (``Kept.given``), plus its command record, or its place in the release. Nothing is invoked here."""
        if self.repeated(ctx, job):
            return
        if job.req["op"] in self.LOCAL:
            return self.serve_once(ctx, job, True)
        s = ctx.state
        why = self.unfit(s, job) or ("unresolved_effects" if self.over_bound(s, job) else None)
        if why:
            return self.reply(ctx, job, P.refused(why))
        self.reachable(s, job)
        runtime.activation_live()
        k = Kept(job, made=list(runtime.current_commit()))
        with effects.reported():            # a ledger that cannot be used: no intent, no answer
            call = self.ledger_call(s, k)
            call.unfenced()
        s.ledger_id, k.call_id, k.given = call.ledger_id, call.call_id, self.prepare(s, job)
        s.record.append(k)
        op, now = job.req["op"], timing.clock()
        if op in COMMANDS:
            timeout = job.req.get("timeout_s") or s.effective["command_s" if op == "run" else "background_s"]
            s.commands[run_id(job)] = Command(job.via, job.key, k.call_id, op, s.runtime.generation, "accepted", now,
                                              int(-(-timeout // 1)), reply_to=job if op == "run" else None,
                                              attachment=(k.given or {}).get("attachment"))
            s.runtime.unsynced = []         # a lifetime release that could not write back is tried after this one
        elif op == "dispose":
            rel = s.release = s.release or Release("dispose")
            rel.reason = "dispose"          # joined: a lifetime release now refuses commands too
            rel.jobs.append(job)
            rel.discard = rel.discard or job.req.get("discard") is True

    def serve_once(self, ctx: TransitionContext[SandboxState], job: Job, local: bool) -> None:
        """A local operation of its own is re-checked too (C3): the policy may have been found unenforceable since it
        was read; a ``bind`` refused here gives its end back."""
        s = ctx.state
        if local and job.req["op"] in ("narrow", "bind") and s.setup != "ok":
            if job.req["op"] == "bind":
                s.attaching = [a for a in s.attaching if a.job != job]
                if s.binding is not None:
                    s.returns.append(Return(s.binding, job.via))
                s.binding = None
                self.send_answers(ctx)
            return self.reply(ctx, job, P.refused("unsupported_policy", policy=s.setup))
        super().serve_once(ctx, job, local)

    def unfit(self, s: SandboxState, job: Job) -> str | dict | None:
        """Re-checked before the intent (C3): the state may have changed since the call was read."""
        op = job.req["op"]
        role = self.role(s, job.via)
        if role is None:
            return "no_scope"
        if op != "dispose" and s.setup != "ok":
            return P.why("unsupported_policy", policy=s.setup)
        if why := self.form(s, job, role):
            return why
        if op in COMMANDS:
            if s.mode != "standalone" and self.where(s, job) is None:
                prefix = self.attachment(s, job)["scope"]["prefix"]
                return P.why("out_of_scope", prefix=prefix)
            starts = sum(c.kind == "start" and c.status in ("accepted", "started", "running") for c in s.commands.values())
            if op == "start" and starts >= int(s.effective["parallel"]):
                return P.why("too_many_runs", max=s.effective["parallel"])
        if op == "suspend":
            if not s.capabilities.get("suspend"):
                return "unsupported"
            if busy := [r for r, c in s.commands.items() if c.status == "running"]:
                return P.why("busy", runs=len(busy))
        return None

    def reachable(self, s: SandboxState, job: Job) -> None:
        resolve(s.driver).installed()               # NotHere: never an intent this Worker cannot invoke

    def attachment(self, s: SandboxState, job: Job) -> dict:
        a = next(a for a in s.attaching if a.job == job and a.answer is not None)
        return a.answer["attachment"]

    def where(self, s: SandboxState, job: Job, att: dict | None = None) -> str | None:
        """The command's directory, relative to the runtime's work directory; None if outside the attached prefix."""
        cwd = job.req.get("cwd") or None            # "" is no directory given
        if s.mode == "standalone":
            return (cwd or "").strip("/")
        prefix = (att or self.attachment(s, job))["scope"]["prefix"]
        if cwd is None:
            return ""
        norm = S.norm(cwd)
        if norm is None or not S.within(norm, prefix):
            return None
        return norm[len(prefix.rstrip("/")):].strip("/")

    def prepare(self, s: SandboxState, job: Job) -> dict:
        """What the intent (C3) also holds: the attachment the call runs with (``Kept.given``)."""
        a = next((a for a in s.attaching if a.job == job and a.answer is not None), None)
        if a is None:
            return {}
        s.attaching.remove(a)
        return a.answer

    def local(self, ctx: TransitionContext[SandboxState], job: Job) -> dict:
        s, op = ctx.state, job.req["op"]
        if op == "status":
            return P.ok(self.status(s, self.role(s, job.via) == "manage", job.via))
        if op == "poll":
            return self.polled(s, job)
        if op == "narrow":
            if len(s.ends) >= ENDS_MAX:
                return P.refused("limit", name="ends", max=ENDS_MAX)
            mine = ctx.duplicate(job.via)
            s.ends[mine] = "execute"
            return P.ok({"ep": P.ref(mine.dual)})
        a = next(a for a in s.attaching if a.job == job)    # ``bind``: its attachment read and checked (H10)
        s.attaching.remove(a)
        s.ws, s.binding = s.binding, None
        return P.ok({})

    def status(self, s: SandboxState, mine: bool, via: Endpoint) -> dict:
        """The two published lifecycles (Part I §8): the runtime's, with a release under way, and each command's."""
        r, rel = s.runtime, s.release
        out = {"status": r.status, "generation": r.generation, **({"backend_id": r.backend_id} if r.backend_id else {})}
        if rel is not None:
            out["release"] = {"reason": rel.reason, "phase": rel.phase, "attempts": rel.attempts,
                              "processes": rel.processes, "home": rel.home}
        if r.unsynced:
            out["unsynced"] = r.unsynced
        if r.data:
            out["data"] = r.data
        return {"mode": s.mode, "runtime": out,
                "commands": [{"run": run, "status": c.status, **({"end": c.end} if c.end else {})}
                             for run, c in s.commands.items() if mine or c.via == via]}

    def polled(self, s: SandboxState, job: Job) -> dict:
        """``poll`` (change 5): the run's committed record and nothing else; never the backend, never a write-back.
        ``running`` until the Sandbox has noticed its end and synced it; then its recorded result, every time."""
        c = s.commands[job.req["run"]]
        if c.status != "synced":
            return P.ok({"status": "running"})
        if c.end in ("lost", "unknown") or c.result is None:
            return P.ok({"status": "lost"})
        return P.ok({**c.result, "runtime": c.found})

    # ---- the backend operation of an intent, through ``ToolService.invoke_once`` ---------------------------------

    def invoke(self, s: SandboxState, job: Job) -> dict:
        op = job.req["op"]
        if op == "cancel":
            return self.cancel_run(s, job)
        if op == "suspend":
            return self.suspend(s)
        return self.run_command(s, job)

    def run_command(self, s: SandboxState, job: Job) -> dict:
        """``EXECUTE``'s backend calls: attached, the storage's changes pulled into the copy; then the command, with no
        write-back (``SYNC`` does that). ``Rejected`` for what refuses it before it runs."""
        rt, r, op = resolve(s.driver), s.runtime, job.req["op"]
        k = self.entry(s, job)
        assert k is not None and r.backend_id is not None  # invoked for its record, on a ready runtime
        att = (k.given or {}).get("attachment")
        rel = self.where(s, job, att)
        assert rel is not None  # refused ``out_of_scope`` before the intent otherwise
        timeout = s.commands[run_id(job)].timeout_s
        env = job.req.get("env") or {}
        try:
            pulled = rt.refresh(r.backend_id, att, s.effective) if att is not None and s.connection == "copy" else None
            if op == "start":
                rt.launch(r.backend_id, run_id(job), job.req["argv"], rel, env, timeout, s.effective)
                return P.ok({})
            out = rt.exec(r.backend_id, job.req["argv"], rel, env, timeout, s.effective)
        except NotAttachable as e:                  # refused before anything ran
            raise Rejected("not_attachable", cause=e.why) from None
        return P.ok({**out, "pulled": pulled})

    def cancel_run(self, s: SandboxState, job: Job) -> dict:
        run, r = job.req["run"], s.runtime
        c = s.commands[run]
        if c.status != "running" or r.backend_id is None or c.generation != r.generation:
            return P.ok({"cancelled": False})
        try:
            stopped = resolve(s.driver).cancel(r.backend_id, run)
        except (Gone, UnknownRun):
            return P.ok({"cancelled": False})
        if stopped:
            c.seen_ms = 0                           # ``OBSERVE`` reads its end
        return P.ok({"cancelled": bool(stopped)})

    def suspend(self, s: SandboxState) -> dict:
        r = s.runtime
        if r.backend_id is not None and r.status == "ready":
            try:
                resolve(s.driver).suspend(r.backend_id)
            except Unsupported:
                raise Rejected("unsupported") from None
            except Gone:
                pass                                # nothing there runs: the next command finds it gone
            r.status = "suspended"
        return P.ok({"status": "suspended"})

    # ---- RECOVER, ADOPT ----------------------------------------------------------------------------------------------

    def lost_intents(self, s: SandboxState) -> list[Kept]:
        """What a lost activation left half done (change 2): a local operation's intent, and a command it had started.
        An accepted command, a ``cancel``, a ``suspend`` and a ``dispose`` are not lost: their states do them."""
        started = {c.call_id for c in s.commands.values() if c.status == "started"}
        return [k for k in s.record if k.st is St.INTENT and (k.job.req["op"] in self.LOCAL or k.call_id in started)]

    @state(RECOVER)
    def recovering(self, ctx: TransitionContext[SandboxState]):
        """Close each intent a lost activation left (C2). Waits for: nothing. Sends: a local operation's answer; for a
        started command, ``uncertain {call_id}``. Next: ``SERVE``."""
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        lost = self.lost_intents(ctx.state)
        for k in lost:                      # one commit per intent; the last holds the step
            self.recover(ctx, k)
            if k is not lost[-1]:
                ctx.commit()
        ctx.enter(SERVE)

    def recover(self, ctx: TransitionContext[SandboxState], k: Kept) -> None:
        """C2: a started command may be running: ``uncertain``, and it is ``finished`` with ``end: unknown`` (its changes
        stay in the copy, for the next write-back)."""
        super().recover(ctx, k)
        for c in ctx.state.commands.values():
            if c.call_id == k.call_id and c.status == "started":
                c.status, c.end = "finished", "unknown"

    @state(ADOPT)
    def adopting(self, ctx: TransitionContext[SandboxState]):
        """Adopt the operator's ledger resolutions for orphans, and keep the Wait for the next look (timing.md
        Pattern B). Waits for: ``adopt_next``. Sends: nothing to a caller; spawns a ``std.wait``, or gives a tracked
        one's end back. Next: ``SERVE``."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        if self.adopt_due(ctx, now):        # an unusable ledger: NotHere, nothing committed; another activation looks
            self.adopt_found(ctx)
            s.adopt_next = now + s.adopt_ms
        self.keep_waits(ctx, ADOPTION, *self.adopt_plan(ctx, now), now)
        ctx.enter(SERVE)

    def keep_waits(self, ctx: TransitionContext[SandboxState], duty: str, until: int | None, back: list, earlier, now: int) -> None:
        """The Waits of one duty as planned: those not needed given back (one back with its ``woke`` only dropped),
        one spawned for ``until``, recorded in the same commit (timing.md B2)."""
        s = ctx.state
        for w in back:
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            self.untrack(s, w)
        if until is not None:
            wid = self.next_wait_id(s, duty)
            self.track(s, wid, ctx.spawn("std.wait", timing.wait_init(until, wid)), until, now)
        if earlier is not None:             # B3: the newest tracked Wait moved to an earlier due, no new Wait
            self.retime(ctx, *earlier)

    # ---- WAKE: one Wait for the earliest due -------------------------------------------------------------------

    def command_due(self, c: Command) -> int:
        """A background command's due: its time limit plus ``GRACE_MS`` (its waiter has ended it by then); one read
        running after that is read again ``OBSERVE_AGAIN_MS`` later."""
        due = c.started_ms + c.timeout_s * 1000 + GRACE_MS
        return due if c.seen_ms < due else c.seen_ms + OBSERVE_AGAIN_MS

    def idle_due(self, s: SandboxState) -> int | None:
        r = s.runtime
        if s.timed.idle_ms is None or r.status != "ready" or s.release is not None or self.busy(s):
            return None
        return r.active_ms + s.timed.idle_ms

    def lifetime_due(self, s: SandboxState) -> int | None:
        r = s.runtime
        if s.timed.lifetime_ms is None or r.status not in ("ready", "suspended") or s.release is not None \
                or r.unsynced or self.busy(s) or self.kept(s) and r.status == "suspended":
            return None
        return r.ready_ms + s.timed.lifetime_ms

    def release_due(self, s: SandboxState) -> int | None:
        rel = s.release
        if rel is None or rel.phase in ("start", "given_up"):
            return None
        if rel.phase == "sync" and rel.attachment is None and rel.asked is not None:
            return None                     # its attach is answered by the Workspace
        return rel.next_ms

    def cancel_due(self, ctx: TransitionContext[SandboxState]) -> int | None:
        s = ctx.state
        return s.cancel_next_ms if 0 < s.cancel_attempts < CANCEL_TRIES and self.returned_runs(ctx) else None

    def due_times(self, ctx: TransitionContext[SandboxState]) -> list[int | None]:
        """The dues of the timed duties (Part II §7), each listed while it exists (change 11)."""
        s = ctx.state
        return [self.idle_due(s), self.lifetime_due(s), self.release_due(s), self.cancel_due(ctx),
                *(self.command_due(c) for c in s.commands.values() if c.status == "running")]

    def wake_wanted(self, ctx: TransitionContext[SandboxState], now: int) -> bool:
        return self.wait_plan(ctx, DUE, self.due_times(ctx), now) != timing.NOTHING

    @state(WAKE)
    def waking(self, ctx: TransitionContext[SandboxState]) -> None:
        """Keep the Waits (C15): one spawned for the earliest due not covered, and those no due needs given back.
        Waits for: nothing. Sends: a ``std.wait`` spawned; a Wait's end given back. Next: ``SERVE``."""
        now = timing.clock()
        self.upkeep(ctx)
        self.keep_waits(ctx, DUE, *self.wait_plan(ctx, DUE, self.due_times(ctx), now), now)
        ctx.enter(SERVE)

    def after_phase(self, ctx: TransitionContext[SandboxState]) -> str:
        """After a commit of a release phase, only ``WAKE`` (a Wait for the next phase's due), then rest."""
        return WAKE if self.wake_wanted(ctx, timing.clock()) else SERVE

    # ---- ATTACH ------------------------------------------------------------------------------------------------

    def came_back(self, ctx: TransitionContext[SandboxState], a: Attaching) -> bool:
        """Its ``attach`` went through ``ws`` or ``binding``, and that channel came back unanswered."""
        call = ctx.state.calls.get(a.asked) if a.asked is not None else None
        return a.answer is None and not a.refused and call is not None and ctx.owns(call.to.dual) \
            and not ctx.view.unread(call.to.dual)

    def release_attach(self, s: SandboxState, now: int) -> bool:
        rel = s.release
        return rel is not None and rel.phase == "sync" and rel.attachment is None and rel.asked is None \
            and rel.attempts < RELEASE_TRIES and rel.next_ms <= now and s.ws is not None

    def attach_wanted(self, ctx: TransitionContext[SandboxState], now: int) -> bool:
        return any(a.asked is None or self.came_back(ctx, a) for a in ctx.state.attaching) \
            or self.release_attach(ctx.state, now)

    @state(ATTACH)
    def attaching_(self, ctx: TransitionContext[SandboxState]) -> None:
        """``ATTACH`` (C5): an ``attach`` for each call that waits for one, and for a release about to write back (S2),
        all sent together; a call whose ``attach`` channel came back unanswered is refused. Next: ``SERVE``."""
        s = ctx.state
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        for a in [a for a in s.attaching if self.came_back(ctx, a)]:
            a.refused = True                        # the call stays outstanding: it is never dropped unanswered
            if a.job.req["op"] == "bind":
                self.reply(ctx, a.job, P.refused("not_attachable", cause="closed"))
                s.binding = None                    # held by the outstanding call, never ``ws``
            else:
                self.reply(ctx, a.job, P.refused("attach_failed"))
        ask = {"op": "attach", "mode": s.mode, "connection": s.connection, "kinds": list(KINDS)}
        for a in [a for a in s.attaching if a.asked is None]:
            to = s.binding if a.job.req["op"] == "bind" else s.ws
            assert to is not None  # an attached call is taken only with ``ws``, a ``bind`` only with ``binding``
            a.asked = self.call(ctx, to, ask, "attach")
        if self.release_attach(s, timing.clock()):
            assert s.release is not None and s.ws is not None  # ``release_attach``
            s.release.asked = self.call(ctx, s.ws, ask, "release")
        ctx.enter(SERVE)

    # ---- ALLOCATE ----------------------------------------------------------------------------------------------

    def waiting_commands(self, s: SandboxState) -> list[tuple[str, Command]]:
        return [(run, c) for run, c in s.commands.items() if c.status == "accepted"]

    def allocate_wanted(self, ctx: TransitionContext[SandboxState], now: int) -> bool:
        s = ctx.state
        return bool(self.waiting_commands(s)) and s.runtime.status not in ("ready", "disposed") and s.release is None

    @state(ALLOCATE)
    def allocating(self, ctx: TransitionContext[SandboxState]) -> None:
        """Make, resume or find the runtime (C6a, C6b; change 3). ``allocating`` found at the start: a lost or failed
        activation's, so ``lookup`` decides first; a second runtime is never made. Next: ``SERVE``."""
        s = ctx.state
        if not self.allocate_wanted(ctx, timing.clock()):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        r, attached, rt = s.runtime, s.mode != "standalone", resolve(s.driver)
        had = r.backend_id is not None
        if r.status == "allocating":
            try:
                there = rt.lookup(r.id)
            except runtime.NotHere:
                raise
            except Exception:                       # the backend cannot tell now: nothing ran, no second runtime
                return self.allocation_refused(ctx, "runtime_unknown")
            if there is None and had and not attached:
                return self.runtime_lost(ctx)
            before = "unallocated"
        else:
            before, r.status = r.status, "allocating"
            ctx.commit()                            # C6a
        run, c = self.waiting_commands(s)[0]
        k = self.command_entry(s, c)
        att = (k.given or {}).get("attachment") if k is not None else None
        try:
            got = rt.ensure(r.id, r.generation + 1 if had else r.generation, att, s.effective, attached or not had)
        except runtime.NotHere:
            raise
        except NotAttachable as e:                  # before anything was made (a partial home counts as absent)
            r.status = before
            return self.allocation_refused(ctx, P.why("not_attachable", cause=e.why))
        except Exception as e:                      # its outcome is unknown: looked up next time
            log.warning("sandbox: ensure: %s: %s", type(e).__name__, str(e)[:300])
            return self.allocation_refused(ctx, "runtime_unknown")
        if got is None:                             # standalone, and gone: never made again by the Sandbox
            return self.runtime_lost(ctx)
        now = timing.clock()
        if got["found"] == "created" and had:
            r.generation, r.lost, r.last_lost, found = r.generation + 1, r.lost + 1, Call(c.via, c.key), "recreated"
        elif got["found"] == "created":
            found = "recreated" if r.generation > 0 else "created"   # after a lifetime release: made again
        else:
            found = "resumed" if got["found"] == "resumed" or before == "suspended" else "reused"
        if found != "reused" or not r.ready_ms:
            r.ready_ms = now
        r.backend_id, r.status, r.active_ms = got["backend_id"], "ready", now
        for _, w in self.waiting_commands(s):
            w.found, w.generation = {"generation": r.generation, "found": found}, r.generation
        ctx.enter(SERVE)                            # C6b

    def allocation_refused(self, ctx: TransitionContext[SandboxState], why: str | dict) -> None:
        """The oldest waiting command refused: nothing ran."""
        s = ctx.state
        run, c = self.waiting_commands(s)[0]
        self.drop_command(ctx, run, c, P.refused(why))
        ctx.enter(SERVE)

    def runtime_lost(self, ctx: TransitionContext[SandboxState]) -> None:
        """A standalone runtime found gone: ``disposed (lost)``, never made again; every waiting command refused."""
        s, r = ctx.state, ctx.state.runtime
        r.status, r.cause = "disposed", "lost"
        for run, c in self.waiting_commands(s):
            self.drop_command(ctx, run, c, P.refused("runtime_lost", generation=r.generation))
        ctx.enter(SERVE)

    def drop_command(self, ctx: TransitionContext[SandboxState], run: str, c: Command, out: dict) -> None:
        k = self.command_entry(ctx.state, c)
        del ctx.state.commands[run]
        if k is not None and k.st is St.INTENT:
            self.settle(ctx, k, out)

    def command_entry(self, s: SandboxState, c: Command) -> Kept | None:
        return next((k for k in s.record if (k.job.via, k.job.key) == (c.via, c.key)), None)

    # ---- EXECUTE -----------------------------------------------------------------------------------------------

    def execute_wanted(self, ctx: TransitionContext[SandboxState], now: int) -> bool:
        s = ctx.state
        return bool(self.waiting_commands(s)) and s.runtime.status == "ready" \
            and (s.release is None or s.release.phase == "start")

    @state(EXECUTE)
    def executing(self, ctx: TransitionContext[SandboxState]) -> None:
        """Start the oldest accepted command (change 4): C7a ``started``; the ledger reservation; attached, the pull;
        the command. C7b: a ``run`` ``finished`` with its result (``synced`` and answered when nothing is to be written
        back); a ``start`` ``running`` and answered. Next: ``SERVE``."""
        s = ctx.state
        if not self.execute_wanted(ctx, timing.clock()):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        r, rt = s.runtime, resolve(s.driver)
        run, c = self.waiting_commands(s)[0]
        k = self.command_entry(s, c)
        assert k is not None  # an accepted command has its intent
        try:
            there = rt.lookup(r.id)
        except runtime.NotHere:
            raise
        except Exception:                           # nothing ran: whether the runtime is there cannot be told now
            self.drop_command(ctx, run, c, P.refused("runtime_unknown"))
            return ctx.enter(SERVE)
        if there != r.backend_id:                   # gone since: made again (attached), or lost (standalone)
            if s.mode == "standalone":
                return self.runtime_lost(ctx)
            r.status = "unallocated"
            return ctx.enter(SERVE)
        c.status, c.found = "started", c.found or {"generation": r.generation, "found": "reused"}
        c.generation = r.generation
        ctx.commit()                                # C7a
        out = self.invoke_once(ctx, k)
        now = timing.clock()
        if P.outcome(out) == "refused":             # refused before anything ran
            self.drop_command(ctx, run, c, out)
        elif P.outcome(out) == "uncertain":
            c.status, c.end = "finished", "unknown"
            self.settle(ctx, k, out)
        elif c.kind == "start":
            c.status, c.started_ms, c.seen_ms = "running", now, 0
            self.settle(ctx, k, P.ok({"run": run, "runtime": c.found}))
        else:
            got = out["ok"]
            c.status, c.end = "finished", "exited"
            c.result = {"status": "exited", **{f: got[f] for f in ("exit", "timed_out", "stdout", "stderr")},
                        "changes": self.pulled(got.get("pulled"))}
            if not self.writes_back(s, k):
                self.synced(ctx, c, k, None)
        ctx.enter(SERVE)                            # C7b

    @staticmethod
    def pulled(p: dict | None) -> dict | None:
        """What the pull before a command did, kept until its write-back."""
        return None if p is None else {"pulled": p["pulled"], "conflicts": p["conflicts"], "complete": p["complete"]}

    def writes_back(self, s: SandboxState, k: Kept | None) -> bool:
        att = (k.given or {}).get("attachment") if k is not None else None
        return att is not None and s.mode == "rw" and s.connection == "copy"

    # ---- OBSERVE -----------------------------------------------------------------------------------------------

    def observe_wanted(self, s: SandboxState, now: int, fresh: bool = False) -> bool:
        """A running command not read since it started or was cancelled, or past its due; any running command in an
        activation that brought calls (Part I §8: noticed at any activation, and at its own due)."""
        return any(c.status == "running" and (fresh or c.seen_ms == 0 or self.command_due(c) <= now)
                   for c in s.commands.values())

    @state(OBSERVE)
    def observing(self, ctx: TransitionContext[SandboxState]) -> None:
        """Notice which background commands have ended (change 5): every running command read once (``poll``, a
        read), C8 all together. No write-back, no reply. Next: ``SERVE``."""
        s, r = ctx.state, ctx.state.runtime
        self.upkeep(ctx)
        running = [(run, c) for run, c in s.commands.items() if c.status == "running"]
        rt = resolve(s.driver) if running else None
        now = timing.clock()
        for run, c in running:
            c.seen_ms = now
            if r.backend_id is None or c.generation != r.generation:
                got = {"status": "lost"}
            else:
                assert rt is not None
                try:
                    got = rt.poll(r.backend_id, run)
                except runtime.NotHere:
                    raise
                except (Gone, UnknownRun):          # the runtime it ran on is gone: its effects are unknown
                    got = {"status": "lost"}
                except Exception as e:  # noqa: BLE001 — read again at its due or the next activation
                    log.warning("sandbox: poll %s: %s: %s", run, type(e).__name__, str(e)[:300])
                    continue
            if got["status"] == "lost":
                c.status, c.end, c.result = "synced", "lost", {"status": "lost"}
            elif got["status"] in ("exited", "cancelled"):
                c.status, c.end = "finished", got["status"]
                c.result = {"status": got["status"], **{f: got.get(f) for f in ("exit", "timed_out")},
                            "stdout": got.get("stdout") or empty(), "stderr": got.get("stderr") or empty(), "changes": None}
        ctx.enter(SERVE)                            # C8

    # ---- SYNC --------------------------------------------------------------------------------------------------

    def finished(self, s: SandboxState) -> list[Command]:
        return [c for c in s.commands.values() if c.status == "finished"]

    def release_sync(self, s: SandboxState, now: int) -> bool:
        """The release writes back: with its attachment; or with none after its attach was refused every time."""
        rel = s.release
        return rel is not None and rel.phase == "sync" and rel.next_ms <= now \
            and (rel.attachment is not None or rel.asked is None and rel.attempts >= RELEASE_TRIES)

    def sync_wanted(self, ctx: TransitionContext[SandboxState], now: int) -> bool:
        return bool(self.finished(ctx.state)) or self.release_sync(ctx.state, now)

    @state(SYNC)
    def syncing(self, ctx: TransitionContext[SandboxState]) -> None:
        """Write back the copy (change 6): for the oldest finished command, with the attachment committed with its
        intent; or for the release. C9a ``syncing``; C9b ``synced`` with its changes and its answer. Next: ``SERVE``; after
        a release phase, ``WAKE``."""
        s = ctx.state
        self.upkeep(ctx)
        if self.finished(s):
            self.sync_command(ctx, self.finished(s)[0])
            return ctx.enter(SERVE)
        if not self.release_sync(s, timing.clock()):
            return ctx.enter(SERVE)
        self.sync_release(ctx)
        ctx.enter(self.after_phase(ctx))

    def sync_command(self, ctx: TransitionContext[SandboxState], c: Command) -> None:
        s, r = ctx.state, ctx.state.runtime
        k = self.command_entry(s, c)
        result = dict(c.result or {"status": c.end})
        pulled = result.get("changes")
        att = c.attachment or ((k.given or {}).get("attachment") if k is not None else None)
        if c.end == "unknown" or att is None or s.mode != "rw" or s.connection != "copy" or r.backend_id is None:
            return self.synced(ctx, c, k, None)
        begun = c.syncing                           # found at the start: a lost activation's write-back
        if not begun:
            c.syncing = True
            ctx.commit()                            # C9a
        rt = resolve(s.driver)
        pulled = pulled or {"pulled": [], "conflicts": [], "complete": True}
        try:
            got = rt.write_back(r.backend_id, att, c.call_id)
        except runtime.NotHere:
            raise
        except NotWritten as e:                     # nothing written back: the outcome is known, the duty kept
            log.info("sandbox: write-back of %s: %s", c.call_id, e)
            got = {"written": [], "deleted": [], "not_deleted": [], "conflicts": [], "complete": False, "pending": True}
        except Exception as e:  # noqa: BLE001 — a write may have landed: unknown, the duty kept in the copy
            log.warning("sandbox: write-back of %s: %s: %s", c.call_id, type(e).__name__, str(e)[:300])
            got = None
        if got is None:
            changes = {"written": [], "deleted": [], "not_deleted": [], "conflicts": list(pulled["conflicts"]),
                       "pulled": pulled["pulled"], "complete": False, "pending": False}
            return self.synced(ctx, c, k, changes, unknown=True)
        changes = {"written": got["written"], "deleted": got["deleted"], "not_deleted": got["not_deleted"],
                   "conflicts": sorted(set(pulled["conflicts"]) | set(got["conflicts"])), "pulled": pulled["pulled"],
                   "complete": bool(got["complete"] and pulled["complete"] and not begun and not got.get("pending")),
                   "pending": bool(got.get("pending"))}
        self.synced(ctx, c, k, changes)

    def synced(self, ctx: TransitionContext[SandboxState], c: Command, k: Kept | None, changes: dict | None,
               unknown: bool = False) -> None:
        """C9b: ``synced``, its result recorded, and its answer: a ``run``'s reply (``uncertain`` when its write-back's
        outcome is unknown); a ``start``'s result kept beside it, its ledger row left unsettled when unknown."""
        s, r = ctx.state, ctx.state.runtime
        c.status, c.syncing = "synced", False
        if c.result is not None:
            c.result = {**c.result, "changes": changes}
        r.active_ms = timing.clock()
        if c.kind == "start" and c.result is not None and r.backend_id is not None and c.end != "unknown":
            try:
                resolve(s.driver).keep_result(r.backend_id, run_id(Job(c.via, c.key, {})), c.result)
            except Exception as e:  # noqa: BLE001 — the record holds it
                log.info("sandbox: keep_result: %s: %s", type(e).__name__, e)
        if k is None:                       # a ``start`` answered long ago, its entry released: the result says it
            if unknown:
                log.warning("sandbox: the write-back of %s has an unknown outcome; its entry is released", c.call_id)
            return
        if unknown:
            with effects.reported():
                self.ledger_call(s, k).told("uncertain", list(runtime.current_commit()))
        if k.st is St.INTENT:                       # a ``run``: answered now
            assert c.result is not None  # a run is finished with its result
            out = P.uncertain(k.call_id) if unknown else \
                P.ok({**{f: c.result[f] for f in ("exit", "timed_out", "stdout", "stderr")}, "changes": changes,
                      "runtime": c.found})
            self.settle(ctx, k, out)
        elif unknown:
            k.st = St.UNCERTAIN                     # a ``start``: its effect is unsettled; it holds the Sandbox

    def sync_release(self, ctx: TransitionContext[SandboxState]) -> None:
        s, r = ctx.state, ctx.state.runtime
        rel = s.release
        assert rel is not None and r.backend_id is not None  # ``release_sync``
        if rel.attachment is None:                  # its attach refused every time: nothing could be written back
            return self.unsynced(ctx, [], False)
        try:
            got = resolve(s.driver).write_back(r.backend_id, rel.attachment, rel.call_id)
        except runtime.NotHere:
            raise
        except Exception as e:  # noqa: BLE001 — tried again at its due, as a failed removal
            log.warning("sandbox: release write-back: %s: %s", type(e).__name__, str(e)[:300])
            rel.attempts += 1
            if rel.attempts >= RELEASE_TRIES:
                return self.unsynced(ctx, [], False)
            rel.next_ms = timing.clock() + self.release_wait(s, rel.attempts)
            return
        left = sorted({*got["conflicts"], *got["not_deleted"]}) if got else []
        if left:
            return self.unsynced(ctx, left, bool(got and got["complete"]))
        rel.phase, rel.attempts, rel.next_ms = "remove", 0, timing.clock()

    def unsynced(self, ctx: TransitionContext[SandboxState], paths: list[str], complete: bool) -> None:
        """The copy holds changes the Workspace has changed too (or could not take): with ``discard``, the release goes
        on and names them; ``dispose`` refused ``unsynced``; the owner gone, handed over with the copy kept; a lifetime
        release skipped, reported in ``status``."""
        s = ctx.state
        rel = s.release
        assert rel is not None
        if rel.discard:
            rel.unsynced, rel.phase, rel.attempts, rel.next_ms = paths, "remove", 0, timing.clock()
            return
        if rel.reason == "dispose":
            for j in rel.jobs:
                k = self.entry(s, j)
                if k is not None and k.st is St.INTENT:
                    self.settle(ctx, k, {"refused": {"why": "unsynced", "paths": paths, "complete": complete}})
            s.release = None
        elif rel.reason == "owner_gone":
            rel.unsynced = paths
            self.give_up(ctx, {"processes": None, "home": None, "data": None, "unsynced": paths})
        else:                               # lifetime: tried again after the next command (or, with no path to name,
            if paths:                       # after another lifetime)
                s.runtime.unsynced = paths
            else:
                s.runtime.ready_ms = timing.clock()
            s.release = None

    # ---- CANCEL ------------------------------------------------------------------------------------------------

    def open_through(self, ctx: TransitionContext[SandboxState], e: Endpoint) -> bool:
        s = ctx.state
        return bool(ctx.view.unread(e)) or any(j.via == e for j in [*s.work, *(a.job for a in s.attaching), *(a.job for a in s.answers)]) \
            or any(k.job.via == e and k.st is St.INTENT for k in s.record)

    def returned_runs(self, ctx: TransitionContext[SandboxState]) -> list[str]:
        """The running commands of the returned execution ends with no open call."""
        s = ctx.state
        gone = {e for e in s.ends if ctx.owns(e.dual) and not self.open_through(ctx, e)}
        return [run for run, c in s.commands.items() if c.via in gone and c.status == "running"]

    def intents(self, s: SandboxState, op: str) -> list[Kept]:
        return [k for k in s.record if k.st is St.INTENT and k.job.req["op"] == op]

    def cancel_wanted(self, ctx: TransitionContext[SandboxState], now: int) -> bool:
        s = ctx.state
        return bool(self.intents(s, "cancel")) or s.cancel_attempts < CANCEL_TRIES and s.cancel_next_ms <= now \
            and bool(self.returned_runs(ctx))

    @state(CANCEL)
    def cancelling(self, ctx: TransitionContext[SandboxState]) -> None:
        """Stop background runs (C10; change 7): each ``cancel`` intent through its reservation; the running commands of
        a returned execution end, a failure tried again at ``cancel_next_ms`` (a Wait's due), after three left to their
        own time limit. Next: ``SERVE``."""
        s, r = ctx.state, ctx.state.runtime
        self.upkeep(ctx)
        for k in self.intents(s, "cancel"):
            self.settle(ctx, k, self.invoke_once(ctx, k))
            ctx.commit()
        if not (s.cancel_attempts < CANCEL_TRIES and s.cancel_next_ms <= timing.clock()):
            return ctx.enter(SERVE)
        runs = self.returned_runs(ctx)
        rt = resolve(s.driver) if runs else None
        try:
            for run in runs:
                if rt is not None and r.backend_id is not None:
                    rt.cancel(r.backend_id, run)
                c = s.commands[run]
                c.status, c.end = "finished", "cancelled"
                c.result = {"status": "cancelled", "exit": None, "timed_out": False, "stdout": empty(),
                            "stderr": empty(), "changes": None}
        except runtime.NotHere:
            raise
        except (Gone, UnknownRun):
            pass
        except Exception as e:  # noqa: BLE001 — tried again at its due
            log.warning("sandbox: cancel: %s: %s", type(e).__name__, str(e)[:300])
            s.cancel_attempts += 1
            waits = CANCEL_WAITS[min(s.cancel_attempts, len(CANCEL_WAITS)) - 1]
            s.cancel_next_ms = timing.clock() + RETRY_MS * waits
            return ctx.enter(SERVE)
        s.cancel_attempts, s.cancel_next_ms = 0, 0
        ctx.enter(SERVE)                            # C10

    # ---- SUSPEND -----------------------------------------------------------------------------------------------

    def busy(self, s: SandboxState) -> bool:
        """A command in flight: accepted, started, running or waiting for its write-back."""
        return any(c.status in IN_FLIGHT for c in s.commands.values())

    def kept(self, s: SandboxState) -> bool:
        """A standalone runtime whose data is kept: its lifetime only suspends it."""
        return s.mode == "standalone" and s.policy.data != "disposable"

    def own_suspend(self, s: SandboxState, now: int) -> bool:
        """The idle due, or a kept runtime's lifetime due, passed."""
        idle, life = self.idle_due(s), self.lifetime_due(s)
        return idle is not None and idle <= now \
            or life is not None and life <= now and self.kept(s) and s.runtime.status == "ready"

    def suspend_wanted(self, ctx: TransitionContext[SandboxState], now: int) -> bool:
        s = ctx.state
        if self.busy(s) or s.release is not None and s.release.phase != "start":
            return False
        return bool(self.intents(s, "suspend")) or self.own_suspend(s, now)

    @state(SUSPEND)
    def suspending(self, ctx: TransitionContext[SandboxState]) -> None:
        """Stop the runtime's processes, its files kept (C11; change 8): each ``suspend`` intent through its
        reservation; the idle due, or a kept runtime's lifetime due, the Sandbox's own. A failed own suspend moves its
        due on. Next: ``SERVE``."""
        s, r = ctx.state, ctx.state.runtime
        self.upkeep(ctx)
        for k in self.intents(s, "suspend"):
            self.settle(ctx, k, self.invoke_once(ctx, k))
            ctx.commit()
        now = timing.clock()
        if self.own_suspend(s, now) and r.backend_id is not None:
            idle = self.idle_due(s) is not None and self.idle_due(s) <= now  # type: ignore[operator]
            try:
                resolve(s.driver).suspend(r.backend_id)
                r.status = "suspended"
            except runtime.NotHere:
                raise
            except Gone:
                r.status = "suspended"              # nothing runs there: the next command finds it gone
            except Exception as e:  # noqa: BLE001 — its due moves on
                log.warning("sandbox: suspend: %s: %s", type(e).__name__, str(e)[:300])
                if idle:
                    r.active_ms = now
                else:
                    r.ready_ms = now
        ctx.enter(SERVE)                            # C11

    # ---- RELEASE -----------------------------------------------------------------------------------------------

    def owner_gone(self, ctx: TransitionContext[SandboxState]) -> bool:
        h = ctx.state.handover
        return h is None or not ctx.owns(h) or ctx.owns(h.dual)

    def release_wanted(self, ctx: TransitionContext[SandboxState], now: int) -> bool:
        """A release to start (``dispose`` set by ``SERVE``; the owner gone; the lifetime due, nothing in flight), or one
        in ``wait`` past its due. Never while a command waits to start or to be written back, or a ``cancel`` or
        ``suspend`` intent waits (Part I §7)."""
        s, r, rel = ctx.state, ctx.state.runtime, ctx.state.release
        if any(c.status in ("accepted", "started", "finished") or c.status == "running" and c.seen_ms == 0
               for c in s.commands.values()) or self.intents(s, "cancel") or self.intents(s, "suspend"):
            return False
        if rel is not None:
            return rel.phase == "start" or rel.phase == "wait" and rel.next_ms <= now
        if r.status in ("unallocated", "disposed"):
            return False
        if self.owner_gone(ctx):
            return True
        life = self.lifetime_due(s)
        return life is not None and life <= now and not self.kept(s)

    @state(RELEASE)
    def releasing(self, ctx: TransitionContext[SandboxState]) -> None:
        """Start a release and decide its next phase (C12; change 9): ``wait`` (the owner gone, a background run alive
        within its time), ``sync`` (attached ``rw``: the copy written back first) or ``remove``. Reads only
        (``alive``). Next: ``WAKE``, then rest."""
        s, r, now = ctx.state, ctx.state.runtime, timing.clock()
        if not self.release_wanted(ctx, now):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        if s.release is None:
            s.release = Release("owner_gone" if self.owner_gone(ctx) else "lifetime")
        rel = s.release
        if rel.reason == "owner_gone" and r.backend_id is not None:
            rt, latest, unseen = resolve(s.driver), 0, False
            for run, c in s.commands.items():
                end = c.started_ms + c.timeout_s * 1000 + GRACE_MS
                if c.status != "running" or end <= now:
                    continue
                try:
                    alive = rt.alive(r.backend_id, run)
                except runtime.NotHere:
                    raise
                except (Gone, UnknownRun):
                    alive = False
                except Exception:  # noqa: BLE001 — cannot tell: waited for
                    alive = True
                if alive:
                    latest = max(latest, end)
                elif rel.phase != "wait" or c.seen_ms < rel.next_ms:
                    c.seen_ms, unseen = 0, True     # ended: ``OBSERVE`` notices it, then the release goes on
                # else ``OBSERVE`` read it since, still running by its record: the removal ends it
            if latest or unseen:
                rel.phase, rel.next_ms = "wait", latest or now
                return ctx.enter(self.after_phase(ctx))
        attached_rw = s.mode == "rw" and s.connection == "copy" and r.backend_id is not None \
            and r.status not in ("unallocated", "disposed")
        sync = attached_rw and self.copy_unwritten(s)
        rel.phase, rel.attempts, rel.next_ms = ("sync" if sync else "remove"), 0, now
        rel.attachment, rel.asked = None, None
        ctx.enter(self.after_phase(ctx))            # C12

    @staticmethod
    def copy_unwritten(s: SandboxState) -> bool:
        """Whether the runtime's copy holds changes a write-back would make (C12: ``SYNC`` only then), read with the
        attachment of its latest command (the excluded paths). A read; no command's attachment known, or an answer
        that cannot be had, counts as changes. A runtime no longer there holds none (the backend's ``unwritten``)."""
        attachment = next((c.attachment for c in reversed(s.commands.values()) if c.attachment), None)
        if attachment is None or s.runtime.backend_id is None:
            return True
        try:
            return resolve(s.driver).unwritten(s.runtime.backend_id, attachment) is not False
        except runtime.NotHere:
            raise
        except Exception:  # noqa: BLE001 — cannot tell: written back
            return True

    def release_wait(self, s: SandboxState, attempts: int) -> int:
        retry = s.timed.release_retry_ms or 0
        return retry * RELEASE_WAITS[min(attempts, len(RELEASE_WAITS)) - 1]

    # ---- REMOVE ------------------------------------------------------------------------------------------------

    def remove_wanted(self, ctx: TransitionContext[SandboxState], now: int) -> bool:
        rel = ctx.state.release
        return rel is not None and rel.phase == "remove" and rel.next_ms <= now

    def release_call(self, s: SandboxState) -> effects.Call:
        """The Sandbox's own ledger call for this release (class idempotent; identity: this executor, ``op: release``,
        the runtime's ID and generation): no caller can make it; reported to the operator like any other."""
        r = s.runtime
        req = {"op": "release", "runtime": r.id, "generation": r.generation}
        with effects.reported():
            return effects.Call.own(self, s, f"release:{r.id}:{r.generation}", req, "idempotent",
                                    list(runtime.current_commit()))

    def release_told(self, call: effects.Call, out: dict, what: str) -> None:
        """The end of the release's attempt in the ledger: ``done`` once absence is proven; ``uncertain``, with both facts,
        when it is handed over. A ledger that cannot take it now claims less (the row stays reserved)."""
        try:
            call.ledger.finish(call.call_id, "finished", out, (what, list(runtime.current_commit())))
        except effects.Unusable as e:
            log.warning("sandbox: the end of release %s was not recorded: %s", call.call_id, e.why)

    @state(REMOVE)
    def removing(self, ctx: TransitionContext[SandboxState]) -> None:
        """Remove the runtime and record what is proven (C13; changes 9, 10): its own ``release`` call reserved once;
        ``dispose(id, keep_data)``; ``home`` and ``processes`` apart. Proven: ``disposed`` (or ``unallocated`` after an
        attached lifetime release), answered ``ok``; else tried again at ``next_ms``, the first failure answered
        ``uncertain``; given up (attempts used up, or a backend that can never prove): handed over. Next: ``WAKE``."""
        s, r = ctx.state, ctx.state.runtime
        if not self.remove_wanted(ctx, timing.clock()):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        rel = s.release
        assert rel is not None  # ``remove_wanted``
        if r.status in ("unallocated", "disposed"):     # no runtime is there to remove
            self.release_done(ctx, made=False)
            return ctx.enter(self.after_phase(ctx))
        rt, call = resolve(s.driver), self.release_call(s)
        if rel.call_id is None:
            self.reserve(s, call)
            rel.call_id = call.call_id
        for j in rel.jobs:                          # each ``dispose`` call's own row, reserved once
            k = self.entry(s, j)
            if k is not None and k.st is St.INTENT:
                self.reserve(s, self.ledger_call(s, k))
        keep = self.kept(s)
        try:
            facts = rt.dispose(r.id, keep, [c.call_id for c in s.commands.values() if c.call_id])
        except runtime.NotHere:
            raise
        except Exception as e:  # noqa: BLE001 — absence not observed; the home untouched
            log.warning("sandbox: dispose: %s: %s", type(e).__name__, str(e)[:300])
            facts = {"processes": "unconfirmed", "home": None, "data": None}
        rel.home, rel.processes = facts.get("home"), facts.get("processes")
        r.data = facts.get("data") or r.data
        if rel.processes == "ended":
            self.release_told(call, P.ok(facts), "done")
            self.release_done(ctx, made=True)
            return ctx.enter(self.after_phase(ctx))
        rel.attempts += 1
        for j in rel.jobs:                          # the first failure answers ``uncertain``; the duty is kept
            k = self.entry(s, j)
            if k is not None and k.st is St.INTENT:
                with effects.reported():
                    self.ledger_call(s, k).told("uncertain", list(runtime.current_commit()))
                self.settle(ctx, k, P.uncertain(k.call_id))
        rel.jobs = []
        never = s.capabilities.get("release") == "home"     # retrying could not change the answer
        if never or rel.attempts >= RELEASE_TRIES or s.timed.release_retry_ms is None:
            self.give_up(ctx, facts)
        else:
            rel.next_ms = timing.clock() + self.release_wait(s, rel.attempts)
        ctx.enter(self.after_phase(ctx))

    def release_done(self, ctx: TransitionContext[SandboxState], made: bool) -> None:
        """Absence confirmed (or nothing was there): the runtime ``disposed`` (``unallocated`` after an attached
        lifetime release, made again at the next command), its running commands cancelled, the ``dispose`` calls
        answered, the release cleared."""
        s, r = ctx.state, ctx.state.runtime
        rel = s.release
        assert rel is not None
        self.runtime_released(s, rel.reason)
        out = {"disposed": made, "processes": rel.processes if made else None, "home": rel.home if made else None,
               **({"discarded": rel.unsynced} if rel.discard and rel.unsynced else {})}
        for j in rel.jobs:
            k = self.entry(s, j)
            if k is not None and k.st is St.INTENT:
                call = self.ledger_call(s, k)
                if not made:                # nothing to remove: reserved all the same, so its ``done`` has a row
                    self.reserve(s, call)
                with effects.reported():
                    call.told("done", list(runtime.current_commit()))
                self.settle(ctx, k, P.ok(out))
        s.release = None

    def runtime_released(self, s: SandboxState, reason: str) -> None:
        r = s.runtime
        for c in s.commands.values():
            if c.status == "running":
                c.status, c.end = "synced", "cancelled"
                c.result = {"status": "cancelled", "exit": None, "timed_out": False, "stdout": empty(),
                            "stderr": empty(), "changes": None}
        if r.status == "disposed":
            return
        if reason == "lifetime" and s.mode != "standalone":
            r.status, r.generation = "unallocated", r.generation + (1 if r.backend_id is not None else 0)
            r.backend_id, r.ready_ms, r.active_ms = None, 0, 0
        else:
            r.status, r.cause = "disposed", "lifetime" if reason == "lifetime" else "disposed"

    def give_up(self, ctx: TransitionContext[SandboxState], facts: dict) -> None:
        """The duty handed over: an unsettled effect of the Sandbox in the ledger, with the runtime's identity, both
        facts and where its data is, for the operator. Never success. A lifetime release then lets the next command
        make the runtime again; any other ends here (``given_up``)."""
        s = ctx.state
        rel = s.release
        assert rel is not None
        call = self.release_call(s)
        if rel.call_id is None:
            self.reserve(s, call)
            rel.call_id = call.call_id
        r = s.runtime
        self.release_told(call, {"uncertain": {"call_id": call.call_id, "runtime": r.id, "generation": r.generation,
                                               "backend_id": r.backend_id, **facts}}, "uncertain")
        for c in s.commands.values():
            if c.status == "running":
                c.status, c.end, c.result = "synced", "lost", {"status": "lost"}
        if rel.reason == "lifetime":
            if s.mode != "standalone" and rel.home is not None:
                self.runtime_released(s, "lifetime")
            s.release = None
        else:
            rel.phase = "given_up"

    # ---- ENDING, ENDED -----------------------------------------------------------------------------------------

    def unreachable(self, ctx: TransitionContext[SandboxState]) -> bool:
        """Made by a provider that gave it its spawn end, with no end left but that one, its Workspace end and its
        Waits, its runtime disposed or never made (or its release handed over), and nothing in flight: an effect
        still unknown holds it."""
        s, rel = ctx.state, ctx.state.release
        gone = s.runtime.status in ("unallocated", "disposed") and rel is None or rel is not None and rel.phase == "given_up"
        waits = {w.ep for w in s.waits}
        return s.spawn is not None and gone and self.quiet(ctx) and not self.busy(s) \
            and not s.attaching and not s.returns and s.binding is None and all(k.st is St.DONE for k in s.record) \
            and all(e in (s.spawn, s.ws) or e in waits for e in ctx.view.endpoints)

    @state(ENDING)
    def ending(self, ctx: TransitionContext[SandboxState]) -> None:
        """Every end given back once nobody can reach the Sandbox (C14), each live Wait's too (that cancels it).
        Next: ``ENDED``, or ``SERVE``."""
        if not self.unreachable(ctx):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        self.give_back(ctx)
        ctx.state.waits = []
        ctx.enter(ENDED_)

    @state(ENDED_)
    def ended(self, ctx: TransitionContext[SandboxState]) -> None:
        """``terminate`` once no end is left, in the first commit of an activation; else rest."""
        if not ctx.view.endpoints:
            ctx.terminate()

    # ---- bookkeeping -------------------------------------------------------------------------------------------

    def upkeep(self, ctx: TransitionContext[SandboxState]) -> None:
        """The shared K, with the Sandbox's own tidying: ``Attaching`` entries of calls refused after all, and ended
        commands beyond the kept number. ``send_answers`` gives back ``returns``."""
        s = ctx.state
        s.attaching = [a for a in s.attaching if a.answer is None or a.job in s.work]
        self.tidy_commands(s)
        super().upkeep(ctx)

    def send_answers(self, ctx: TransitionContext[SandboxState]) -> None:
        """Each Workspace end of a refused ``bind`` goes back with its refusal (S5): to the requester over the end the
        ``bind`` came through; over itself, to the Workspace, if that channel already came back; closed if its own
        channel came back."""
        s = ctx.state
        for r in s.returns:
            if ctx.owns(r.end.dual):
                ctx.close(r.end)
            elif self.there(ctx, r.via):
                ctx.transfer(r.end, via=r.via)
            else:
                ctx.transfer(r.end, via=r.end)
        s.returns = []
        super().send_answers(ctx)

    def tidy_commands(self, s: SandboxState) -> None:
        """Beyond ``KEPT_ENDED`` synced commands, the oldest go (an older one polls as ``unknown_run``). One in flight
        is never dropped."""
        ended = [run for run, c in s.commands.items() if c.status == "synced"]
        for run in ended[:-KEPT_ENDED] if len(ended) > KEPT_ENDED else []:
            del s.commands[run]

    def closed(self, s: SandboxState, ends: set) -> None:
        super().closed(s, ends)
        s.ends = {e: role for e, role in s.ends.items() if e not in ends}
        if s.handover in ends:
            s.handover = None
        # its commands stay: the management end polls them until they are settled, and after as ended ones (§2, §9)
        if s.release is not None:
            s.release.jobs = [j for j in s.release.jobs if j.via not in ends]
