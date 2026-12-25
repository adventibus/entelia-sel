"""Subagents (docs/spec/agent.md §5.7): one-shot Agents, each with a registry of its own that holds only what it may use,
a workspace narrowed by the Workspace and an Auth end derived by Auth. Never an end of the parent's.

A subagent's unknown effects come back with its answer, with the channels to settle them: they are ours then."""

from __future__ import annotations

from typing import Any

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, TransitionContext
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Service

from . import harness
from .discovery import result_of
from .harness import limits, subagent_type
from .state import AgentState, Child, For, Stage, Unknown, number
from .tools import result, roomy

MAKING = (Stage.PROVISION, Stage.NARROW, Stage.DERIVE, Stage.START)
DUE: dict[Stage, str] = {Stage.PROVISION: For.PROVISION, Stage.NARROW: For.NARROW, Stage.DERIVE: For.DERIVE, Stage.REST: For.REST}


class Children(Service[AgentState]):
    def advance_children(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        for name, c in self.paced(ctx, sorted(s.children.items(), key=lambda x: number(x[0])), lambda x: 4 * bounds.SMALL + bounds.size(x[1].task)):
            if c.stage in MAKING and not c.waiting and (c.stop or c.stage is Stage.PROVISION and self.no_agents(s)):
                self.give_up(ctx, name, c)
            elif c.stage in DUE and not c.waiting:
                self.ask_for(ctx, name, c)
            elif c.stage is Stage.START and self.startable(ctx, c):
                self.start_child(ctx, name, c)
            elif c.stage is Stage.RUN and c.stop and not c.told and self.there(ctx, c.end):
                c.told = True               # not ``stop``: a task it has not begun would still be done
                self.call(ctx, self.end(c), {"op": "close"}, For.TELL, name)
            elif c.stage is Stage.RETURN and ctx.owns(self.end(c).dual) and all(x.to != c.end for x in s.calls.values()):
                if c.registry is not None and self.there(ctx, c.registry):
                    ctx.send(c.registry, P.Stop())
                del s.children[name]        # it has ended: ``close_returned`` does the rest

    @staticmethod
    def end(c: Child) -> Endpoint:
        assert c.end is not None, "from NARROW on"
        return c.end

    @staticmethod
    def no_agents(s: AgentState) -> bool:
        agents = harness.agents_provider(s)
        return agents is None or agents in s.missing

    def give_up(self, ctx: TransitionContext[AgentState], name: str, c: Child) -> None:
        """Before it was given its task. One that exists already is told to close, and its end comes back."""
        s = ctx.state
        if name in s.work:
            result(s, name, P.refused("stopped" if c.stop else "no_agents"))
        for e in (c.files, c.auth):
            if e is not None and self.there(ctx, e):
                ctx.transfer(e, via=e)      # to the service that made it
        if c.end is None:
            del s.children[name]
            return
        c.files = c.auth = None
        c.stage = Stage.RETURN
        if self.there(ctx, c.end):
            self.call(ctx, c.end, {"op": "close"}, For.TELL, name)

    def ask_for(self, ctx: TransitionContext[AgentState], name: str, c: Child) -> None:
        """What its stage needs, if whoever gives it is here."""
        s = ctx.state
        req: dict[str, Any]
        match c.stage:
            case Stage.PROVISION:
                to, req = s.tools.get(harness.agents_provider(s) or ""), self.definition(s)
            case Stage.NARROW:              # a new end within ``prefix``, made by the Workspace (SEL11 W1)
                to, req = s.tools.get("workspace"), {"op": "narrow", "prefix": c.prefix, "mode": "rw" if c.write else "r"}
            case Stage.DERIVE:              # bound to the same principal, for the services of the tools it may use (SEL9)
                to, req = s.tools.get("auth"), {"op": "derive"}
                if c.allow is not None:
                    req["resources"] = sorted({n.split("__")[0] for n in c.allow})
            case _:
                to, req = c.end, {"op": "unresolved"}
        if to is not None and ctx.owns(to):
            c.waiting = True
            self.call(ctx, to, req, DUE[c.stage], name)

    @staticmethod
    def definition(s: AgentState) -> dict:
        """A one-shot Agent, one level shallower. Its calls stay gated: it cannot ask, so only an approved plan's run."""
        lim = limits(s)
        planned = s.plan.tools if s.plan is not None and s.turn is not None and s.plan.turn == s.turn.seq else []
        return {"op": "prov", "type": subagent_type(s), "def": {
            "model_source": s.model_source, "limits": {**lim, "depth": max(lim["depth"] - 1, 0)}, "once": True,
            **({"approve": s.approve, "preapproved": sorted({*s.preapproved, *planned})} if s.approve else {})}}

    @staticmethod
    def startable(ctx: TransitionContext[AgentState], c: Child) -> bool:
        """Its ends are here, and every service its registry will hold is either here or known missing."""
        s = ctx.state
        return roomy(s) and ctx.owns(c.end) and ctx.owns(c.files) and ctx.owns(s.tools.get(harness.child_model(s)[1])) \
            and all(n in s.tools or n in s.missing for n in harness.child_services(s, c.allow))

    def start_child(self, ctx: TransitionContext[AgentState], name: str, c: Child) -> None:
        """One commit: its own registry with new ends to the services it may use, a new end to that as its environment
        (C6.1), its workspace and its Auth end, and its task. From here on it exists whatever happens to us."""
        s, end = ctx.state, self.end(c)
        ctx.commit()
        model, key = harness.child_model(s)
        of = {model: key, **{n: n for n in harness.child_services(s, c.allow) if ctx.owns(s.tools.get(n))}}
        given = {n: ctx.duplicate(s.tools[k]) for n, k in of.items()}
        table = {n: {"end": P.ref(e), "desc": s.services.get(n)} for n, e in given.items()}
        c.registry = ctx.spawn("std.registry", lambda me: {"table": table, "admins": [P.ref(me)]})
        for e in given.values():
            ctx.transfer(e, via=c.registry)
        env = ctx.duplicate(c.registry)
        ctx.transfer(env, via=end)
        ctx.send(end, P.Env(ep=P.ref(env)))
        tools = {n: e for n, e in (("workspace", c.files), ("auth", c.auth)) if e is not None}
        for e in tools.values():
            ctx.transfer(e, via=end)
        req = {"op": "task", "text": c.task, "tools": {n: P.ref(e) for n, e in tools.items()},
               **({"descs": {"workspace": s.descs["workspace"]}} if "workspace" in s.descs else {}),
               **({"allow": c.allow} if c.allow is not None else {})}
        c.stage, c.files, c.auth = Stage.RUN, None, None
        self.call(ctx, end, req, For.TASK, name)

    # ---- what they answer -------------------------------------------------------------------------------------------

    def child_answered(self, ctx: HandlerContext[AgentState], name: str, out: dict) -> None:
        s = ctx.state
        c, end = s.children[name], P.ep(P.ok_end(out))
        c.waiting = False
        match c.stage:
            case Stage.PROVISION if ctx.owns(end):
                c.end, c.stage = end, Stage.NARROW
            case Stage.PROVISION:
                del s.children[name]
                self.child_failed(s, name, out)
            case Stage.NARROW if ctx.owns(end):
                c.files, c.stage = end, Stage.DERIVE if ctx.owns(s.tools.get("auth")) else Stage.START
            case Stage.DERIVE if ctx.owns(end):
                c.auth, c.stage = end, Stage.START
            case Stage.NARROW | Stage.DERIVE:
                c.stop = True               # it exists already: it is told to close
                self.child_failed(s, name, out)
            case Stage.RUN:                 # its answer is the tool's result; the channels in it are for us, not for the Model
                c.stage = Stage.REST if self.inherit(ctx, out) else Stage.RETURN
                if name in s.work:
                    result(s, name, {"ok": {k: v for k, v in out["ok"].items() if k not in ("resolvers", "more")}} if result_of(out) else out)
            case Stage.REST:
                c.stage = Stage.REST if self.inherit(ctx, out) else Stage.RETURN

    @staticmethod
    def child_failed(s: AgentState, name: str, out: dict) -> None:
        if name in s.work:
            result(s, name, out)

    @staticmethod
    def inherit(ctx: HandlerContext[AgentState], out: dict) -> bool:
        """Its unknown effects, and the channels to settle them, are ours now. Whether it has more."""
        s, said = ctx.state, result_of(out)
        known = {u.call_id for u in s.uncertain if u.call_id}
        for u in said["uncertain"] if isinstance(said.get("uncertain"), list) else []:
            if isinstance(u, dict) and isinstance(u.get("tool"), str) and u.get("call_id") not in known:
                digest = u.get("digest")
                s.uncertain.append(Unknown(u["tool"], u.get("req"), digest if isinstance(digest, str) else "",
                                           u["call_id"] if isinstance(u.get("call_id"), str) else None))
        for r in said["resolvers"] if isinstance(said.get("resolvers"), list) else []:
            end, calls = (P.ep(r.get("ep")), r.get("calls")) if isinstance(r, dict) else (None, None)
            if ctx.owns(end) and isinstance(calls, list):
                for x in s.uncertain:
                    if x.call_id and x.call_id in calls:
                        x.end = end
        return bool(said.get("more"))
