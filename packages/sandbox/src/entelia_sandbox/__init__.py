"""Sandbox (SEL12): command execution for one session, bound once to its Workspace end."""

from __future__ import annotations

from entelia_std.runtime import NotHere

import hashlib
import importlib
import json
import re
from typing import Any

from entelia import ABSENT, OWN, Endpoint, handle, transition
from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std import scope as S
from entelia_std.base import job_id
from entelia_std.fragments import Caller, Invalid, Server, idle_for_ending
from entelia_std.tool import (EFFECT_OPS, ReturnedEnds, Tool, ToolService, ToolState, complete_local, first,
                              intend_local, local_intent)

from .attachment import NotAttachable
from .backend import SandboxBackend


DRIVERS = {"process": "entelia_sandbox.runtimes:LocalRuntime", "bwrap": "entelia_sandbox.runtimes:BwrapRuntime",
           "container": "entelia_sandbox.runtimes:ContainerRuntime"}


class Unresolvable(NotHere):
    """This Worker cannot run the driver the executor selected: no answer, no fallback."""


def resolve(driver: str) -> SandboxBackend:
    """The Worker's runtime for ``driver`` (its ``sandbox_drivers`` may add or replace adapters)."""
    cfg = runtime.config()
    spec = {**DRIVERS, **(cfg.get("sandbox_drivers") or {})}.get(driver)
    if spec is None:
        raise Unresolvable(f"this Worker has no sandbox driver {driver!r}")
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)(cfg)


class SandboxState(ToolState):
    format: int = 3
    ws: Endpoint | None = None  # the Workspace end it runs over, bound once by its provisioner
    driver: str = "bwrap"  # the runtime the executor selects (process, bwrap, container, a Worker's own)
    runtime: dict | None = None  # {id, status}: committed at bind, before any external effect
    spawn: Endpoint | None = None  # its own end of its spawn channel (the provider's template: {$ref: self})
    closing: str | None = None  # ended: unreachable, every end given back (then term)
    omit_defaults = (*ToolState.omit_defaults, "runtime")


RUNS = {"run", "start", "poll", "cancel"}
RUN_ID = re.compile(r"^run-[0-9a-f]{16}$")


def run_id(job: dict) -> str:
    """An asynchronous run's name, from its call: the same on every Worker and every retry."""
    return "run-" + hashlib.sha256(json.dumps([job["via"], job["key"]], sort_keys=True, default=str).encode()).hexdigest()[:16]


def _unobserved(s: SandboxState) -> dict | None:
    """A done run whose answer says what it found of the runtime, not yet in its history."""
    seen = s.runtime.get("seen", []) if s.runtime else []
    return next((e for e in s.record if e["st"] == "done" and e["req"].get("op") in ("run", "start")
                 and [e["via"], e["key"]] not in seen
                 and isinstance(e.get("out"), dict) and e["out"].get("ok", {}).get("runtime") in ("created", "recreated")),
                None)


def unreachable(g: Any) -> bool:
    """Made by a provider that gave it its spawn end (``spawn``), with no end left but that one
    and its Workspace end: no caller can reach it again. Its runtime is disposed or was never
    bound, and nothing is in flight (an intent's effect still unknown holds it)."""
    s = g.state
    if s.closing is not None or s.spawn is None:
        return False
    if s.runtime is not None and s.runtime.get("status") != "disposing":
        return False
    return idle_for_ending(g, ("record",)) and all(e in (s.spawn, s.ws) for e in g.view.endpoints)


class Sandbox(ToolService):
    """Command execution for one authority scope (SEL12), non-repeatable: intent with the right,
    invocation in a later commit under it (H_NR).

    A Sandbox is not shared between sessions. A provider (``std.provider`` allowed ``std.sandbox``)
    makes one per session; its provisioner (the Session Provider) binds it to a Workspace end
    narrowed to the session's principal: ``bind`` through the handover end ``g``, the end
    transferred with the call. Only the provider's spawn end and ``g`` lead to a new Sandbox, so the
    end it is bound to came from its provisioner: no end is told apart by its name, and nobody
    outside the session can reach it once ``g`` is in the session's registry. The first ``bind``
    holds; later ones are refused.

    ``run(argv, dir?)`` attaches the bound end (H_K) and runs, on the runtime the Worker binds
    (``backend.SandboxBackend``), over ``dir`` (a path within the bound scope; the whole scope by
    default)."""

    type = "std.sandbox"
    State = SandboxState
    EFFECT = "nonrepeatable"
    OPS = {"run": "invoke", "start": "invoke", "poll": "invoke", "cancel": "invoke", "dispose": "invoke",
           "bind": "local", "status": "local"}
    PREPARE = ("run", "start", "poll", "cancel", "dispose")
    # ReturnedEnds: a channel whose other end came back (the session's closer end, its registry's
    # entry at the session's end) is closed, its results with it (T0″). ``runtime`` names observed
    # runs by their ends (``seen``, ``last_lost``): history, which holds no channel open.
    fragments = (Server({*OPS, *EFFECT_OPS}), OWN, Tool(EFFECT, OPS, PREPARE), Caller, ReturnedEnds(("runtime",)), Invalid)

    # ---- what it declares of its effects (external-effects.md) -----------------------------------------

    @staticmethod
    def client_wait_ms(s: SandboxState) -> int:
        return int(float(runtime.config().get("sandbox_timeout_s", 30)) * 1000)

    # No deadline and no check by a service: a command is not bounded by anything but its process. What
    # can be proven is that nothing of it runs any more, and that nothing it changed is still to be
    # written to the storage (the next command would: the call could then still take effect).

    def target(self, s: SandboxState, job: dict) -> dict:
        return {"driver": s.driver, "runtime": s.runtime["id"]}

    def gone(self, s: SandboxState, row: dict) -> bool | None:
        rt, rid = resolve(s.driver), s.runtime["id"]
        if not hasattr(rt, "ended") or not hasattr(rt, "unwritten"):
            return None  # a driver that cannot tell
        ended = rt.ended(rid, row["call_id"])
        return not rt.unwritten(rid) if ended else ended

    # ---- its own ending (F.4): once nobody can reach it -------------------------------------------
    # At its session's end the session disposes it, then every end that led to it comes back and is
    # closed (Returned). When nothing but its own spawn end and its Workspace end is left, nothing
    # is in flight and its runtime is gone (or never was), it gives both back and ends.

    @transition(when=lambda g: unreachable(g))
    def give_back(self, tx: Any) -> None:
        for e in list(tx.view.endpoints):
            tx.xfer(e, e)
        tx.state.closing = "ended"

    @transition(when=lambda g: g.state.closing == "ended" and not g.view.endpoints)
    def end(self, tx: Any) -> None:
        tx.terminate()

    @transition(moves={"work": [("accepted", ABSENT)], "record": [(ABSENT, "intent")]},
                when=lambda g: first(g, "accepted", {"bind", "status"}) is not None)
    def intend_own(self, tx: Any) -> None:
        """``bind`` and ``status``: the intent first, like every operation of this Tool (T2)."""
        intend_local(tx, first(tx, "accepted", {"bind", "status"}))

    @transition(moves={"record": [("intent", "done")]}, when=lambda g: local_intent(g, "bind") is not None)
    def bind(self, tx: Any) -> None:
        job, s = local_intent(tx, "bind"), tx.state
        ws = job["req"].get("ws")
        if s.ws is not None or not isinstance(ws, dict) or not tx.owns(P.ep(ws)):
            return complete_local(tx, job, P.refused("not_bindable"))
        s.ws = P.ep(ws)
        # the runtime's identity, committed before any external effect: every Worker serving this
        # executor reaches the same runtime by it (sandbox-runtime-lifecycle.md §2)
        seed = json.dumps([runtime.executor() or "local", job["via"], job["key"]], sort_keys=True, default=str)
        s.runtime = {"id": "sbx-" + hashlib.sha256(seed.encode()).hexdigest()[:20], "status": "bound"}
        complete_local(tx, job, P.ok())

    @transition(moves={"record": [("intent", "done")]}, when=lambda g: local_intent(g, "status") is not None)
    def status(self, tx: Any) -> None:
        """The committed observation: the driver, the runtime and the runs in progress."""
        job, s = local_intent(tx, "status"), tx.state
        running = [e["key"] for e in s.record if e["st"] == "intent" and e["req"].get("op") == "run"]
        complete_local(tx, job, P.ok({"driver": s.driver, "runtime": s.runtime, "running": running}))

    @transition(moves={"work": [("accepted", "ready"), ("accepted", ABSENT)]},
                when=lambda g: first(g, "accepted", {"dispose"}) is not None)
    def disposing(self, tx: Any) -> None:
        """No run is accepted from here on; the runtime is removed by the invocation."""
        job, s = first(tx, "accepted", {"dispose"}), tx.state
        if s.runtime is None:
            s.work.remove(job)
            return self.answer(tx, job, P.refused("unbound"))
        resolve(s.driver)  # Unresolvable: no answer (never an intent this Worker cannot invoke)
        s.runtime = {**s.runtime, "status": "disposing"}
        job["status"] = "ready"

    @transition(moves={"work": [("accepted", "attaching"), ("accepted", ABSENT)]},
                when=lambda g: first(g, "accepted", RUNS) is not None)
    def attach(self, tx: Any) -> None:
        job, s = first(tx, "accepted", RUNS), tx.state
        req = job["req"]
        argv, where = req.get("argv"), req.get("dir")
        if req["op"] in ("poll", "cancel"):
            bad = not isinstance(req.get("run"), str) or not RUN_ID.match(req["run"])
        else:
            bad = not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv) \
                or not (where is None or isinstance(where, str))
        if bad:
            s.work.remove(job)
            return self.answer(tx, job, P.refused("bad_request"))
        if s.ws is None or not tx.owns(s.ws) or s.runtime is None:
            s.work.remove(job)
            return self.answer(tx, job, P.refused("unbound"))
        if s.runtime["status"] != "bound":
            s.work.remove(job)
            return self.answer(tx, job, P.refused("disposed"))
        resolve(s.driver)  # Unresolvable: no answer (never an intent this Worker cannot invoke)
        job["status"] = "attaching"
        Caller.send(tx, s.ws, {"op": "attach"}, "attach", job=job_id(job))

    @handle(P.Reply, moves={"work": [("attaching", "ready"), ("attaching", "failed")]}, when=Caller.replies("attach"))
    def attached(self, c: Any, m: P.Reply) -> None:
        """The attach reply; the intent is recorded by a later transition (``intend``), never at
        intake: the invocation must come in a commit after the one that introduced it (H_NR)."""
        call = Caller.take(c, m)
        job = next(j for j in c.state.work if job_id(j) == call["job"])
        if P.outcome(m.out) == "ok":
            job.update(status="ready", attached=m.out["ok"])
        else:
            job["status"] = "failed"

    @transition(moves={"work": [("failed", ABSENT)]}, when=lambda g: first(g, "failed") is not None)
    def attach_failed(self, tx: Any) -> None:
        job = first(tx, "failed")
        tx.state.work.remove(job)
        self.answer(tx, job, P.refused("attach_failed"))

    def invoke(self, s: SandboxState, job: dict) -> dict:
        if job["req"]["op"] == "dispose":
            return P.ok({"disposed": resolve(s.driver).dispose(s.runtime["id"])})
        attached, where = job.get("attached"), job["req"].get("dir") or None  # "" is no directory given
        rel = ""
        if where is not None:  # a directory of the bound scope
            where = S.norm(where)
            if attached is None or where is None or not S.within(where, attached["prefix"]):
                # the scope named: the caller's own, and what the model needs to correct the call
                return P.refused(f"out_of_scope: dir must be within {attached['prefix']}" if attached else "out_of_scope")
            rel = where[len(attached["prefix"]):].strip("/")
        rt, rid = resolve(s.driver), s.runtime["id"]
        op = job["req"]["op"]
        try:
            if op == "poll":  # an asynchronous run's state; once ended, its answer (written back)
                got = rt.poll(rid, job["req"]["run"], attached)
                if got.get("synced", True) is None and attached.get("mode") == "rw":
                    return P.UNCERTAIN
                return P.ok(got)
            if op == "cancel":  # it may have had effects: a cancelled run is never "not run"
                return P.ok({"cancelled": rt.cancel(rid, job["req"]["run"])})
        except NotAttachable:
            return P.refused("not_attachable")
        try:
            created = rt.ensure(rid, attached)
            if op == "start":
                run = run_id(job)
                rt.launch(rid, run, job["req"]["argv"], rel, attached)
                found = "reused" if not created else "recreated" if s.runtime.get("provisioned") else "created"
                return P.ok({"run": run, "runtime": found})
            out = rt.exec(rid, job["req"]["argv"], rel, attached, tag=[job["via"], job["key"]])
        except NotAttachable:  # refused before anything ran
            return P.refused("not_attachable")
        if out.get("synced") is None and attached.get("mode") == "rw":
            return P.UNCERTAIN  # it ran; its effect on the Workspace is unknown
        # what the run found (§2.2 Recovery): a runtime made before it and gone since is recreated
        # from the Workspace; the observation is committed by ``observed`` from this answer
        found = "reused" if not created else "recreated" if s.runtime.get("provisioned") else "created"
        return P.ok({**out, "runtime": found})

    @transition(when=lambda g: g.state.runtime is not None and _unobserved(g.state) is not None)
    def observed(self, tx: Any) -> None:
        """The runtime's history, from the runs' answers: ``provisioned`` once a run created it;
        each run that found it gone and recreated it counts in ``lost`` (lost, then ready again:
        the files outside the Workspace are gone, the Workspace's are back), the last one named.
        ``seen`` names the observed runs by their call (end and key) while their record entries
        are kept: a released entry is never read again, so its mark goes with it (bounded)."""
        s = tx.state
        e = _unobserved(s)
        found = e["out"]["ok"]["runtime"]
        kept = [[r["via"], r["key"]] for r in s.record]
        seen = [m for m in s.runtime.get("seen", []) if m in kept]
        rt = {**s.runtime, "provisioned": True, "seen": [*seen, [e["via"], e["key"]]]}
        if found == "recreated":
            rt["lost"] = (rt["lost"] if isinstance(rt.get("lost"), int) else len(rt.get("lost") or [])) + 1
            rt["last_lost"] = [e["via"], e["key"]]
        s.runtime = rt
