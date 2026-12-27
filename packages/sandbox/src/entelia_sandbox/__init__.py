"""Sandbox (``std.sandbox``, SEL12): runs commands in an isolated runtime; sandbox.md Part I is its contract, Part II
this design.

A Sandbox is ``standalone`` (its own files only) or attached to one Workspace scope, ``r`` or ``rw``, for its whole
life. Its **management end** is the creator's handover end (``handover``); ``narrow`` makes **execution ends**, each
a new channel. Any other end carries no role (``no_scope``). An execution end may ``poll`` and ``cancel`` only the
commands started through it: another end's run is ``unknown_run``, as one that never existed.

Handlers only digest into state; the state functions act (README §8a), one responsibility each (``step``; Part II
§5): ``CHECK`` checks once that the driver's published abilities can enforce the committed policy (``setup``);
``SERVE`` serves each accepted call once (the library's intent and ledger path; ``invoke`` keeps the runtime's
status, generation and backend ID in the result commit); ``RECOVER`` and ``ADOPT`` (its own, on the library); ``ATTACH``
asks the Workspace for the attachments calls wait for; ``CANCEL`` cancels the runs of returned execution ends;
``DISPOSE`` disposes of the runtime once no management end is left; ``ENDING`` gives every end back once nobody can
reach it; ``ENDED`` terminates. The bookkeeping ``upkeep`` (K) also gives back the Workspace end of a refused
``bind`` (``returns``), and starts no request."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import time
from typing import Any

from entelia import Endpoint
from entelia.standard import HandlerContext, RetryLater, State, TransitionContext, state
from entelia_std import process, runtime, timing
from entelia_std import protocol as P
from entelia_std import scope as S
from entelia_std.keyed import Job, Pending, mentioned
from entelia_std.record import Kept, St
from entelia_std.tool import ADOPT, ADOPTION, EFFECT_OPS, RECOVER, SERVE, Rejected, ToolService, ToolState, Unknown

from .attachment import KINDS, NotAttachable
from .backend import POLICY, Gone, SandboxBackend, UnknownRun, Unsupported, effective, unenforceable

CHECK, ATTACH, CANCEL, DISPOSE, ENDING, ENDED_ = "CHECK", "ATTACH", "CANCEL", "DISPOSE", "ENDING", "ENDED"   # its own states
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


# ---- state (sandbox.md II §3), format 5 -----------------------------------------------------------------------------


class Policy(State):
    """The committed limits (Part I §9); each null field is the driver's default, stated in ``describe``."""
    omit_defaults = ("isolation", "cpu", "memory_mb", "disk_mb", "processes", "command_s", "background_s", "parallel",
                     "output_bytes", "copy_bytes", "idle_s", "lifetime_s", "network")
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
    idle_s: int | None = None
    lifetime_s: int | None = None
    network: str | None = None      # none | open


class Call(State):
    via: Endpoint
    key: int | str


class Runtime(State):
    """The one runtime. ``id`` is fixed from the creation identity before any outside call (C0): every Worker reaches
    the same runtime by it, and never makes a second one."""
    id: str | None = None           # "sbx-" and 20 hex digits, from C0 on
    status: str = "unallocated"     # unallocated provisioning ready dormant lost uncertain disposing disposed (§5.2)
    generation: int = 0
    backend_id: str | None = None   # set once an ``ensure`` or ``lookup`` confirmed a runtime ("had a runtime")
    lost: int = 0                   # how often it was found gone and made again (attached)
    last_lost: Call | None = None   # the command that found it so


class Command(State):
    """A background run started (``start``): through which end, by which call, on which generation."""
    via: Endpoint
    key: int | str
    call_id: str | None
    generation: int
    status: str                     # running exited cancelled lost
    started_ms: int
    timeout_s: int
    told: bool = False              # a poll answered its end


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
    omit_defaults = (*ToolState.omit_defaults, "step", "attaching", "ends", "returns", "commands", "binding", "retry_at",
                     "effect_deadline_ms")
    format: int = 7
    step: str = CHECK               # the control state: first the policy check
    mode: str = "rw"                # standalone | r | rw, fixed at creation
    connection: str | None = "copy"  # copy | direct; null iff standalone
    policy: Policy = Policy()
    driver: str = "bwrap"
    effect_deadline_ms: int | None = None   # the creator's: after it the backend guarantees a call lands no more (§6)
    handover: Endpoint | None = None  # the management end: the creator's handover end
    spawn: Endpoint | None = None   # its own end of its spawn channel (the provider's template: {$ref: self})
    ws: Endpoint | None = None      # the Workspace end, set once (at creation, or by an accepted ``bind`` at its C5)
    setup: str = "unchecked"        # ok, or the policy field the driver can never enforce (C0)
    abilities: dict = {}            # the driver's published abilities, read at C0
    effective: dict = {}            # the policy in force, read at C0
    ends: dict[Endpoint, str] = {}  # execution ends made by ``narrow``
    binding: Endpoint | None = None  # the end of an accepted ``bind``, until its ``attach`` is answered
    returns: list[Return] = []
    runtime: Runtime = Runtime()
    commands: dict[str, Command] = {}
    attaching: list[Attaching] = []
    retry_at: int = 0               # a backend ``cancel`` or ``dispose`` that failed is tried again from then on (ms)


RUN_ID = re.compile(r"^run-[0-9a-f]{16}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
ENV_BYTES = 4096                    # of a request's ``env``
MANAGE = frozenset({"bind", "suspend", "dispose", "narrow"})
COMMANDS = frozenset({"run", "start"})
RUNS = frozenset({"poll", "cancel"})
ANY_POLICY = frozenset({"describe", "status", "dispose"})   # served whatever the committed policy
ENDED = ("exited", "cancelled", "lost")
ENDS_MAX = 64                       # execution ends at once
KEPT_ENDED = 256                    # ended background runs kept
RETRY_MS = 60_000                   # between two attempts of a backend ``cancel`` or ``dispose`` that failed
TICK_MS = 5_000                     # TODO(sandbox.md change 11): the longest rest with a retry or a run pending, until WAKE keeps Waits
FIELDS = {"run": {"argv", "cwd", "timeout_s", "env"}, "start": {"argv", "cwd", "timeout_s", "env"}, "poll": {"run"},
          "cancel": {"run"}, "bind": {"ws"}}


def run_id(job: Job) -> str:
    """A background run's name, from its call: the same on every Worker and every retry."""
    return "run-" + hashlib.sha256(json.dumps([P.ref(job.via), job.key], sort_keys=True).encode()).hexdigest()[:16]


def refusal_name(out: dict) -> str:
    """The reason's name of an issuer's ``refused`` answer, in either wire form (a text ``name: detail``, or a typed
    ``{why, …}`` as attachment.md §5 gives ``no_common_kind {offered}``); ``uncertain`` for an ``uncertain``."""
    r = out.get("refused")
    if isinstance(r, dict):
        return str(r.get("why") or "refused")
    return r.split(":")[0] if isinstance(r, str) and r else "uncertain"


def now_ms() -> int:
    return int(time.time() * 1000)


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
    LOCAL = frozenset({"bind", "status", "narrow"})
    OPS = COMMANDS | RUNS | LOCAL | {"suspend", "dispose"}
    INIT = ("mode", "connection", "policy", "driver", "handover", "spawn", "ws", "effect_deadline_ms")
    # Part I §2, §5: what a provider's policy may let a requester (an Agent's ``prov``) choose; the rest is the creator's
    PARAMS = {"mode": {"enum": ["standalone", "r", "rw"]}, "connection": {"enum": ["copy", "direct", None]}}
    PARAM_SCHEMAS = {"effect_deadline_ms": {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]}}
    EFFECT_FREE = frozenset({"status", "bind", "narrow"})
    REPEAT_SAFE = frozenset({"status", "bind", "narrow", "cancel", "suspend", "dispose"})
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
            return True                         # disposal ends every process of the runtime, and its copy
        if any((a["owner"] or {}).get("host") != process.host_id() for a in row["attempts"]):
            return None                         # its processes are, or were, on another host
        k = next((k for k in s.record if k.call_id == row["call_id"]), None)
        if k is None:
            return None
        rt = resolve(s.driver)
        try:
            if op == "cancel":
                return s.runtime.backend_id is not None and rt.run_ended(s.runtime.backend_id, k.job.req["run"]) is True or None
            # a Worker lost before the result commit left no backend ID: the runtime is looked up by its creation ID
            bid = s.runtime.backend_id or rt.lookup(s.runtime.id)
            if getattr(rt, "ended", None) is None or rt.ended(bid or "", row["call_id"]) is not True:
                return None
            return bid is None or not rt.unwritten(bid, (k.given or {}).get("attachment")) or None
        except (Gone, UnknownRun):
            return None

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
            return result.get("status") == "dormant"
        return op == "dispose" and result.get("disposed") is True

    def op_schema(self, op: str) -> Any:
        return SCHEMAS.get(op)

    def described(self, s: SandboxState) -> dict:
        a = s.abilities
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
        return {**super().described(s), "mode": s.mode, "connection": s.connection, "isolation": a.get("isolation"),
                "mount": a.get("mount"), "policy": s.effective,
                "abilities": {k: a.get(k) for k in ("background", "suspend", "reclaim", "proves_ended", "network")},
                "offer": {"tools": tools}}

    # ---- who may ask what (Part I §3) ---------------------------------------------------------------------------

    def role(self, s: SandboxState, e: Endpoint) -> str | None:
        return "manage" if s.handover is not None and e == s.handover else s.ends.get(e)

    def given_end(self, ctx: HandlerContext[SandboxState], job: Job) -> Endpoint | None:
        """The end a ``bind`` names, if it was transferred with it and is no end of ours already."""
        s, e = ctx.state, P.ep(job.req.get("ws")) if isinstance(job.req.get("ws"), dict) else None
        known = {s.ws, s.binding, s.handover, s.spawn, job.via, *s.ends, *s.resolvers, *(r.end for r in s.returns)}
        return e if e is not None and e not in known and ctx.owns(e) and not ctx.owns(e.dual) else None

    def form(self, s: SandboxState, job: Job, role: str) -> str | None:
        """Why the call is refused from its form, its end's role and the committed state (H1–H6), or None. Asked when
        it is read, and again before its intent."""
        req, op = job.req, job.req["op"]
        if op in MANAGE and role != "manage":
            return "not_permitted"
        if extra := sorted(set(req) - {"op"} - FIELDS.get(op, set())):
            return f"bad_request: {extra[0]}"
        if op not in ANY_POLICY and s.setup not in ("unchecked", "ok"):
            return f"unsupported_policy: {s.setup}"
        if op == "bind":
            return "standalone" if s.mode == "standalone" else "not_bindable" if s.ws or s.binding else None
        if op in RUNS:
            run = req.get("run")
            if not (isinstance(run, str) and RUN_ID.match(run)):
                return "bad_request: run"
            c = s.commands.get(run)
            return "unknown_run" if c is None or role != "manage" and c.via != job.via else None
        if op in COMMANDS:
            return self.command_form(s, job)
        if op == "suspend" and s.runtime.status in ("disposing", "disposed"):
            return "disposed"
        return None

    def command_form(self, s: SandboxState, job: Job) -> str | None:
        req, op = job.req, job.req["op"]
        argv, cwd, timeout, env = req.get("argv"), req.get("cwd"), req.get("timeout_s"), req.get("env")
        if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a and "\0" not in a for a in argv)):
            return "bad_request: argv"
        if not isinstance(cwd, str | None) or isinstance(cwd, str) and "\0" in cwd:
            return "bad_request: cwd"
        if s.mode == "standalone" and cwd and (cwd.startswith("/") or ".." in cwd.split("/")):
            return "bad_request: cwd"           # standalone: relative to the runtime's work directory
        if timeout is not None and (type(timeout) not in (int, float) or not timeout > 0):
            return "bad_request: timeout_s"
        if env is not None and (not isinstance(env, dict) or not all(isinstance(k, str) and ENV_NAME.match(k)
                                                                     and isinstance(v, str) and "\0" not in v
                                                                     for k, v in env.items()) or "ENTELIA_CALL" in env):
            return "bad_request: env"
        limit = s.effective.get("command_s" if op == "run" else "background_s")
        if timeout is not None and limit is not None and timeout > limit:
            return f"limit: timeout_s max {limit}"
        if env and len(json.dumps(env).encode()) > ENV_BYTES:
            return f"limit: env max {ENV_BYTES}"
        if s.mode != "standalone" and s.ws is None:
            return "unbound"                    # also while a ``bind`` is unanswered
        if s.runtime.status in ("disposing", "disposed"):
            return "disposed"
        if s.mode == "standalone" and s.runtime.status == "lost":
            return f"runtime_lost: generation {s.runtime.generation}"
        return None

    def attaches(self, s: SandboxState, op: str) -> bool:
        """Whether the call needs an attachment before its intent: an attached command; a ``poll`` that may write back."""
        return s.mode != "standalone" and (op in COMMANDS or op == "poll" and s.mode == "rw" and s.connection == "copy")

    # ---- what arrives (handlers H1–H15) --------------------------------------------------------------------------

    def waiting(self, s: SandboxState) -> list:
        return [*super().waiting(s), *(a.job for a in s.attaching if a.answer is None and not a.refused)]

    def needs(self, s: SandboxState) -> set:
        live = [a for a in s.attaching if not a.refused]
        return super().needs(s) | {s.ws, s.spawn, s.binding} | {a.job.via for a in live} \
            | mentioned([a.job.req for a in live]) | {r.end for r in s.returns} \
            | {c.via for c in s.commands.values() if c.status == "running"}

    def asked(self, ctx: HandlerContext[SandboxState], job: Job) -> None:
        s, op = ctx.state, job.req["op"]
        if job.via in s.resolvers:
            return super().asked(ctx, job)          # H7: a resolver may do what it was given, and nothing else
        role = self.role(s, job.via)
        given = self.given_end(ctx, job) if op == "bind" else None

        def refuse(why: str) -> None:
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
            s.attaching.append(Attaching(job))      # H1, H2
        else:
            s.work.append(job)                      # H1 (standalone), H2, H3

    def answered(self, ctx: HandlerContext[SandboxState], key: int, call: Pending, out: dict) -> None:
        """H10, H11: the answer to our ``attach``, checked against what was asked."""
        s = ctx.state
        a = next(a for a in s.attaching if a.asked == key)
        if a.refused:                               # answered late: its call was refused meanwhile
            s.attaching.remove(a)
            return
        got = out["ok"] if P.outcome(out) == "ok" else None
        why = self.unusable(s, got) if got is not None else refusal_name(out)
        if got is not None and why is None:
            a.answer = got                          # H10: the checked attachment; ``ws`` is not touched here
            s.work.append(a.job)
            return
        s.attaching.remove(a)                       # H11
        if a.job.req["op"] == "bind":
            self.answer_later(ctx, a.job, P.refused(f"not_attachable: {why}"))
            if s.binding is not None:
                s.returns.append(Return(s.binding, a.job.via))
            s.binding = None
        else:
            self.answer_later(ctx, a.job, P.refused(f"not_attachable: {why}" if got is not None else "attach_failed"))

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

    # ---- what it does: the control states (§5) -------------------------------------------------------------------

    def check(self, before: SandboxState | None, after: SandboxState) -> bool:
        return super().check(before, after) and (before is None or (before.step != ENDED_ or after.step == ENDED_)
                                                 and before.effect_deadline_ms == after.effect_deadline_ms)

    @state(CHECK)
    def checking(self, ctx: TransitionContext[SandboxState]) -> None:
        """§5.1a ``CHECK``: whether the driver's published abilities can ever enforce the committed choices (C0).
        Waits for: the first activation. Sends: nothing; the backend's ``describe()``. Next: ``SERVE``."""
        self.upkeep(ctx)
        self.check_setup(ctx.state)
        ctx.enter(SERVE)                            # C0

    # ---- its own states on the library (tool.md §II.12 items 1–3): SERVE, RECOVER, ADOPT ------------------------

    @state(SERVE)
    def serving(self, ctx: TransitionContext[SandboxState]):
        """Serve each call in ``work``, one commit per call (tool.md §II.3.1).
        Waits for: calls, answers owed, a Wait's ``woke``. Sends: each call's reply; a resolver end with its ``ok``.
        Next: ``RECOVER`` when a lost activation left an intent; what ``select`` names; else rests."""
        s = ctx.state
        if self.lost_intents(s):            # (a) no activation of SERVE leaves one committed: a lost Worker's
            return ctx.enter(RECOVER)
        self.upkeep(ctx)                    # (b)
        self.keep_what_came(ctx)
        while (job := self.next_call(s)) is not None:      # (c) one commit per call
            s.work.remove(job)
            self.serve_call(ctx, job)
            ctx.commit()
        self.upkeep(ctx)                    # (d)
        if (then := self.select(ctx)) is not None:
            return ctx.enter(then)
        self.rest_backoff(ctx)                # TODO(sandbox.md change 11)

    def select(self, ctx: TransitionContext[SandboxState]) -> str | None:
        """``SERVE`` (d), a pure lookup, in order: ``ATTACH``, ``CANCEL``, ``DISPOSE``, ``ENDING``, ``ADOPT``."""
        if self.attach_due(ctx):
            return ATTACH
        backoff = ctx.state.retry_at > now_ms()     # a failed backend operation waits for its time
        if self.cancel_due(ctx) and not backoff:
            return CANCEL
        if self.dispose_due(ctx) and not backoff:
            return DISPOSE
        if self.unreachable(ctx):
            return ENDING
        return ADOPT if self.adopt_wanted(ctx) else None

    def rest_backoff(self, ctx: TransitionContext[SandboxState]) -> None:
        """TODO(sandbox.md change 11): the dues are to be woken by the Sandbox's own Waits (``WAKE``). Until then, with a
        failed backend ``cancel`` or ``dispose`` waiting for its next attempt, the rest carries ``RetryLater(min(time
        until it, TICK_MS))`` as before (README §8a of d0172a4); with none, it rests with no hint."""
        s = ctx.state
        if s.retry_at > 0 and (bool(self.cancel_due(ctx)) or self.dispose_due(ctx)):
            left = s.retry_at - now_ms()
            ctx.commit()
            raise RetryLater(TICK_MS if left <= 0 else max(1, min(left, TICK_MS)), "a backend retry is pending")


    @state(RECOVER)
    def recovering(self, ctx: TransitionContext[SandboxState]):
        """Answer ``uncertain`` once for each intent a lost activation left (tool.md §II.3.1, recovery).
        Waits for: nothing. Sends: ``uncertain {call_id}`` per intent (a local operation's answer). Next: ``SERVE``."""
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        lost = self.lost_intents(ctx.state)
        for k in lost:                      # one commit per intent; the last holds the step
            self.recover(ctx, k)
            if k is not lost[-1]:
                ctx.commit()
        ctx.enter(SERVE)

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
        until, back = self.adopt_plan(ctx, now)
        for w in back:                      # cancelled: its end back (one already back with its ``woke`` is only dropped)
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            self.untrack(s, w)
        if until is not None:
            wid = self.next_wait_id(s, ADOPTION)
            self.track(s, wid, ctx.spawn("std.wait", {"until_ms": until, "id": wid}), until, now)
        ctx.enter(SERVE)

    @state(ATTACH)
    def attaching_(self, ctx: TransitionContext[SandboxState]) -> None:
        """§5.1a ``ATTACH``: an ``attach`` for each call that waits for one (S2), all sent together; a call whose ``attach``
        channel came back unanswered is refused. Waits for: an ``Attaching`` not asked, or its channel back. Sends:
        ``call attach``. Next: ``SERVE``."""
        s = ctx.state
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        for a in [a for a in s.attaching if self.came_back(ctx, a)]:
            a.refused = True                        # the call stays outstanding: it is never dropped unanswered
            if a.job.req["op"] == "bind":
                self.reply(ctx, a.job, P.refused("not_attachable: closed"))
                s.binding = None                    # held by the outstanding call, never ``ws``
            else:
                self.reply(ctx, a.job, P.refused("attach_failed"))
        for a in [a for a in s.attaching if a.asked is None]:
            to = s.binding if a.job.req["op"] == "bind" else s.ws
            assert to is not None  # an attached call is taken only with ``ws``, a ``bind`` only with ``binding``
            a.asked = self.call(ctx, to, {"op": "attach", "mode": s.mode, "connection": s.connection,
                                          "kinds": list(KINDS)}, "attach")
        ctx.enter(SERVE)

    @state(CANCEL)
    def cancelling(self, ctx: TransitionContext[SandboxState]) -> None:
        """§5.1a ``CANCEL``: the running commands of a returned execution end, once its last open call is answered (C6).
        Waits for: such an end. Sends: backend ``cancel`` per run, idempotent by its ID. Next: ``SERVE``."""
        s, r = ctx.state, ctx.state.runtime
        if s.retry_at > now_ms():                   # a failed attempt waits for its time: ``SERVE`` rests until then
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        runs = self.cancel_due(ctx)
        rt = resolve(s.driver) if runs else None
        for run in runs:
            if rt is not None and r.backend_id is not None and r.status not in ("disposing", "disposed"):
                self.attempt(ctx, lambda: rt.cancel(r.backend_id, run))
            s.commands[run].status = "cancelled"
        s.retry_at = 0
        ctx.enter(SERVE)                            # C6

    @state(DISPOSE)
    def disposing(self, ctx: TransitionContext[SandboxState]) -> None:
        """§5.1a ``DISPOSE``: the runtime disposed of once no owner is left (C6a, C6b), or again where it was left
        ``disposing``. Waits for: no background run still running: it waits here, with ``RetryLater(min(wait, tick))``
        (README §8a), and anything read meanwhile is ``SERVE``'s first. Sends: backend ``dispose``. Next: ``SERVE``."""
        s, r = ctx.state, ctx.state.runtime
        if not self.dispose_due(ctx) or s.retry_at > now_ms():     # something read meanwhile, or a failed attempt's wait
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        if r.status != "disposing":
            if wait := self.still_running(s):
                ctx.commit()
                raise RetryLater(min(wait, TICK_MS), "a background run still runs")      # TODO(sandbox.md change 9)
            r.status = "disposing"
            ctx.commit()                            # C6a
        rt = resolve(s.driver)
        self.attempt(ctx, lambda: rt.dispose(r.id))
        self.disposed(s)
        s.retry_at = 0
        ctx.enter(SERVE)                            # C6b

    @state(ENDING)
    def ending(self, ctx: TransitionContext[SandboxState]) -> None:
        """§5.1a ``ENDING``: every end given back once nobody can reach the Sandbox (C8). Next: ``ENDED``, or ``SERVE``."""
        if not self.unreachable(ctx):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        self.give_back(ctx)
        ctx.enter(ENDED_)

    @state(ENDED_)
    def ended(self, ctx: TransitionContext[SandboxState]) -> None:
        """``terminate`` once no end is left, in the first commit of an activation; else rest."""
        if not ctx.view.endpoints:
            ctx.terminate()

    def upkeep(self, ctx: TransitionContext[SandboxState]) -> None:
        """The shared K, with the Sandbox's own tidying: ``Attaching`` entries of calls refused after all, and ended
        background runs told and released (§7). ``send_answers`` gives back ``returns``."""
        s = ctx.state
        s.attaching = [a for a in s.attaching if a.answer is None or a.job in s.work]
        self.tidy_commands(s)
        super().upkeep(ctx)

    # ---- what the selector reads: pure lookups -----------------------------------------------------------------

    def came_back(self, ctx: TransitionContext[SandboxState], a: Attaching) -> bool:
        """Its ``attach`` went through ``ws`` or ``binding``, and that channel came back unanswered."""
        call = ctx.state.calls.get(a.asked) if a.asked is not None else None
        return a.answer is None and not a.refused and call is not None and ctx.owns(call.to.dual) \
            and not ctx.view.unread(call.to.dual)

    def attach_due(self, ctx: TransitionContext[SandboxState]) -> bool:
        return any(a.asked is None or self.came_back(ctx, a) for a in ctx.state.attaching)

    def cancel_due(self, ctx: TransitionContext[SandboxState]) -> list[str]:
        """The running commands of the returned execution ends with no open call."""
        s = ctx.state
        gone = {e for e in s.ends if ctx.owns(e.dual) and not self.open_through(ctx, e)}
        return [run for run, c in s.commands.items() if c.via in gone and c.status == "running"]

    def dispose_due(self, ctx: TransitionContext[SandboxState]) -> bool:
        """The runtime left ``disposing``, or no management end left and the runtime neither unallocated nor disposed;
        nothing in flight and no write-back owed."""
        s, r = ctx.state, ctx.state.runtime
        quiet = not s.work and not s.attaching and not s.answers and all(k.st is not St.INTENT for k in s.record)
        if not quiet:
            return False
        if r.status == "disposing":
            return True
        if not self.owner_gone(ctx) or r.status in ("unallocated", "disposed"):
            return False
        held = {e for e in s.ends if ctx.owns(e) and not ctx.owns(e.dual)}
        return not any(c.via in held and not c.told and c.status != "lost" for c in s.commands.values())

    def check_setup(self, s: SandboxState) -> None:
        """(b), C0: whether the driver's published abilities can ever enforce the committed choices, and the runtime's
        identity. A Worker whose installation gives less serves nothing (``NotHere``)."""
        rt = resolve(s.driver)                      # Unresolvable: not served here
        d, policy = rt.describe(), {name: getattr(s.policy, name) for name in POLICY}
        why = unenforceable(d, policy, s.mode, s.connection)
        if why is None:
            rt.installed()
        s.abilities, s.effective, s.setup = d, effective(d, policy), why or "ok"
        seed = json.dumps([runtime.executor() or "local", P.ref(s.handover) if s.handover else None], sort_keys=True)
        s.runtime.id = s.runtime.id or "sbx-" + hashlib.sha256(seed.encode()).hexdigest()[:20]

    def send_answers(self, ctx: TransitionContext[SandboxState]) -> None:
        """(c): each Workspace end of a refused ``bind`` goes back with its refusal (S5): to the requester over the end
        the ``bind`` came through; over itself, to the Workspace, if that channel already came back; closed if its
        own channel came back."""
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

    def unfit(self, s: SandboxState, job: Job) -> str | None:
        """Re-checked before the intent (C3): the state may have changed since the call was read."""
        op = job.req["op"]
        role = self.role(s, job.via)
        if role is None:
            return "no_scope"
        if op != "dispose" and s.setup != "ok":
            return f"unsupported_policy: {s.setup}"
        if why := self.form(s, job, role):
            return why
        if op in COMMANDS:
            if s.mode != "standalone" and self.where(s, job) is None:
                prefix = self.attachment(s, job)["scope"]["prefix"]
                return f"out_of_scope: cwd must be within {prefix}"
            running = sum(c.status == "running" for c in s.commands.values())
            if op == "start" and running >= int(s.effective["parallel"]):
                return f"too_many_runs: max {s.effective['parallel']}"
        if op == "suspend":
            if not s.abilities.get("suspend"):
                return "unsupported"
            if busy := [r for r, c in s.commands.items() if c.status == "running"]:
                return f"busy: {len(busy)} runs"
        return None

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
            return self.reply(ctx, job, P.refused(f"unsupported_policy: {s.setup}"))
        super().serve_once(ctx, job, local)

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
        """What the intent (C4) also holds: the attachment the call runs with (``Kept.given``) and the runtime's change."""
        op = job.req["op"]
        if op in COMMANDS and s.runtime.status == "unallocated":
            s.runtime.status = "provisioning"
        if op == "dispose":
            s.runtime.status = "disposing"
        a = next((a for a in s.attaching if a.job == job and a.answer is not None), None)
        if a is None:
            return {}
        s.attaching.remove(a)
        return a.answer

    def recover(self, ctx: TransitionContext[SandboxState], k: Kept) -> None:
        """(d), C2: an intent of a lost Worker is ``uncertain``; a runtime it was making is looked up next time."""
        super().recover(ctx, k)
        if k.job.req["op"] in COMMANDS and ctx.state.runtime.status == "provisioning":
            ctx.state.runtime.status = "uncertain"

    def local(self, ctx: TransitionContext[SandboxState], job: Job) -> dict:
        s, op = ctx.state, job.req["op"]
        if op == "status":
            r, mine = s.runtime, self.role(s, job.via) == "manage"
            return P.ok({"mode": s.mode, "runtime": {"status": r.status, "generation": r.generation,
                                                    **({"backend_id": r.backend_id} if r.backend_id else {})},
                         "commands": [{"run": run, "status": c.status} for run, c in s.commands.items()
                                      if mine or c.via == job.via]})
        if op == "narrow":
            if len(s.ends) >= ENDS_MAX:
                return P.refused(f"limit: ends max {ENDS_MAX}")
            mine = ctx.duplicate(job.via)
            s.ends[mine] = "execute"
            return P.ok({"ep": P.ref(mine.dual)})
        a = next(a for a in s.attaching if a.job == job)    # ``bind``: its attachment read and checked (H10)
        s.attaching.remove(a)
        s.ws, s.binding = s.binding, None
        return P.ok({})

    # ---- the backend operation of each call, once, after its intent (§5.1, table) --------------------------------

    def invoke(self, s: SandboxState, job: Job) -> dict:
        rt, op = resolve(s.driver), job.req["op"]
        k = self.entry(s, job)
        assert k is not None  # invoked for its record
        att = (k.given or {}).get("attachment")
        if op == "dispose":
            return self.dispose(s, rt)
        if op == "suspend":
            return self.suspend(s, rt)
        if op in RUNS:
            return self.follow(s, rt, job, att, k)
        found = self.reach(s, rt, job, att)
        rel = self.where(s, job, att)
        assert rel is not None  # refused ``out_of_scope`` before the intent otherwise
        timeout = job.req.get("timeout_s") or s.effective["command_s" if op == "run" else "background_s"]
        try:
            if op == "start":
                run = run_id(job)
                rt.launch(s.runtime.backend_id, run, job.req["argv"], rel, job.req.get("env") or {}, timeout, att, s.effective)
                s.commands[run] = Command(job.via, job.key, k.call_id, s.runtime.generation, "running", now_ms(),
                                          int(-(-timeout // 1)))
                return P.ok({"run": run, "runtime": found})
            out = rt.exec(s.runtime.backend_id, job.req["argv"], rel, job.req.get("env") or {}, timeout, att,
                          s.effective, tag=k.call_id)
        except NotAttachable as e:                  # refused before anything ran
            raise Rejected(f"not_attachable: {e.why}") from None
        return P.ok({**out, "runtime": found})

    def reach(self, s: SandboxState, rt: SandboxBackend, job: Job, att: dict | None) -> dict:
        """The runtime a command runs on, by §5.2, kept in ``s.runtime`` for the result commit: ``Found``."""
        r, attached = s.runtime, s.mode != "standalone"
        had = r.backend_id is not None
        if r.status == "uncertain":
            try:
                there = rt.lookup(r.id)
            except runtime.NotHere:
                raise
            except Exception:                       # the backend cannot tell now: nothing ran, no second runtime
                raise Rejected("runtime_unknown") from None
            if there is None and had and not attached:
                r.status = "lost"
                raise Rejected(f"runtime_lost: generation {r.generation}")
        try:
            got = rt.ensure(r.id, r.generation + 1 if had else r.generation, att, s.effective, attached or not had)
        except runtime.NotHere:
            raise
        except NotAttachable as e:                  # before anything was made (a partial home counts as absent)
            if r.status == "provisioning":
                r.status = "unallocated"
            raise Rejected(f"not_attachable: {e.why}") from None
        except Exception as e:
            r.status = "uncertain"
            raise Unknown(f"ensure: {type(e).__name__}: {e}") from None
        if got is None:                             # standalone, and gone: never made again by the Sandbox
            r.status = "lost"
            raise Rejected(f"runtime_lost: generation {r.generation}")
        if got["found"] == "created" and had:
            r.generation, r.lost, r.last_lost, found = r.generation + 1, r.lost + 1, Call(job.via, job.key), "recreated"
        elif got["found"] == "created":
            found = "created"
        else:
            found = "resumed" if got["found"] == "resumed" or r.status == "dormant" else "reused"
        r.backend_id, r.status = got["backend_id"], "ready"
        return {"generation": r.generation, "found": found}

    def follow(self, s: SandboxState, rt: SandboxBackend, job: Job, att: dict | None, k: Kept) -> dict:
        """``poll`` (an effect: its first answer of an ended run writes back) and ``cancel``."""
        run, op, r = job.req["run"], job.req["op"], s.runtime
        c = s.commands[run]
        if r.status in ("disposing", "disposed") and c.status == "cancelled":
            if op == "cancel":
                return P.ok({"cancelled": False})
            c.told = True
            return P.ok({"status": "cancelled", "exit": None, "timed_out": False, "stdout": {"text": "", "cut": False, "bytes": 0},
                         "stderr": {"text": "", "cut": False, "bytes": 0}, "changes": None,
                         "runtime": {"generation": c.generation, "found": "reused"}})
        if r.backend_id is None or c.generation != r.generation:
            if op == "cancel":
                return P.ok({"cancelled": False})
            c.status = "lost"
            return P.ok({"status": "lost"})
        try:
            if op == "cancel":
                stopped = rt.cancel(r.backend_id, run)
                if stopped:
                    c.status = "cancelled"
                return P.ok({"cancelled": stopped})
            got = rt.poll(r.backend_id, run, att, s.effective, tag=k.call_id)
        except UnknownRun:
            raise Rejected("unknown_run") from None
        except Gone:                                # the runtime it ran on is gone: its effects are unknown
            if op == "cancel":
                return P.ok({"cancelled": False})
            c.status = "lost"
            return P.ok({"status": "lost"})
        if got["status"] in ENDED:
            c.status = got["status"]
        if got["status"] in ("exited", "cancelled"):
            c.told = True
            return P.ok({**got, "runtime": {"generation": c.generation, "found": "reused"}})
        return P.ok({"status": got["status"]})

    def suspend(self, s: SandboxState, rt: SandboxBackend) -> dict:
        r = s.runtime
        if r.backend_id is not None and r.status in ("ready", "dormant"):
            try:
                rt.suspend(r.backend_id)
            except Unsupported:
                raise Rejected("unsupported") from None
            except Gone:
                pass                                # nothing there runs: dormant, and the next command finds it gone
            r.status = "dormant"
        return P.ok({"status": "dormant"})

    def dispose(self, s: SandboxState, rt: SandboxBackend) -> dict:
        """Ends every process, background runs included, then removes the runtime: idempotent by its creation ID."""
        disposed = rt.dispose(s.runtime.id)
        self.disposed(s)
        return P.ok({"disposed": disposed})

    def disposed(self, s: SandboxState) -> None:
        s.runtime.status = "disposed"
        for c in s.commands.values():
            if c.status == "running":
                c.status = "cancelled"

    # ---- returned ends, and the runtime once no owner is left -------------------------------------------------

    def open_through(self, ctx: TransitionContext[SandboxState], e: Endpoint) -> bool:
        s = ctx.state
        return bool(ctx.view.unread(e)) or any(j.via == e for j in [*s.work, *(a.job for a in s.attaching), *(a.job for a in s.answers)]) \
            or any(k.job.via == e and k.st is St.INTENT for k in s.record)

    def owner_gone(self, ctx: TransitionContext[SandboxState]) -> bool:
        h = ctx.state.handover
        return h is None or not ctx.owns(h) or ctx.owns(h.dual)

    def still_running(self, s: SandboxState) -> int:
        """How long to wait for the last background run that may still run, in ms; 0: none."""
        r, now, wait = s.runtime, now_ms(), 0
        if r.backend_id is None:
            return 0
        rt = resolve(s.driver)
        for run, c in s.commands.items():
            left = c.started_ms + c.timeout_s * 1000 + 5000 - now
            if c.status == "running" and left > 0:
                try:
                    alive = rt.alive(r.backend_id, run)
                except (Gone, UnknownRun):
                    alive = False
                if alive:
                    wait = max(wait, min(left, 60_000))
        return wait

    def attempt(self, ctx: TransitionContext[SandboxState], f: Any) -> Any:
        """A backend operation of ``CANCEL`` or ``DISPOSE``, idempotent by its ID: one that fails is done again later."""
        try:
            return f()
        except runtime.NotHere:
            raise
        except Exception as e:  # noqa: BLE001 — done again from ``retry_at`` on, from the committed state
            ctx.state.retry_at = now_ms() + RETRY_MS
            ctx.commit()
            raise RetryLater(min(RETRY_MS, TICK_MS), f"sandbox runtime: {type(e).__name__}: {e}"[:300]) from None  # TODO(sandbox.md change 11)

    # ---- clean-up (§7) --------------------------------------------------------------------------------------------

    def tidy_commands(self, s: SandboxState) -> None:
        """An ended run goes once a poll told its end and that poll's key is released; beyond ``KEPT_ENDED`` ended runs,
        the oldest. A running one is never dropped."""
        def recorded(run: str, c: Command) -> bool:
            return any(k.job.via == c.via and (k.job.key == c.key or k.job.req.get("run") == run) for k in s.record)
        s.commands = {run: c for run, c in s.commands.items() if c.status == "running" or not c.told or recorded(run, c)}
        ended = [run for run, c in s.commands.items() if c.status != "running"]
        for run in ended[:-KEPT_ENDED] if len(ended) > KEPT_ENDED else []:
            del s.commands[run]

    def closed(self, s: SandboxState, ends: set) -> None:
        super().closed(s, ends)
        s.ends = {e: role for e, role in s.ends.items() if e not in ends}
        if s.handover in ends:
            s.handover = None
        s.commands = {run: c for run, c in s.commands.items() if c.via not in ends or c.status == "running"}

    def unreachable(self, ctx: TransitionContext[SandboxState]) -> bool:
        """Made by a provider that gave it its spawn end, with no end left but that one and its Workspace end, its
        runtime disposed or never made, and nothing in flight: an effect still unknown holds it."""
        s = ctx.state
        return s.spawn is not None and s.runtime.status in ("unallocated", "disposed") and self.quiet(ctx) \
            and not s.attaching and not s.returns and s.binding is None and all(k.st is St.DONE for k in s.record) \
            and all(e in (s.spawn, s.ws) for e in ctx.view.endpoints)
