"""Sandbox (SEL12): command execution for one session, bound once to its Workspace end."""

from __future__ import annotations

from typing import Any

from entelia import Endpoint
from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std import scope as S
from entelia_std.tool import ToolService, ToolState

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

    def serve(self, tx: Any, job: dict) -> None:
        req, s = job["req"], tx.state
        if "attached" in job:  # the attach reply came: the intent, introduced by this transition
            if self.recorded(s, job) is not None:  # the same call read twice (SEL4 T0)
                return super().serve(tx, {k: job[k] for k in ("via", "key", "req")})
            return self.intend(tx, {k: job[k] for k in ("via", "key", "req")}, attached=job["attached"])
        if self.recorded(s, job) is not None:
            return super().serve(tx, job)
        if req["op"] == "bind":
            ws = req.get("ws")
            if s.ws is not None or not isinstance(ws, dict) or not tx.owns(P.ep(ws)):
                return self.answer(tx, job, P.refused("not_bindable"))
            s.ws = P.ep(ws)
            return self.done(tx, job, P.ok())
        argv, where = req.get("argv"), req.get("dir")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv) \
                or not (where is None or isinstance(where, str)):
            return self.answer(tx, job, P.refused("bad_request"))
        if s.ws is None or not tx.owns(s.ws):
            return self.answer(tx, job, P.refused("unbound"))
        if self.attaching(s, job):
            return None  # the same call again while its attach is outstanding: answered once
        self.send_call(tx, s.ws, {"op": "attach"}, job=job)

    @staticmethod
    def attaching(s: SandboxState, job: dict) -> bool:
        same = lambda j: j is not None and (j["via"], j["key"]) == (job["via"], job["key"])  # noqa: E731
        return any(same(c.get("job")) for c in s.calls) or any(same(w) for w in s.work if "attached" in w)

    def on_reply(self, c: Any, call: dict, m: P.Reply) -> None:
        """The attach reply is queued as work; the intent is recorded by a transition, never at
        intake: intake and a transition share a commit, and the invocation must come in a commit
        after the one that introduced the intent (H_NR)."""
        job = call.get("job")
        if job is None:
            return
        if P.outcome(m.out) != "ok":
            c.state.work.append({**job, "out": P.refused("attach_failed")})
        else:
            c.state.work.append({**job, "attached": m.out["ok"]})

    def invoke(self, s: ToolState, job: dict) -> dict:
        attached, where = job.get("attached"), job["req"].get("dir")
        if where is not None:  # a part of the bound scope
            where = S.norm(where)
            if attached is None or where is None or not S.within(where, attached["prefix"]):
                return P.refused("out_of_scope")
            attached = {**attached, "prefix": where}
        rt: SandboxBackend = runtime.backend("sandbox", "entelia_sandbox.runtimes:LocalRuntime")
        return P.ok(rt.run(job["req"]["argv"], attached, tag=[job["via"], job["key"]]))
