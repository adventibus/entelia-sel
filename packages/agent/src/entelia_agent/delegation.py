"""Delegation (docs/spec/agent.md §5.7): one-shot subagents with narrowed and derived ends."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, Fragment, handle, transition
from entelia_std import protocol as P
from entelia_std.fragments import Caller

from . import harness
from .harness import limits
from .shared import CALLS, EV, echo, env_ready, held, result, sub_where


def startable(g: Any, v: dict) -> bool:
    """A subagent ready to start: its ends ours, and every service its registry will hold either
    held or known missing."""
    return v["st"] == "start" and harness.roomy(g) and g.owns(P.ep(v["end"])) and g.owns(P.ep(v["ws"])) \
        and harness.child_model(g.state)[1] in g.state.tools \
        and all(n in g.state.tools or n in g.state.missing for n in harness.child_services(g.state, v["allow"]))


def retired(g: Any, r: Any) -> bool:
    """A child registry's spawn channel with both ends ours and nothing unread."""
    end = P.ep(r)
    return g.owns(end) and g.owns(end.dual) and not len(g.view.endpoints[end]) \
        and not len(g.view.endpoints[end.dual])


def reclaimable(g: Any, v: dict) -> bool:
    """A subagent that has ended: both ends of its channel ours, nothing unread on them."""
    end = P.ep(v.get("end"))
    return v["st"] == "wait" and end is not None and g.owns(end) and g.owns(end.dual) \
        and not len(g.view.endpoints[end]) and not len(g.view.endpoints[end.dual]) \
        and not any(c["via"] == v["end"] for c in g.state.calls)


class Delegation(Fragment):
    writes = ("subagents", "invocations", "events", "next_seq", "retiring", *CALLS)

    @handle(P.Call, when=lambda c, m: echo(c))
    def returned_call(self, c: Any, m: P.Call) -> None:
        """Our own call to a subagent, unread when it returned its end: read and dropped."""

    @transition(moves={"subagents": [("due", ABSENT)], "invocations": [("delegated", ABSENT)], "events": EV},
                when=lambda g: sub_where(g, lambda v: v["st"] == "due" and (
                    v.get("stop") or harness.agents_provider(g.state) in g.state.missing)) is not None)
    def cancel(self, tx: Any) -> None:
        s = tx.state
        k = sub_where(tx, lambda v: v["st"] == "due" and (v.get("stop") or harness.agents_provider(s) in s.missing))
        del s.subagents[k]
        inv = s.invocations.pop(k)
        result(s, inv["cid"], P.refused("stopped" if s.closing or s.turn is None else "no_agents"))

    @transition(moves={"subagents": [("due", "prov")]},
                when=lambda g: sub_where(g, lambda v: v["st"] == "due" and not v.get("stop")) is not None
                and harness.agents_provider(g.state) is not None
                and held(g, harness.agents_provider(g.state)) is not None)
    def provision(self, tx: Any) -> None:
        """A one-shot Agent from the subagents' provider, one level shallower."""
        s = tx.state
        k = sub_where(tx, lambda v: v["st"] == "due" and not v.get("stop"))
        s.subagents[k]["st"] = "prov"
        lim = limits(s)
        approve = {"approve": s.approve, "preapproved": sorted({*s.preapproved, *(
            s.plan_ok["tools"] if isinstance(s.plan_ok, dict) and s.turn and s.plan_ok["turn"] == s.turn["seq"] else [])})} \
            if s.approve else {}  # its risky calls stay gated: it cannot ask, so only the approved plan's run
        Caller.send(tx, held(tx, harness.agents_provider(s)), {"op": "prov", "type": "std.agent", "def": {
            "model_source": s.model_source, "limits": {**lim, "depth": max(lim["depth"] - 1, 0)}, "once": True,
            **approve}}, "dlg.prov", sub=k)

    @handle(P.Reply, when=Caller.replies("dlg.prov"),
            moves={"subagents": [("prov", "narrow"), ("prov", ABSENT)], "invocations": [("delegated", ABSENT)],
                   "events": EV})
    def provisioned(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        end = P.ep(P.ok_end(m.out))
        if c.owns(end):
            s.subagents[call["sub"]].update(st="narrow", end=P.ref(end))
            return
        del s.subagents[call["sub"]]
        result(s, s.invocations.pop(call["sub"])["cid"], m.out)

    @transition(moves={"subagents": [("narrow", "narrowing")]},
                when=lambda g: held(g, "workspace") is not None
                and sub_where(g, lambda v: v["st"] == "narrow") is not None)
    def narrow(self, tx: Any) -> None:
        """A new end of the workspace, within ``prefix``, made by the Workspace (SEL11 W1)."""
        k = sub_where(tx, lambda v: v["st"] == "narrow")
        v = tx.state.subagents[k]
        v["st"] = "narrowing"
        Caller.send(tx, held(tx, "workspace"), {"op": "narrow", "prefix": v["prefix"], "mode": "rw" if v["write"] else "r"},
                    "dlg.narrow", sub=k)

    @handle(P.Reply, when=Caller.replies("dlg.narrow"),
            moves={"subagents": [("narrowing", "derive"), ("narrowing", "start"), ("narrowing", "abort")],
                   "invocations": [("delegated", ABSENT)], "events": EV})
    def narrowed(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        v, end = s.subagents[call["sub"]], P.ep(P.ok_end(m.out))
        if c.owns(end):
            v.update(st="derive" if held(c, "auth") is not None else "start", ws=P.ref(end))
            return
        v["st"] = "abort"  # the child exists: it is told to close, and its end comes back
        result(s, s.invocations.pop(call["sub"])["cid"], m.out)

    @transition(moves={"subagents": [("derive", "deriving")]},
                when=lambda g: held(g, "auth") is not None
                and sub_where(g, lambda v: v["st"] == "derive") is not None)
    def derive(self, tx: Any) -> None:
        """A new Auth end bound to the same principal, made by Auth (``derive``, SEL9), restricted to
        the services ``allow`` names: the child's MCP calls get credentials by reference as the
        parent's do, never through the parent's end, and only for those services."""
        k = sub_where(tx, lambda v: v["st"] == "derive")
        v = tx.state.subagents[k]
        v["st"] = "deriving"
        req: dict = {"op": "derive"}
        if v["allow"] is not None:  # restricted to the services of the tools the parent named
            req["resources"] = sorted({n.split("__")[0] for n in v["allow"]})
        Caller.send(tx, held(tx, "auth"), req, "dlg.derive", sub=k)

    @handle(P.Reply, when=Caller.replies("dlg.derive"),
            moves={"subagents": [("deriving", "start"), ("deriving", "abort")], "invocations": [("delegated", ABSENT)],
                   "events": EV})
    def derived(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        v, end = s.subagents[call["sub"]], P.ep(P.ok_end(m.out))
        if c.owns(end):
            v.update(st="start", auth=P.ref(end))
            return
        v["st"] = "abort"  # the child exists: it is told to close (the narrowed end stays ours: Returned)
        result(s, s.invocations.pop(call["sub"])["cid"], m.out)

    @transition(moves={"subagents": [("start", "run")]},
                when=lambda g: env_ready(g) and sub_where(g, lambda v: startable(g, v)) is not None)
    def start(self, tx: Any) -> None:
        """One commit: the child's own registry spawned with new ends to the services it may use
        (§5.7), a new end to it delivered as the child's environment (C6.1), the narrowed
        workspace and the derived Auth end transferred, and the task."""
        s = tx.state
        k = sub_where(tx, lambda v: startable(tx, v))
        v = s.subagents[k]
        g, ws = P.ep(v["end"]), P.ep(v["ws"])
        name, key = harness.child_model(s)
        names = {name: key, **{n: n for n in harness.child_services(s, v["allow"]) if n in s.tools}}
        given = {n: tx.dup(P.ep(s.tools[key])) for n, key in names.items()}
        table = [[n, P.ref(e), "dup"] for n, e in given.items()]
        desc = {n: s.services[n] for n in given if n in s.services}
        rc = tx.spawn("std.registry", lambda ends: {"D": table, "desc": desc, "admins": [P.ref(ends.spawn)]})
        for e in given.values():
            tx.xfer(e, rc)
        v["reg"] = P.ref(rc)
        f = tx.dup(rc)
        tx.xfer(f, g)
        tx.send(g, P.Env(ep=P.ref(f)))
        tx.xfer(ws, g)
        tools = {"workspace": v["ws"]}
        if v.get("auth") is not None:
            tx.xfer(P.ep(v["auth"]), g)
            tools["auth"] = v["auth"]
        v["st"] = "run"
        req = {"op": "task", "text": v["task"], "tools": tools}
        if "workspace" in s.descs:
            req["descs"] = {"workspace": s.descs["workspace"]}
        if v["allow"] is not None:
            req["allow"] = v["allow"]
        Caller.send(tx, g, req, "dlg.task", sub=k)

    @handle(P.Reply, when=Caller.replies("dlg.task"),
            moves={"subagents": [("run", "wait")], "invocations": [("delegated", ABSENT)], "events": EV})
    def delegated(self, c: Any, m: P.Reply) -> None:
        """The child's answer is the tool's result; the child then ends and returns its end."""
        s, call = c.state, Caller.take(c, m)
        s.subagents[call["sub"]]["st"] = "wait"
        inv = s.invocations.pop(call["sub"], None)
        if inv is not None:
            result(s, inv["cid"], m.out)

    @transition(moves={"subagents": [("abort", "wait")]},
                when=lambda g: sub_where(g, lambda v: v["st"] == "abort" and g.owns(P.ep(v["end"]))) is not None)
    def abort(self, tx: Any) -> None:
        k = sub_where(tx, lambda v: v["st"] == "abort" and tx.owns(P.ep(v["end"])))
        tx.state.subagents[k]["st"] = "wait"
        Caller.send(tx, P.ep(tx.state.subagents[k]["end"]), {"op": "close"}, "dlg.ack", sub=k)

    @transition(when=lambda g: sub_where(g, lambda v: v["st"] == "run" and (v.get("stop") or g.state.closing)
                                         and not v.get("told") and g.owns(P.ep(v["end"]))) is not None)
    def tell(self, tx: Any) -> None:
        """A Stop or Close passed on to a running child."""
        s = tx.state
        k = sub_where(tx, lambda v: v["st"] == "run" and (v.get("stop") or s.closing) and not v.get("told")
                      and tx.owns(P.ep(v["end"])))
        s.subagents[k]["told"] = True
        Caller.send(tx, P.ep(s.subagents[k]["end"]), {"op": "close" if s.closing else "stop"}, "dlg.ack", sub=k)

    @handle(P.Reply, when=Caller.replies("dlg.ack"))
    def acknowledged(self, c: Any, m: P.Reply) -> None:
        Caller.take(c, m)

    @transition(moves={"subagents": [("wait", ABSENT)]},
                when=lambda g: sub_where(g, lambda v: reclaimable(g, v)) is not None)
    def reclaim(self, tx: Any) -> None:
        """The child's channel closed; its own registry, if made, is told to stop (§5.7)."""
        k = sub_where(tx, lambda v: reclaimable(tx, v))
        v = tx.state.subagents.pop(k)
        tx.close(P.ep(v["end"]))
        if v.get("reg") is not None and tx.owns(P.ep(v["reg"])):
            tx.send(P.ep(v["reg"]), P.Stop())
            tx.state.retiring.append(v["reg"])

    @transition(when=lambda g: any(retired(g, r) for r in g.state.retiring))
    def close_registry(self, tx: Any) -> None:
        """A stopped child registry returned its spawn end: the channel is closed."""
        r = next(r for r in tx.state.retiring if retired(tx, r))
        tx.state.retiring.remove(r)
        tx.close(P.ep(r))
