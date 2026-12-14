"""Sandbox (SEL12): command execution for one session, bound once to its Workspace end."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, OWN, Endpoint, handle, transition
from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std import scope as S
from entelia_std.base import job_id
from entelia_std.fragments import Caller, Invalid, Server
from entelia_std.tool import Tool, ToolService, ToolState, first

from .attachment import NotAttachable
from .backend import SandboxBackend


class SandboxState(ToolState):
    ws: Endpoint | None = None  # the Workspace end it runs over, bound once by its provisioner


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
    OPS = {"run": "invoke", "bind": "local"}
    PREPARE = ("run",)
    fragments = (Server(set(OPS)), OWN, Tool(EFFECT, OPS, PREPARE), Caller, Invalid)

    @transition(moves={"work": [("accepted", ABSENT)], "record": [(ABSENT, "done")]},
                when=lambda g: first(g, "accepted", {"bind"}) is not None)
    def bind(self, tx: Any) -> None:
        job = first(tx, "accepted", {"bind"})
        tx.state.work.remove(job)
        job, s = {k: job[k] for k in ("via", "key", "req")}, tx.state
        ws = job["req"].get("ws")
        if s.ws is not None or not isinstance(ws, dict) or not tx.owns(P.ep(ws)):
            return self.answer(tx, job, P.refused("not_bindable"))
        s.ws = P.ep(ws)
        self.done(tx, job, P.ok())

    @transition(moves={"work": [("accepted", "attaching"), ("accepted", ABSENT)]},
                when=lambda g: first(g, "accepted", {"run"}) is not None)
    def attach(self, tx: Any) -> None:
        job, s = first(tx, "accepted", {"run"}), tx.state
        req = job["req"]
        argv, where = req.get("argv"), req.get("dir")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv) \
                or not (where is None or isinstance(where, str)):
            s.work.remove(job)
            return self.answer(tx, job, P.refused("bad_request"))
        if s.ws is None or not tx.owns(s.ws):
            s.work.remove(job)
            return self.answer(tx, job, P.refused("unbound"))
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

    def invoke(self, s: ToolState, job: dict) -> dict:
        attached, where = job.get("attached"), job["req"].get("dir")
        if where is not None:  # a part of the bound scope
            where = S.norm(where)
            if attached is None or where is None or not S.within(where, attached["prefix"]):
                return P.refused("out_of_scope")
            attached = {**attached, "prefix": where}
        rt: SandboxBackend = runtime.backend("sandbox", "entelia_sandbox.runtimes:LocalRuntime")
        try:
            return P.ok(rt.run(job["req"]["argv"], attached, tag=[job["via"], job["key"]]))
        except NotAttachable:  # refused before anything ran
            return P.refused("not_attachable")
