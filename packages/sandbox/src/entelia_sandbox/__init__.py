"""Sandbox (SEL12): command execution for one session, bound once to its Workspace end."""

from __future__ import annotations

import hashlib
import importlib
import json
import re

from entelia import Endpoint
from entelia.standard import HandlerContext, State, TransitionContext, state
from entelia_std import protocol as P
from entelia_std import process, runtime
from entelia_std import scope as S
from entelia_std.keyed import Job, Pending, mentioned
from entelia_std.record import Kept, St
from entelia_std.tool import ToolService, ToolState

from .attachment import NotAttachable
from .backend import SandboxBackend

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


class Call(State):
    via: Endpoint
    key: int | str


class Runtime(State):
    """One runtime for the executor's whole life. ``id`` is committed before anything outside is done: every
    Worker serving this executor reaches the same runtime by it (sandbox-runtime-lifecycle.md §2)."""
    id: str
    disposing: bool = False  # no run is accepted any more
    provisioned: bool = False  # a run has created it
    lost: int = 0  # how often a run found it gone, and made it again from the Workspace (§2.2)
    last_lost: Call | None = None  # the last run that did

    @property
    def status(self) -> str:
        return "disposing" if self.disposing else "bound"


class Attaching(State):
    """A run that waits for its attachment: the Workspace's answer to an ``attach`` asked for it alone (H_K)."""
    job: Job
    asked: int | None = None  # the key of that call
    answer: dict | None = None  # read; the run is in ``work``


class SandboxState(ToolState):
    omit_defaults = (*ToolState.omit_defaults, "runtime", "attaching", "ended")
    format: int = 4
    ws: Endpoint | None = None  # the Workspace end it runs over, bound once by its provisioner
    driver: str = "bwrap"  # the runtime the executor selects (process, bwrap, container, a Worker's own)
    runtime: Runtime | None = None
    attaching: list[Attaching] = []
    spawn: Endpoint | None = None  # its own end of its spawn channel (the provider's template: {$ref: self})
    ended: bool = False  # unreachable, and every end given back


RUNS = frozenset({"run", "start", "poll", "cancel"})
RUN_ID = re.compile(r"^run-[0-9a-f]{16}$")


def run_id(job: Job) -> str:
    """An asynchronous run's name, from its call: the same on every Worker and every retry."""
    return "run-" + hashlib.sha256(json.dumps([P.ref(job.via), job.key], sort_keys=True).encode()).hexdigest()[:16]


class Sandbox(ToolService[SandboxState]):
    """Command execution for one authority scope (SEL12), non-repeatable (H_NR).

    A Sandbox is not shared between sessions. A provider (``std.provider`` allowed ``std.sandbox``)
    makes one per session; its provisioner (the Session Provider) binds it to a Workspace end
    narrowed to the session's principal: ``bind`` through the handover end ``g``, the end
    transferred with the call. Only the provider's spawn end and ``g`` lead to a new Sandbox, so the
    end it is bound to came from its provisioner: no end is told apart by its name, and nobody
    outside the session can reach it once ``g`` is in the session's registry. The first ``bind``
    holds; later ones are refused.

    ``run(argv, dir?)`` first asks its Workspace end for an attachment (H_K), then records its intent, then runs, on
    the runtime the Worker binds (``backend.SandboxBackend``), over ``dir`` (a path within the bound scope; the whole
    scope by default).

    It ends by itself (F.4). At its session's end the session disposes it, then every end that led to it comes
    back and is closed. With nothing left but its spawn end and its Workspace end, no caller can reach it again: it
    gives both back and ends."""

    type = "std.sandbox"
    effect = "nonrepeatable"
    LOCAL = frozenset({"bind", "status"})
    OPS = RUNS | LOCAL | {"dispose"}
    INIT = ("ws", "driver", "spawn")

    # ---- what it declares of its effects (external-effects.md) -----------------------------------------

    @staticmethod
    def client_wait_ms(s: SandboxState) -> int:
        return int(float(runtime.config().get("sandbox_timeout_s", 30)) * 1000)

    # No deadline and no check by a service: a command is not bounded by anything but its process. What
    # can be proven is that nothing of it runs any more, and that nothing it changed is still to be
    # written to the storage (the next command would: the call could then still take effect).

    def target(self, s: SandboxState, job: Job) -> dict:
        return {"driver": s.driver, "runtime": s.runtime and s.runtime.id}

    def gone(self, s: SandboxState, row: dict) -> bool | None:
        if any((a["owner"] or {}).get("host") != process.host_id() for a in row["attempts"]):
            return None  # its processes and its copy of the files are, or were, on another host
        assert s.runtime is not None  # a call in the ledger ran on its bound runtime ("unbound" otherwise)
        rt, rid = resolve(s.driver), s.runtime.id
        if not hasattr(rt, "ended") or not hasattr(rt, "unwritten"):
            return None  # a driver that cannot tell
        ended = rt.ended(rid, row["call_id"])
        return not rt.unwritten(rid) if ended else ended

    # ---- what arrives -----------------------------------------------------------------------------------

    def waiting(self, s: SandboxState) -> list:
        return [*super().waiting(s), *(a.job for a in s.attaching if a.answer is None)]

    def needs(self, s: SandboxState) -> set:
        return super().needs(s) | {s.ws, s.spawn} | {a.job.via for a in s.attaching} | mentioned([a.job.req for a in s.attaching])

    def asked(self, ctx: HandlerContext[SandboxState], job: Job) -> None:
        super().asked(ctx, job)
        s = ctx.state
        if job in s.work and job.req["op"] in RUNS and self.entry(s, job) is None and self.unfit(s, job) is None:
            s.work.remove(job)
            s.attaching.append(Attaching(job))

    def answered(self, ctx: HandlerContext[SandboxState], key: int, call: Pending, out: dict) -> None:
        s = ctx.state
        a = next(a for a in s.attaching if a.asked == key)
        if P.outcome(out) == "ok":
            a.answer = out["ok"]
            s.work.append(a.job)
        else:
            s.attaching.remove(a)
            self.answer_later(ctx, a.job, P.refused("attach_failed"))

    # ---- what it does -----------------------------------------------------------------------------------

    @state
    def serve(self, ctx: TransitionContext[SandboxState]) -> None:
        s = ctx.state
        if s.ended:
            if not ctx.view.endpoints:
                ctx.terminate()
            return
        self.attach(ctx)
        super().serve(ctx)
        self.attach(ctx)                    # for a run read together with the ``bind`` it needed
        s.attaching = [a for a in s.attaching if a.answer is None]  # of a run refused after all
        if self.unreachable(ctx):
            self.give_back(ctx)
            s.ended = True

    def attach(self, ctx: TransitionContext[SandboxState]) -> None:
        for a in [a for a in ctx.state.attaching if a.asked is None]:
            resolve(ctx.state.driver)  # Unresolvable: not served here
            a.asked = self.call(ctx, ctx.state.ws, {"op": "attach"}, "attach")

    def serve_once(self, ctx: TransitionContext[SandboxState], job: Job, local: bool) -> None:
        s = ctx.state
        if job.req["op"] in RUNS and self.unfit(s, job) is None and all(a.job != job for a in s.attaching):
            s.attaching.append(Attaching(job))      # unfit when it was read, and not any more
        else:
            super().serve_once(ctx, job, local)

    def unreachable(self, ctx: TransitionContext[SandboxState]) -> bool:
        """Made by a provider that gave it its spawn end, with no end left but that one and its Workspace end, its
        runtime disposed or never bound, and nothing in flight: an effect still unknown holds it."""
        s = ctx.state
        return s.spawn is not None and (s.runtime is None or s.runtime.disposing) and self.quiet(ctx) and not s.attaching \
            and all(k.st is St.DONE for k in s.record) and all(e in (s.spawn, s.ws) for e in ctx.view.endpoints)

    def unfit(self, s: SandboxState, job: Job) -> str | None:
        req, op = job.req, job.req["op"]
        argv, where = req.get("argv"), req.get("dir")
        if op in ("poll", "cancel") and not (isinstance(req.get("run"), str) and RUN_ID.match(req["run"])):
            return "bad_request"
        if op in ("run", "start") and not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv)
                                           and isinstance(where, str | None)):
            return "bad_request"
        if s.runtime is None or op in RUNS and s.ws is None:
            return "unbound"
        return "disposed" if op in RUNS and s.runtime.disposing else None

    def reachable(self, s: SandboxState, job: Job) -> None:
        resolve(s.driver)  # Unresolvable: never an intent this Worker cannot invoke

    def prepare(self, s: SandboxState, job: Job) -> dict:
        if job.req["op"] == "dispose":
            assert s.runtime is not None  # refused as "unbound" otherwise
            s.runtime.disposing = True
            return {}
        a = next(a for a in s.attaching if a.job == job)
        assert a.answer is not None  # a run is in ``work`` again only once its attachment is read
        s.attaching.remove(a)
        return a.answer

    def local(self, ctx: TransitionContext[SandboxState], job: Job) -> dict:
        s = ctx.state
        if job.req["op"] == "status":  # what is committed: the driver, the runtime and the runs in progress
            running = [k.job.key for k in s.record if k.st is St.INTENT and k.job.req["op"] == "run"]
            rt = s.runtime and {**s.runtime.to_value(), "status": s.runtime.status}
            return P.ok({"driver": s.driver, "runtime": rt, "running": running})
        ws = P.ep(job.req["ws"]) if isinstance(job.req.get("ws"), dict) else None
        if s.ws is not None or not ctx.owns(ws):
            return P.refused("not_bindable")
        s.ws = ws
        seed = json.dumps([runtime.executor() or "local", P.ref(job.via), job.key], sort_keys=True)
        s.runtime = Runtime("sbx-" + hashlib.sha256(seed.encode()).hexdigest()[:20])
        return P.ok()

    def settle(self, ctx: TransitionContext[SandboxState], k: Kept, out: dict) -> None:
        """What the run found of the runtime is recorded with its answer."""
        super().settle(ctx, k, out)
        assert k.out is not None  # recorded by super().settle
        rt, found = ctx.state.runtime, k.out["ok"].get("runtime") if P.outcome(k.out) == "ok" and k.job.req["op"] in ("run", "start") else None
        if found in ("created", "recreated"):
            assert rt is not None  # a run is served only on a bound runtime
            rt.provisioned = True
            if found == "recreated":
                rt.lost, rt.last_lost = rt.lost + 1, Call(k.job.via, k.job.key)

    def invoke(self, s: SandboxState, job: Job) -> dict:
        assert s.runtime is not None  # refused as "unbound" otherwise
        rt, rid, op = resolve(s.driver), s.runtime.id, job.req["op"]
        if op == "dispose":
            return P.ok({"disposed": rt.dispose(rid)})
        kept = self.entry(s, job)
        assert kept is not None  # it is invoked for its record
        attached, where = kept.given, job.req.get("dir") or None  # "" is no directory given
        rel = ""
        if where is not None:  # a directory of the bound scope
            where = S.norm(where)
            if where is None or not S.within(where, attached["prefix"]):
                # the scope named: the caller's own, and what the model needs to correct the call
                return P.refused(f"out_of_scope: dir must be within {attached['prefix']}")
            rel = where[len(attached["prefix"]):].strip("/")
        try:
            if op == "poll":  # an asynchronous run's state; once ended, its answer (written back)
                got = rt.poll(rid, job.req["run"], attached)
                if got.get("synced", True) is None and attached.get("mode") == "rw":
                    return P.UNCERTAIN
                return P.ok(got)
            if op == "cancel":  # it may have had effects: a cancelled run is never "not run"
                return P.ok({"cancelled": rt.cancel(rid, job.req["run"])})
            created = rt.ensure(rid, attached)
            # a runtime made before and gone since is made again from the Workspace
            found = "reused" if not created else "recreated" if s.runtime.provisioned else "created"
            if op == "start":
                run = run_id(job)
                rt.launch(rid, run, job.req["argv"], rel, attached)
                return P.ok({"run": run, "runtime": found})
            out = rt.exec(rid, job.req["argv"], rel, attached, tag=[P.ref(job.via), job.key])
        except NotAttachable:  # refused before anything ran
            return P.refused("not_attachable")
        if out.get("synced") is None and attached.get("mode") == "rw":
            return P.UNCERTAIN  # it ran; its effect on the Workspace is unknown
        return P.ok({**out, "runtime": found})
