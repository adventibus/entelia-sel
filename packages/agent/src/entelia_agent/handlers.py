"""The Agent's handlers (agent.md II.3, H1–H51): each validates a message, interprets it, and changes the state only.
What must be sent, given back or closed because of it is recorded here and done by a state function (``agent.py``)."""

from __future__ import annotations

import json
from typing import Any

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, handle
from entelia_std import bounds, resolution
from entelia_std import protocol as P
from entelia_std.keyed import Answer, Job, Service

from . import flows as F
from . import harness as H
from .state import P_, QUESTIONS, USE, AgentState, Approval, Child, Closer, Narrow, Offer, Phase, Relay, Return, Skill, Started

# Answers to these purposes, once their call is past its deadline (``abandoned``), are not current: dropped, their ends
# given back (II.3). The others take an abandoned answer as their rows say (a late tool result, a late end released,
# a relayed answer passed on, a late credential kept, an ``uncertain`` with an effect kept).
NOT_CURRENT = (P_.DESCRIBE, P_.LIST, P_.REG_LIST, P_.PROJECT, P_.SKILL_LOCATE, P_.SKILL_INDEX, P_.SKILL_BODY)
CREDENTIALS = 32                            # credential references kept (II.4)

OPS = frozenset({"task", "message", "steer", "stop", "configure", "instruct", "inspect", "offer_tool", "withdraw_tool",
                 "refresh", "resolve", "unresolved", "narrow", "close", "ask"})
RIGHT = {"task": "converse", "message": "converse", "steer": "converse", "stop": "converse", "refresh": "converse",
         "configure": "configure", "inspect": "observe", "offer_tool": "offer", "withdraw_tool": "offer", "resolve": "settle",
         "close": "manage", "narrow": "manage", "instruct": "admin", "ask": "relay", "unresolved": None}
LIVE_ONLY = ("task", "message", "steer", "configure", "instruct", "offer_tool", "withdraw_tool", "refresh", "narrow", "ask")
RECORDS = 32                                # answers kept per end (II.3.2)


class Ended(P.StdMessage, tag="ended"):     # I.4.6: what a helper would have answered ``close``, after a ``Stop``
    unknown: Any = None
    resolvers: Any = None
    more: Any = None
    leftovers: Any = None


def keyof(k: Any) -> str:
    return json.dumps(k)


def live(s: AgentState) -> bool:
    return s.phase not in (Phase.CLOSING, Phase.ENDED) and s.closer is None


def jobs(s: AgentState) -> list[Job]:
    """Every request read and not answered yet (the ``same key being served`` check, H4)."""
    out = [*s.inbox, *s.askers, *(n.job for n in s.narrows), *(r.job for r in s.relayed.values()),
           *(u.resolving for u in s.unsettled if u.resolving is not None)]
    if s.turn is not None:
        out.append(s.turn.job)
    if s.refresh is not None:
        out.append(s.refresh.job)
    if s.closer is not None:
        out += [j for j in (s.closer.job, s.closer.task) if j is not None]
    return out


def ends_in(req: Any) -> list[Endpoint]:
    """The ends a request names (transferred with it)."""
    out = []
    if isinstance(req, dict):
        e = P.ep(req) if set(req) == {"chan", "sign"} else None
        if e is not None:
            return [e]
        for v in req.values():
            out += ends_in(v)
    elif isinstance(req, list):
        for v in req:
            out += ends_in(v)
    return out


class Handlers(Service[AgentState]):
    OPS = OPS

    # ---- creation: who holds what (I.2, I.3.1), done once, before the first message is taken --------------------------

    def started_up(self, ctx: Any) -> None:
        s = ctx.state
        if s.started_up:
            return
        s.started_up = True
        named = set(s.bindings.values()) | set(s.tools.values()) | ({P.ep(P.env_ref(s.env))} if P.env_kind(s.env) == "endpoint" else set())
        if s.owner is not None:
            creators = [s.owner]
        elif P.env_kind(s.env) == "pending":
            creators = [P.ep(s.env["pending"])]
        else:
            creators = sorted((e for e in ctx.view.endpoints if e not in named), key=str)
        mode = H.admin_mode(s)
        for e in creators:
            s.rights[e] = sorted({*USE, *(["admin"] if mode == "owner" else []), *(["handover"] if s.handover == "creator" else [])})
        s.handover_ep = creators[0] if s.handover == "creator" and creators else None
        s.admin_due, s.handover_due = mode == "separate", s.handover == "separate"
        s.instr_rev = [1, 1]
        s.timing = H.timing(s)                                          # the policy defaults, committed (README §8a)
        for role, e in sorted(s.bindings.items()):
            if ctx.owns(e):
                F.bind(s, role, e, delegation=s.delegation.get(role, "none"))
        for name, e in sorted(s.tools.items()):        # I.4.7: a session target's ends, each as its creator delegates it
            role = F.role_of(s, name)
            if ctx.owns(e) and role not in s.active_bindings:
                F.bind(s, role, e, delegation=s.delegation.get(name, "none"))
        if P.env_kind(s.env) == "endpoint" and ctx.owns(P.ep(P.env_ref(s.env))) and "registry" not in s.active_bindings:
            F.bind(s, "registry", P.ep(P.env_ref(s.env)))
        self.wanted_at_start(s)

    @staticmethod
    def wanted_at_start(s: AgentState) -> None:
        """Roles to be had later: ``model`` (and ``lookups``) by name through the Registry; the archive by a narrowed end of
        the Workspace at ``home``."""
        registry = "registry" in s.active_bindings or P.env_kind(s.env) == "pending"
        names = {"model": "model", **s.lookups} if registry else dict(s.lookups)
        for role, name in sorted(names.items()):
            if role not in s.active_bindings and isinstance(name, str):
                F.bind(s, role, None, "WANTED", name=name)
        if "model" not in s.active_bindings:
            s.init_failed = "no model"
        if s.home and H.features(s)["archive"] and "archive" not in s.active_bindings and "workspace" in s.active_bindings:
            F.bind(s, "archive", None, "WANTED", name="narrow")

    # ---- what arrives: calls (shared steps of II.4, then each operation's row) ---------------------------------------

    @handle(P.Call)
    def on_call(self, ctx: HandlerContext[AgentState], m: Any) -> None:
        self.started_up(ctx)
        s, via = ctx.state, ctx.via
        assert via is not None
        if not P.is_call(m):                                            # H1
            s.strays += 1
            return
        if ctx.owns(via.dual):                                          # R12: our own call, returned unread
            mine = s.calls.get(m.key)
            if mine is not None and (mine.to, mine.req) == (via.dual, m.req):
                self.settled(ctx, m.key, P.refused("returned"))
            return
        job, op = Job(via, m.key, m.req), m.req["op"]
        rec = s.records.get(via, {}).get(keyof(m.key))
        if rec is not None:                                             # H3, conflict
            return self.queue(s, job, rec["out"] if rec["req"] == H.input_digest(m.req) else P.refused("conflict"))
        if any(j.via == via and j.key == m.key for j in jobs(s)) or any(a.job.via == via and a.job.key == m.key for a in s.answers):
            return ctx.defer()                                          # H4: being served
        # what will be recorded for this end: its records, the answers queued and the requests being served
        kept = len(s.records.get(via, {})) + sum(a.job.via == via for a in s.answers) + sum(j.via == via for j in jobs(s))
        if kept >= RECORDS:
            return ctx.defer()                                          # H4: no room until a release
        if type(m.key) is int and kept + sum(P.is_call(c) and type(c.key) is int and c.key < m.key
                                             for c in ctx.view.messages(via, P.Call)) >= RECORDS:
            return ctx.defer()                                          # H4: the earlier keys take the room first: a caller
            #                                                             releases none while one below it is open (README §1)
        if bounds.size(m.req) + bounds.answer() > bounds.message():
            return self.queue(s, job, P.refused("too_large"))
        if op not in OPS:
            return self.queue(s, job, P.refused("unknown_op"))
        right = RIGHT[op]
        if right is not None and via not in s.rights:
            return self.refuse(ctx, job, "unbound")
        if right is not None and right not in s.rights[via]:
            return self.refuse(ctx, job, "not_permitted")
        if op in LIVE_ONLY and not live(s) and op != "task":
            return self.refuse(ctx, job, "closed")
        getattr(self, f"op_{op}")(ctx, job)

    def queue(self, s: AgentState, job: Job, out: dict) -> None:
        s.answers.append(Answer(job, out))

    def refuse(self, ctx: Any, job: Job, why: str) -> None:
        """A refusal; the ends the request carried go back to its sender with it (I.2.3)."""
        for e in ends_in(job.req):
            if ctx.owns(e):
                ctx.state.returns.append(Return(e, job.via))
        self.queue(ctx.state, job, P.refused(why))

    # H5, H6
    def op_task(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s, req = ctx.state, job.req
        why = self.message_error(s, req) or self.bindings_error(ctx, req) \
            or (None if isinstance(req.get("allow"), list | None) and all(isinstance(n, str) for n in req.get("allow") or []) else "bad_request")
        if why is None and not live(s):
            why = "closed"
        if why is None and (s.turn is not None or s.inbox or s.turns):
            why = "busy"
        if why is not None:
            self.refuse(ctx, job, why)
            if live(s) and s.next_seq == 0 and not s.unsettled and not s.inbox and s.turn is None:
                s.closer = Closer()                                     # the refused one-shot task ends the Agent
            return
        s.once = True
        if isinstance(req.get("allow"), list):
            s.allow = list(req["allow"])
        self.take_bindings(ctx, req.get("bindings") or {})
        s.inbox.append(job)

    @staticmethod
    def message_error(s: AgentState, req: dict) -> str | None:
        text, inp = req.get("text"), req.get("input")
        if (text is None and inp is None) or (text is not None and not isinstance(text, str)) or (inp is not None and not isinstance(inp, dict)):
            return "bad_request"
        if len(text or "") + len(json.dumps(inp, default=str) if inp is not None else "") > H.limits(s)["message_chars"]:
            return "too_long"
        return None

    @staticmethod
    def bindings_error(ctx: Any, req: dict) -> str | None:
        given = req.get("bindings")
        if given is None:
            return None
        if not isinstance(given, dict):
            return "bad_binding"
        for role, v in given.items():
            if v is None:
                continue
            ref = v.get("end") if isinstance(v, dict) and "end" in v else v
            if not isinstance(role, str) or not ctx.owns(P.ep(ref)):
                return "bad_binding"
            if isinstance(v, dict) and "delegation" in v and (not H.delegation_ok(v["delegation"])
                                                             or v["delegation"] == "same" and H.same_refusal(role, v.get("rule")) is not None):
                return "bad_contract: delegation"   # I.3.3: ``same`` only under its strict conditions, checked at bind
        return None

    def take_bindings(self, ctx: Any, given: dict) -> list[str]:
        """Binding changes (II.5.10) from ``task`` or ``configure``: the roles that release an end."""
        s, releasing = ctx.state, []
        for role, v in sorted(given.items()):
            old = s.active_bindings.get(role)
            if old is not None and s.held[old].end is not None:
                releasing.append(role)
            if v is None:
                if old is not None:
                    F.release(s, old)
                continue
            if isinstance(v, dict) and "end" in v:
                F.bind(s, role, P.ep(v["end"]), rule=v.get("rule"), delegation=v.get("delegation", "none"))
            else:
                F.bind(s, role, P.ep(v), delegation="same" if role == "model" else "none")
            if role == "model":
                s.init_failed = None
        return releasing

    # H7
    def op_message(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s = ctx.state
        why = self.message_error(s, job.req)
        if why is None and (len(s.inbox) >= H.limits(s)["inbox"] or bounds.size(s.to_value()) > bounds.state() // 2):
            why = "busy"
        if why is not None:
            return self.refuse(ctx, job, why)
        s.inbox.append(job)

    # H8
    def op_steer(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s, req = ctx.state, job.req
        if s.turn is None or s.turn.end is not None:
            return self.refuse(ctx, job, "no_turn")
        why = self.message_error(s, req)
        if why is not None:
            return self.refuse(ctx, job, why)
        apply = req.get("apply", "next")
        if apply not in ("now", "next"):
            return self.refuse(ctx, job, "bad_request")
        text = req.get("text") or json.dumps(req.get("input"), sort_keys=True, default=str)
        s.turn.steer = [*s.turn.steer, text]
        if apply == "now" and s.inference is not None:
            s.inference.obsolete = True
        self.queue(s, job, P.ok({"applied": apply}))

    # H9
    def op_stop(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        self.queue(ctx.state, job, P.ok({"stopped": F.stop_rules(ctx.state)}))

    # H10
    def op_configure(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s, req = ctx.state, job.req
        settings = req.get("settings") if isinstance(req.get("settings"), dict) else None
        if settings is not None:                                        # session-target/v1 (I.4.7)
            if "bindings" in settings:
                return self.refuse(ctx, job, "bad_request")
            req = {"op": "configure", **settings}
        why = self.configure_error(ctx, req)
        if why is not None:
            return self.refuse(ctx, job, why)
        changed = sorted(k for k in req if k not in ("op", "apply") and req[k] is not None or k in ("user_instructions", "disabled_skills"))
        changed = [k for k in changed if k in req]
        if "user_instructions" in req:
            s.user_instructions = req["user_instructions"] or ""
            s.instr_rev = [s.instr_rev[0], s.instr_rev[1] + 1]
            if req.get("apply") == "now" and s.inference is not None:
                s.inference.obsolete = True
        if "features" in req:
            s.features = {**s.features, **req["features"]}
            for t in s.tool_table.values():                             # tools of a feature off leave the next input (visible)
                pass
        if "approval" in req:
            s.approval = list(req["approval"])
        if "limits" in req:
            s.limits = {**s.limits, **req["limits"]}
        if "working_dir" in req:
            s.working_dir = req["working_dir"]
            F.invalidate(s, "instr.project", s.active_bindings.get("workspace"))
        if "disabled_skills" in req:
            before = set(s.disabled_skills)
            s.disabled_skills = list(req["disabled_skills"] or [])
            for n in sorted(set(s.disabled_skills) - before):
                k = s.skill_index.get(n)
                if k is not None and k.state == "LOADED":
                    k.state, k.body, k.body_version = "LISTED", None, None
                s.skill_notes.append(f"{n} (disabled)")
        releasing = self.take_bindings(ctx, req.get("bindings") or {})
        s.revision += 1 if changed else 0
        self.queue(s, job, P.ok({"revision": s.revision, "changed": changed, "releasing": releasing}))

    def configure_error(self, ctx: Any, req: dict) -> str | None:
        s = ctx.state
        known = {"op", "user_instructions", "features", "approval", "limits", "working_dir", "disabled_skills", "bindings", "apply"}
        if any(k not in known for k in req):
            return "bad_request"
        if "user_instructions" in req and not (req["user_instructions"] is None or isinstance(req["user_instructions"], str)):
            return "bad_request"
        if isinstance(req.get("user_instructions"), str) and len(req["user_instructions"]) > H.limits(s)["message_chars"]:
            return "too_long"
        f = req.get("features")
        if f is not None:
            if not isinstance(f, dict) or not all(isinstance(v, bool) for v in f.values()):
                return "bad_request"
            if any(k not in H.FEATURES for k in f):
                return "unknown_feature"
            if f.get("model") is False:
                return "required"
        if "approval" in req and not (isinstance(req["approval"], list) and all(isinstance(x, str) for x in req["approval"])):
            return "bad_request"
        lim = req.get("limits")
        if lim is not None:
            if not isinstance(lim, dict) or not all(k in H.LIMITS and type(v) is int and v >= 0 for k, v in lim.items()):
                return "bad_request"
            if any(v > H.ceilings()[k] for k, v in lim.items()):
                return "above_ceiling"
        if "working_dir" in req and not isinstance(req["working_dir"], str):
            return "bad_request"
        d = req.get("disabled_skills")
        if "disabled_skills" in req and d is not None and not (isinstance(d, list) and len(d) <= H.limits(s)["disabled_skills"]
                                                              and all(isinstance(x, str) for x in d)):
            return "bad_request"
        if req.get("apply", "next") not in ("now", "next"):
            return "bad_request"
        b = req.get("bindings")
        if b is not None:
            why = self.bindings_error(ctx, req)
            if why is not None:
                return why
            if "model" in b and b["model"] is None:
                return "required"
            for role, v in b.items():
                if role.startswith("listing:") and v is not None and isinstance(v, dict) and not isinstance(v.get("rule", {}), dict):
                    return "bad_binding"
        return None

    # H11
    def op_instruct(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s, req = ctx.state, job.req
        if not isinstance(req.get("system"), str) or req.get("apply", "next") not in ("now", "next"):
            return self.refuse(ctx, job, "bad_request")
        if len(req["system"]) > H.limits(s)["message_chars"]:
            return self.refuse(ctx, job, "too_long")
        s.system = req["system"]
        s.instr_rev = [s.instr_rev[0] + 1, s.instr_rev[1]]
        if req.get("apply") == "now" and s.inference is not None:
            s.inference.obsolete = True
        s.revision += 1
        self.queue(s, job, P.ok({"revision": s.revision}))

    # H12
    def op_inspect(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        req = job.req
        if "cursor" in req and not isinstance(req["cursor"], str) or "parts" in req and not isinstance(req["parts"], list):
            return self.refuse(ctx, job, "bad_request")
        self.queue(ctx.state, job, bounds.fit(P.ok(H.inspect(ctx.state, req)), bounds.answer(), ran=True))

    # H13
    def op_offer_tool(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s, o = ctx.state, job.req.get("offer")
        end = P.ep(o.get("endpoint")) if isinstance(o, dict) else None
        if not H.features(s)["tools"]:
            return self.refuse(ctx, job, "feature_off")
        if end is None or not ctx.owns(end):
            return self.refuse(ctx, job, "not_transferred")
        tools = o.get("tools")
        if not isinstance(o.get("source"), str) or type(o.get("revision")) is not int or o["revision"] < 1:
            return self.refuse(ctx, job, "bad_contract: offer")
        if not isinstance(tools, list) or not 1 <= len(tools) <= 32:
            return self.refuse(ctx, job, "bad_contract: tools")
        for e in tools:
            why = H.entry_error(e)
            if why is not None:
                return self.refuse(ctx, job, f"bad_contract: {why}")
        d = o.get("delegation", "none")
        if not H.delegation_ok(d) or d == "same" and H.same_refusal("offer:", entries=tools) is not None:
            return self.refuse(ctx, job, "bad_contract: delegation")    # I.3.3: checked when the offer is accepted
        prior = next((k for k, x in s.offers.items() if x.via == job.via and x.source == o["source"]), None)
        if (prior is None and o["revision"] != 1) or (prior is not None and o["revision"] != s.offers[prior].revision + 1):
            return self.refuse(ctx, job, "stale_revision")
        names = [e["name"] for e in tools]
        if any(H.reserved(n) for n in names):
            return self.refuse(ctx, job, "reserved_name")
        mine = set(s.offers[prior].tools) if prior is not None else set()
        if any(n in s.tool_table and n not in mine for n in names) or len(set(names)) != len(names):
            return self.refuse(ctx, job, "name_taken")
        if len(s.tool_table) - len(mine) + len(names) > H.limits(s)["tools"] or prior is None and len(s.offers) >= H.limits(s)["offers"]:
            return self.refuse(ctx, job, "too_many_tools")
        oid = prior or f"o{s.next_offer}"
        if prior is None:
            s.next_offer += 1
        role = f"offer:{oid}"
        old = s.offers.get(oid)
        same_end = old is not None and old.binding in s.held and s.held[old.binding].end == end
        if same_end:
            bid = old.binding
        else:
            bid = F.bind(s, role, end, delegation=o.get("delegation", "none"), offer=oid)
        follows = o.get("follows") if isinstance(o.get("follows"), str) else None
        s.offers[oid] = Offer(job.via, o["source"], o["revision"], bid, names, follows)
        F.register(s, bid, None, tools, role)
        s.revision += 1
        self.queue(s, job, P.ok({"offer": oid, "revision": o["revision"], "tools": names}))

    # H14
    def op_withdraw_tool(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s, req = ctx.state, job.req
        oid = next((k for k, x in s.offers.items() if x.via == job.via and x.source == req.get("source")), None)
        if oid is None:
            return self.refuse(ctx, job, "unknown_offer")
        o, names = s.offers[oid], req.get("names")
        gone = [n for n in o.tools if names is None or n in names]
        for n in gone:
            if n in s.tool_table:
                s.tool_table[n].hidden = "withdrawn"
        if all(s.tool_table.get(n) is None or s.tool_table[n].hidden == "withdrawn" for n in o.tools):
            F.release(s, o.binding)
        self.queue(s, job, P.ok({"withdrawn": gone, "open_calls": sum(p.binding == o.binding for p in s.pending.values())}))

    # H15
    def op_refresh(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s = ctx.state
        if len(s.inbox) >= H.limits(s)["inbox"]:
            return ctx.defer()
        s.inbox.append(job)

    # H16
    def op_resolve(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s, req = ctx.state, job.req
        if not resolution.well_formed(req) or not isinstance(req.get("by"), str) or bounds.size(req) > bounds.RESOLUTION - bounds.SMALL:
            return self.refuse(ctx, job, "bad_request")
        u = next((u for u in s.unsettled if u.call_id == req["call_id"]), None)
        if req["call_id"] in s.settled or u is not None and u.decision is not None:
            return self.refuse(ctx, job, "already_resolved")
        if u is None or u.given:
            return self.refuse(ctx, job, "unknown_effect")
        if not live(s) and u.end is not None and not u.end_refused and u.given:
            return self.refuse(ctx, job, "closed")
        if u.resolving is not None or any(p.effect == u.call_id for p in s.pending.values() if p.purpose in (P_.CHECK, P_.RECORD)):
            return ctx.defer()
        u.resolving, u.next = job, "CHECK"

    # H17
    def op_unresolved(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s = ctx.state
        if s.heir is None or s.heir != job.via:
            return self.refuse(ctx, job, "not_yours")
        if s.phase is Phase.ENDED:                                      # nothing is left (invariant 24)
            return self.queue(s, job, P.ok({"unknown": [], "more": False}))
        if len(s.askers) >= 8:
            return ctx.defer()
        s.askers.append(job)

    # H18
    def op_narrow(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s, asked = ctx.state, job.req.get("rights")
        if not isinstance(asked, list) or not all(isinstance(r, str) for r in asked):
            return self.refuse(ctx, job, "bad_request")
        if "handover" in asked or not set(asked) <= set(s.rights.get(job.via, [])):
            return self.refuse(ctx, job, "wider")
        if len(s.narrows) >= 8 or len(s.rights) >= H.limits(s)["ends"]:
            return ctx.defer()
        s.narrows.append(Narrow(job, sorted(set(asked))))

    # H19
    def op_close(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s = ctx.state
        if s.closer is not None and s.closer.job is not None:
            return self.refuse(ctx, job, "closing")
        if s.last_sent:
            return self.refuse(ctx, job, "closed")
        if s.closer is None:
            s.closer = Closer()
        s.closer.job = job
        self.closing_rules(s)

    def closing_rules(self, s: AgentState) -> None:
        """H19, H22: the running turn stopped; every started command due; every helper ``close_due``; every open question
        (the Model's own ``ask``s through ``interaction`` included, C6) and relayed ``ask`` to ``withdrawals``; a relayed
        ``ask`` not yet passed on refused ``withdrawn`` (C7)."""
        if s.turn is not None and s.turn.end is None:
            s.turn.stopped = True
            if s.inference is not None:
                s.inference.obsolete = True
            if any(w.turn == s.turn.seq for w in s.work.values()):
                F.stop_work(s, s.turn.seq)
        for x in s.started:
            x.due = True
        for c in s.helpers.values():
            if c.status not in ("ENDED", "GIVEN_UP") and c.close is None:
                c.close_due = True
        for k, p in s.pending.items():
            mine = p.purpose == P_.INVOKE and p.binding is not None and p.binding in s.held \
                and s.held[p.binding].role == "interaction"
            if (p.purpose in QUESTIONS or mine) and k not in s.withdrawals:
                s.withdrawals.append(k)
        for k, r in list(s.relayed.items()):
            if r.call is None:
                del s.relayed[k]
                self.queue(s, r.job, P.refused("withdrawn"))

    # H20
    def op_ask(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s = ctx.state
        helper = s.relay_ends.get(job.via)
        if helper is None or helper not in s.helpers:
            return self.refuse(ctx, job, "unavailable")
        if H.active(s, "interaction") is None:
            return self.refuse(ctx, job, "unavailable")
        if sum(r.helper == helper for r in s.relayed.values()) >= H.limits(s)["parallel_calls"]:
            return ctx.defer()
        s.relayed[f"{helper}:{keyof(job.key)}"] = Relay(helper, job)

    # ---- notices ---------------------------------------------------------------------------------------------------

    @handle(P.Release)
    def on_release(self, ctx: HandlerContext[AgentState], m: Any) -> None:     # H21
        s, via = ctx.state, ctx.via
        if not P.is_release(m) or via not in s.records:
            return
        s.records[via] = {k: r for k, r in s.records[via].items() if not (isinstance(json.loads(k), int) and json.loads(k) < m.below)}

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[AgentState], m: Any) -> None:        # H22, H23
        self.started_up(ctx)
        s, via = ctx.state, ctx.via
        if via is None or "manage" not in s.rights.get(via, []) and via not in [c.end for c in s.helpers.values()]:
            s.strays += 1
            return
        if "manage" not in s.rights.get(via, []):
            s.strays += 1
            return
        if s.last_sent:
            return
        if s.closer is None:
            s.closer = Closer()
        if s.closer.stop is None:
            s.closer.stop = via
        self.closing_rules(s)

    @handle(P.Withdraw)
    def on_withdraw(self, ctx: HandlerContext[AgentState], m: Any) -> None:    # H24, H25
        s, via = ctx.state, ctx.via
        entry = next((k for k, r in s.relayed.items() if r.job.via == via and r.job.key == m.key), None)
        if entry is None:
            s.strays += 1
            return
        r = s.relayed[entry]
        if r.call is not None:
            if r.call not in s.withdrawals:
                s.withdrawals.append(r.call)
        else:
            del s.relayed[entry]

    @handle(P.Env)
    def on_env(self, ctx: HandlerContext[AgentState], m: Any) -> None:         # H26, H27
        s, via = ctx.state, ctx.via
        e = P.ep(m.ep)
        if P.env_kind(s.env) == "pending" and via == P.ep(s.env["pending"]) and ctx.owns(e):
            s.env = P.endpoint_env(m.ep)
            self.started_up(ctx)
            F.bind(s, "registry", e)
            for role, name in sorted({"model": "model", **s.lookups}.items()):
                if role not in s.active_bindings:
                    F.bind(s, role, None, "WANTED", name=name)
            if "model" in s.active_bindings:
                s.init_failed = None
            return
        s.strays += 1
        if e is not None and ctx.owns(e):
            s.returns.append(Return(e, e))

    @handle(Ended)
    def on_ended(self, ctx: HandlerContext[AgentState], m: Ended) -> None:      # H47
        s = ctx.state
        name = next((n for n, c in s.helpers.items() if c.end == ctx.via), None)
        if name is None:
            s.strays += 1
            return
        c = s.helpers[name]
        c.status = "ENDED"
        c.close = None
        self.inherit(ctx, {"unknown": m.unknown, "resolvers": m.resolvers, "more": m.more}, c)
        self.maybe_release(s, name)

    @handle(P.Woke)
    def on_woke(self, ctx: HandlerContext[AgentState], m: Any) -> None:        # H50
        """A tracked Wait's ``woke``: its ``WaitRec`` dropped (the Wait gives its end back; upkeep closes the channel).
        Nothing else: a wake is never proof, each owner compares its own due with the time. One that matches no tracked
        Wait (stale, late, of a Wait given back) is ignored."""
        s = ctx.state
        if P.is_woke(m):
            s.waits = [w for w in s.waits if not (w.ep == ctx.via and w.id == m.id)]

    def on_wait_gone(self, ctx: Any) -> None:                                    # H51
        """A tracked Wait whose end came back with no ``woke`` (an independent Wait that ended early): dropped, so that
        ARM_WAIT plans again (slice rule included). Done by the upkeep: a returned end is no message."""
        s = ctx.state
        s.waits = [w for w in s.waits if self.there(ctx, w.ep)]

    @handle()
    def on_other(self, ctx: HandlerContext[AgentState], m: Any) -> None:       # H25, R14
        ctx.state.strays += 1

    # ---- answers to the Agent's own calls (H28–H49) --------------------------------------------------------------------

    @handle(P.Reply)
    def on_reply(self, ctx: HandlerContext[AgentState], m: Any) -> None:
        s, via = ctx.state, ctx.via
        assert via is not None
        call = s.calls.get(m.key) if P.is_reply(m) else None
        if call is None or call.to != via or call.req != m.req:            # H28
            if not ctx.owns(via.dual):
                s.strays += 1
                for e in ends_in(m.out if P.is_reply(m) else None):
                    if ctx.owns(e):
                        s.returns.append(Return(e, via))
            return
        self.settled(ctx, m.key, m.out)

    def answered(self, ctx: HandlerContext[AgentState], key: int, call: Any, out: dict) -> None:
        s = ctx.state
        p = s.pending.pop(key, None)
        if key in s.withdrawals:
            s.withdrawals.remove(key)
        if key in s.sent_withdrawals:
            s.sent_withdrawals.remove(key)
        if p is None or p.abandoned and p.purpose in NOT_CURRENT:
            return self.unkept(ctx, call.to, out)
        getattr(self, f"on_{p.purpose}")(ctx, p, call, out)

    def unkept(self, ctx: Any, via: Endpoint, out: dict) -> None:
        """An end in an answer not kept goes back over the channel it came on."""
        for e in ends_in(out):
            if ctx.owns(e):
                ctx.state.returns.append(Return(e, via))

    @staticmethod
    def end_of(ctx: Any, out: dict) -> Endpoint | None:
        e = P.ep(P.ok_end(out)) if P.is_answer(out) and P.outcome(out) == "ok" else None
        return e if e is not None and ctx.owns(e) else None

    # H29
    def on_describe(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        x, b = s.sources.get(p.source or ""), s.held.get(p.binding)
        if x is None or x.gen != p.gen or b is None or b.status != "ACTIVE":
            return
        x.held = p.gen
        if P.outcome(out) != "ok" or not isinstance(out["ok"], dict):
            x.failed = str(out.get("refused", P.outcome(out)))[:200]
            if b.role.startswith("listing:"):
                self.listing_rule(s, p.binding, b.rule)
            if b.role == "model":
                s.init_failed = f"no model: {x.failed}"
            return
        d = out["ok"]
        kept = {k: d[k] for k in ("scope", "effects", "context_tokens", "output_tokens", "principal", "narrowed", "ends",
                                  "resource", "list_needs_cred", "tools_fixed", "mode") if k in d}
        s.describes[p.binding] = kept
        if b.role.startswith("listing:"):
            published = dict(d["listing"]) if isinstance(d.get("listing"), dict) else None
            self.listing_rule(s, p.binding, {**published, **(b.rule or {})} if published is not None else b.rule)
        offer = d.get("offer")
        if b.role.startswith("service:"):   # a Registry candidate or a session's ``tools.<name>`` (I.4.5, I.4.7): its published
            name = b.role.removeprefix("service:")      # offer, else the offer or the operations its description carries
            desc = s.services.get(name) or (s.descs.get(name) if isinstance(s.descs.get(name), dict) else None) or {}
            given = desc.get("offer") if isinstance(desc.get("offer"), dict) else {}
            if isinstance(offer, dict) and isinstance(offer.get("tools"), list):
                tools = offer["tools"]
            elif isinstance(given.get("tools"), list):
                tools = given["tools"]
            else:
                tools = H.described_offer(desc.get("operations") or {}, d)
            F.register(s, p.binding, name, tools, f"binding:{b.role}")
        elif b.role in ("workspace", "sandbox") and isinstance(offer, dict) and isinstance(offer.get("tools"), list):
            F.register(s, p.binding, b.role, offer["tools"], f"binding:{b.role}")
        elif b.role in ("workspace", "sandbox"):
            desc = s.descs.get(b.role) if isinstance(s.descs.get(b.role), dict) else {}
            if isinstance(desc.get("offer"), dict):
                F.register(s, p.binding, b.role, desc["offer"].get("tools") or [], f"binding:{b.role}")

    @staticmethod
    def listing_rule(s: AgentState, bid: int, rule: dict | None) -> None:
        """A listing's rule, the binder's over the source's published one (I.4.4): its pages read anew; with neither, no
        built-in rule: the source ``list:<b>`` fails ``no_rule`` and the listing offers nothing."""
        b = s.held[bid]
        b.rule = rule if isinstance(rule, dict) else None
        F.invalidate(s, f"list:{bid}", bid)
        if b.rule is None:
            x = s.sources[f"list:{bid}"]
            x.held, x.failed = x.gen, "no_rule"

    # H30 (lookup, prov of a role) and the archive's narrowed end
    def on_lookup(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s, end = ctx.state, self.end_of(ctx, out)
        b = s.held.get(p.binding)
        late = b is not None and b.status == "FAILED" and b.why == "no_answer" and b.end is None
        if b is None or b.status != "ASKED" and not late:
            return self.unkept(ctx, call.to, out)
        if end is None:
            if not late:
                b.status, b.why = "FAILED", str(out.get("refused", P.outcome(out)))[:200]
                if b.role == "model":
                    s.init_failed = f"no model: {b.why}"
            return
        b.end = end
        if late or s.closer is not None or s.active_bindings.get(b.role) != p.binding:
            if s.active_bindings.get(b.role) == p.binding:
                del s.active_bindings[b.role]
            b.status = "DISPOSE_DUE" if b.owned else "RELEASING"
            return
        b.status = "ACTIVE"
        if b.role == "model":
            s.init_failed = None
        F.made(s, p.binding)

    on_prov = on_lookup

    # H31
    def on_list(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        x, b = s.sources.get(p.source or ""), s.held.get(p.binding)
        if x is None or x.gen != p.gen or b is None or s.active_bindings.get(b.role) != p.binding:
            return
        r = out.get("ok") if P.outcome(out) == "ok" else None
        if not isinstance(r, dict) or not isinstance(r.get("tools"), list):
            x.held, x.failed = p.gen, str(out.get("refused", P.outcome(out)))[:200]
            return
        rule = b.rule or {}
        prefix = H.role_prefix(s, b.role)
        entries = [e for e in (H.from_listing(rule, i) for i in r["tools"]) if e is not None]
        source = f"listing:{p.binding}:{p.gen}"
        F.register(s, p.binding, prefix, entries, source)
        if isinstance(r.get("next"), str):
            x.cursor = r["next"]
            return
        for n, t in s.tool_table.items():                                # every page in: the older listing goes
            if t.source.startswith(f"listing:{p.binding}:"):
                t.source = f"listing:{p.binding}"
        x.held, x.cursor = p.gen, None

    # H32
    def on_reg_list(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        x = s.sources.get("registry.list")
        if x is None or x.gen != p.gen:
            return
        r = out.get("ok") if P.outcome(out) == "ok" else None
        if not isinstance(r, dict) or not isinstance(r.get("entries"), list):
            x.held, x.failed = p.gen, str(out.get("refused", P.outcome(out)))[:200]
            return
        if x.cursor is None:
            s.services = {}
        for e in r["entries"]:
            if isinstance(e, list) and len(e) == 2 and isinstance(e[0], str) and isinstance(e[1], dict):
                s.services[e[0]] = {k: v for k, v in e[1].items() if k in ("kind", "type", "interface", "listing")}
                ops = H.described_ops(e[0], e[1])
                if ops and H.features(s)["tools"]:                  # a Registry candidate: its operations kept
                    s.services[e[0]]["operations"] = ops
        if isinstance(r.get("next"), str):
            x.cursor = r["next"]
            return
        x.held, x.cursor = p.gen, None

    # H33
    def on_project(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        x = s.sources.get("instr.project")
        if x is None or x.gen != p.gen:
            return
        x.held = p.gen
        r = out.get("ok") if P.outcome(out) == "ok" else None
        s.project = [{"path": call.req["path"], "text": r["text"][:H.limits(s)["skill_chars"]],
                      "version": r.get("version")}] if isinstance(r, dict) and isinstance(r.get("text"), str) else []
        x.version = r.get("version") if isinstance(r, dict) else None

    # H34
    def on_skill_locate(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        x = s.sources.get("skills.index")
        if x is None or x.gen != p.gen:
            return
        r = out.get("ok") if P.outcome(out) == "ok" else None
        loc = call.req.get("path", "")
        for n in (r.get("names") or []) if isinstance(r, dict) else []:
            if isinstance(n, str) and H.NAME.match(n.rstrip("/")) and len(s.located) < H.limits(s)["skills_listed"]:
                s.located.setdefault(n.rstrip("/"), loc)
        if any(q.purpose == P_.SKILL_LOCATE and q.gen == p.gen for q in s.pending.values()):
            return
        x.held = p.gen
        for n in [n for n in s.skill_index if n not in s.located]:       # names gone
            del s.skill_index[n]
            s.skill_notes.append(f"{n} (gone)")
            F.drop_source(s, f"skill:{n}")
        for n in s.located:
            src = s.sources.get(f"skill:{n}")
            if src is None or n not in s.skill_index:
                F.invalidate(s, f"skill:{n}", s.active_bindings.get("workspace"))

    # H35
    def on_skill_index(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        name = (p.source or "").removeprefix("skill:")
        x = s.sources.get(p.source or "")
        if x is None or x.gen != p.gen:
            return
        x.held = p.gen
        r = out.get("ok") if P.outcome(out) == "ok" else None
        meta = H.front_matter(r["text"]) if isinstance(r, dict) and isinstance(r.get("text"), str) else None
        if meta is None:
            s.excluded[f"skill:{name}"] = "invalid front matter"
            s.skill_index.pop(name, None)
            return
        k = s.skill_index.get(name)
        version = r.get("version") if isinstance(r.get("version"), str) else None
        if k is None:
            s.skill_index[name] = Skill(s.located.get(name, ""), meta["description"][:512], p.binding or 0, p.gen, version=version)
        else:
            if k.version != version and k.state == "LOADED":
                k.state = "STALE"
            k.description, k.version, k.gen = meta["description"][:512], version, p.gen

    # H36
    def on_skill_body(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        name = (p.source or "").removeprefix("skill:")
        k = s.skill_index.get(name)
        w = s.work.get(p.work) if p.work else None
        r = out.get("ok") if P.outcome(out) == "ok" else None
        if k is None or not isinstance(r, dict) or not isinstance(r.get("text"), str):
            if w is not None:
                F.result(s, p.work, out if P.outcome(out) != "ok" else P.refused("unknown_skill"))
            if k is not None and k.state in ("LOADING", "STALE"):         # a body that cannot be read again is dropped
                k.state, k.body, k.body_version = "LISTED", None, None
                s.skill_notes.append(f"{name} (unloaded)")
            return
        k.body, k.body_version, k.state = H.skill_body(r["text"])[:H.limits(s)["skill_chars"]], r.get("version"), "LOADED"
        if isinstance(r.get("version"), str) and r["version"] != k.version:
            meta = H.front_matter(r["text"])
            if meta:
                k.description = meta["description"][:512]
            k.version = r["version"]
        loaded = [n for n, x in s.skill_index.items() if x.state == "LOADED" and n != name]
        while len(loaded) + 1 > H.limits(s)["skills_loaded"]:
            n = loaded.pop(0)
            s.skill_index[n].state, s.skill_index[n].body = "LISTED", None
            s.skill_notes.append(f"{n} (unloaded)")
        if w is not None:
            F.result(s, p.work, P.ok({"loaded": name}))

    # H37
    def on_infer(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        """Read against the call's recorded meaning (README §8c): the binding it went to and ``sent.may_effect``, never
        the Model bound now. A late answer is never the turn's: only an ``uncertain`` that may carry an effect is kept."""
        s = ctx.state
        if s.inference is not None and s.inference.id == p.gen:
            # digested in the commit that reads it (Formal A1: an assistant event only from a Model answer read in
            # the same commit); an obsolete inference's answer is dropped
            if s.inference.obsolete or s.turn is None:
                s.inference = None
            else:
                s.inference.answer = out
                self.take_answer(s, s.turn, s.inference, p)
        elif P.is_answer(out) and P.outcome(out) == "uncertain" and p.sent is not None and p.sent.may_effect \
                and p.binding is not None:
            F.unsettle(s, p.binding, {"tool": "model", "op": "infer"}, "", "", P.uncertain_call(out), None)

    # H38
    def on_summary(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        if s.compaction is not None and s.compaction.id == p.gen:
            s.compaction.answer = out           # applied in the commit that reads it (Formal A1/summary)
            if s.turn is not None:
                self.apply_summary(s, s.turn, s.compaction)

    # H39
    def on_archive(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        seq = int(p.effect or -1)
        e = next((e for e in s.events if e["seq"] == seq), None)
        if e is None:
            return
        if P.outcome(out) == "ok" or out == P.refused("exists"):
            e["arch"] = "acked"
        elif P.outcome(out) == "uncertain" and not s.last_sent:  # after the last answer nobody would hear of it
            F.unsettle(s, p.binding, {"tool": "archive", "op": "write", "request": {"path": call.req.get("path")}}, "", "",
                       P.uncertain_call(out), None)
            e["arch"] = "new"
        else:
            e["arch"] = "failed"
        while True:
            nxt = next((x for x in s.events if x["seq"] == s.archived_through + 1), None)
            if nxt is None or nxt["arch"] != "acked":
                break
            s.archived_through = nxt["seq"]

    # H40
    def on_approve(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        w = s.work.get(p.work or "")
        if w is None or w.status != "ASKING":
            return
        about = call.req.get("about") or {}
        if self.chose(out, "approve") and about.get("input_digest") == w.input_digest:
            w.approval = Approval(about["binding"], about["operation"], about["revision"], about["scope"], about["expires"],
                                  input_digest=about["input_digest"])
            w.status = "APPROVED"
        else:
            F.result(s, p.work, P.refused("expired" if out == P.refused("expired") else "not_approved"))

    @staticmethod
    def chose(out: Any, choice: str) -> bool:
        """I.6.2: a yes only from an ``ok`` whose ``answer.choice`` is the named choice; free text, any other choice,
        ``refused`` and ``uncertain`` are no."""
        said = out.get("ok") if isinstance(out, dict) and P.is_answer(out) and P.outcome(out) == "ok" else None
        ans = said.get("answer") if isinstance(said, dict) else None
        return isinstance(ans, dict) and ans.get("choice") == choice

    # H40a
    def on_plan(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        pl = s.plan
        if pl is None or pl.work != p.work or p.work not in s.work:
            return
        yes = self.chose(out, "approve")
        if yes:
            for st in pl.steps:
                s.approvals.append(Approval(st["binding"], st["operation"], st["revision"], st["scope"],
                                            {"uses": pl.uses, "until": f"turn:{pl.turn}"}, range=st["range"]))
        n = len(pl.steps)
        s.plan = None
        F.result(s, p.work, P.ok({"approved": yes, "steps": n, **({"expired": True} if out == P.refused("expired") else {})}))

    # H41
    def on_authorize(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        w = s.work.get(p.work or "")
        if w is None or w.status != "CONSENTING":
            return
        if self.chose(out, "done"):
            w.status = "AUTHORIZED"
        else:
            F.result(s, p.work, P.refused("expired" if out == P.refused("expired") else "not_authorized"))

    # H42
    def on_credential(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        """Read against the call's recorded meaning: a reference is kept for the principal and ``auth`` binding of the
        send (``sent.principal``, ``p.binding``), also late or with its work gone, and used only while that binding is
        the active one; an ``uncertain`` that may carry an effect becomes an unsettled entry with its resolver duty."""
        s = ctx.state
        w = s.work.get(p.work or "")
        cred = w.cred if w is not None else None
        if cred is None:
            cred = [call.req.get("resource"), call.req.get("scope")]
        key = f"{cred[0]} {cred[1] or ''}"
        said = out.get("ok") if P.is_answer(out) and P.outcome(out) == "ok" else None
        got = isinstance(said, dict) and isinstance(said.get("cred"), str)
        if got and self.keeps_credential(s, key, p.binding):
            s.credentials.pop(key, None)
            s.credentials[key] = {"ref": said["cred"], "principal": p.sent.principal if p.sent else None, "binding": p.binding}
            while len(s.credentials) > CREDENTIALS:
                del s.credentials[next(iter(s.credentials))]
        uncertain = P.is_answer(out) and P.outcome(out) == "uncertain" and P.uncertain_call(out) is not None
        if uncertain and p.sent is not None and p.sent.may_effect and p.binding is not None:
            F.unsettle(s, p.binding, F.what_of("auth", call.req), H.credential_digest(call.req, cred),
                       H.input_digest(call.req), P.uncertain_call(out), None)
        if w is None or w.status != "CREDENTIAL" or p.abandoned:
            return
        if got and p.binding == s.active_bindings.get("auth"):
            w.status = "APPROVED" if w.approval is not None else "CHECKED"
        elif isinstance(said, dict) and isinstance(said.get("authorize"), str):
            w.auth_pending, w.status = {"url": said["authorize"], "pending": said.get("pending")}, "CONSENT"
        else:
            F.result(s, p.work, P.refused("no_credential: uncertain" if uncertain else "no_credential"))

    @staticmethod
    def keeps_credential(s: AgentState, key: str, bid: Any) -> bool:
        """A reference is kept unless one for the active ``auth`` binding is already there and this one is of another."""
        held = s.credentials.get(key)
        active = s.active_bindings.get("auth")
        return held is None or held.get("binding") != active or bid == active

    # H43
    def on_invoke(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        w = s.work.get(p.work or "")
        if w is None:
            return self.unkept(ctx, call.to, out)
        entry = (p.sent.entry if p.sent is not None else None) or {}   # the entry's fields as sent, never the table now
        b = s.held.get(p.binding)
        if out == P.refused("bad_credential") and w.cred is not None and not w.renewed and s.turn is not None and s.turn.seq == w.turn:
            s.credentials.pop(f"{w.cred[0]} {w.cred[1] or ''}", None)     # refused before anything ran: asked for again, once
            w.status, w.renewed = ("APPROVED" if w.approval is not None else "CHECKED"), True
            return
        kind = P.outcome(out) if P.is_answer(out) else "refused"
        if kind == "uncertain" and P.uncertain_call(out) is not None:
            F.unsettle(s, p.binding, F.what_of(w.tool, w.req), w.digest, w.input_digest, P.uncertain_call(out), w.scope)
        said = out.get("ok") if kind == "ok" else None
        stop = entry.get("stop")
        if isinstance(said, dict) and isinstance(stop, dict) and isinstance(said.get(stop.get("field")), str):
            over = s.turn is None or s.turn.seq != w.turn or s.turn.stopped
            s.started.append(Started(s.next_started, p.binding, {"op": stop["op"], stop["field"]: said[stop["field"]]}, w.turn, due=over))
            s.next_started += 1
        if kind == "ok" and isinstance(said, dict) and w.req.get("op") in [x.req.get("op") for x in s.started]:
            s.started = [x for x in s.started if not (x.binding == p.binding and all(w.req.get(k) == v for k, v in x.req.items()))]
        if entry.get("files") == "changes" and kind != "refused":
            for f in s.files_read.values():
                f["stale"] = True
            F.invalidate(s, "instr.project", s.active_bindings.get("workspace"))
            if s.skill_index or s.located:
                F.invalidate(s, "skills.index", s.active_bindings.get("workspace"))
                for n, k in s.skill_index.items():
                    if k.state == "LOADED":
                        k.state = "STALE"
        if P.reason(out) in ("tool_changed", "unknown_tool") and b is not None \
                and b.role.startswith("listing:"):
            F.invalidate(s, f"list:{p.binding}", p.binding)
        error = isinstance(said, dict) and said.get("error") is True and entry.get("answer") == "content"
        F.result(s, p.work, out, error=error)

    # H44
    def on_stop_started(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        s.started = [x for x in s.started if x.id != p.started]
        kind = P.outcome(out) if P.is_answer(out) else "refused"
        if kind == "refused" and out != P.refused("returned"):
            self.leftover(s, {"what": f"started {call.req.get('op')}", "out": out})
        elif kind == "uncertain":
            if P.uncertain_call(out):
                F.unsettle(s, p.binding, F.what_of("stop", call.req), "", "", P.uncertain_call(out), None)
            self.leftover(s, {"what": f"started {call.req.get('op')}", "out": out})

    @staticmethod
    def leftover(s: AgentState, x: dict) -> None:
        if len(s.leftovers) < 32 or x.get("helper"):
            s.leftovers.append(x)

    # H45
    def on_ws_narrow(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s, end = ctx.state, self.end_of(ctx, out)
        b = s.held.get(p.binding)
        if b is None:
            return self.unkept(ctx, call.to, out)
        if b.role == "archive":                                            # the archive's own end, narrowed to home
            late = b.status == "FAILED" and b.why == "no_answer"
            if end is None:
                if not late:
                    b.status, b.why = "FAILED", str(out.get("refused", P.outcome(out)))[:200]
                return
            current = s.active_bindings.get("archive") == p.binding and s.closer is None and not late
            if late and s.active_bindings.get("archive") == p.binding:
                del s.active_bindings["archive"]
            b.end, b.status = end, "ACTIVE" if current else "RELEASING"
            return
        if b.sandbox is None or b.status != "ACTIVE" or b.sandbox.attach != "NARROWING":
            return self.unkept(ctx, call.to, out)
        if end is None:
            b.sandbox.attach = "FAILED"
            return
        b.sandbox.ws_end, b.sandbox.attach = end, "NARROWED"

    def on_bind(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        b = s.held.get(p.binding)
        for e in ends_in(out):                                             # a refused bind returns the Workspace end
            if ctx.owns(e):
                s.returns.append(Return(e, e))
        if b is None or b.sandbox is None or b.sandbox.attach != "BINDING":
            return
        b.sandbox.attach = "BOUND" if P.outcome(out) == "ok" else "FAILED"
        if P.outcome(out) == "ok":
            F.invalidate(s, f"describe:{p.binding}", p.binding)

    def on_dispose(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        """``ok`` → ``RELEASING`` (a given-up leftover removed); ``refused`` → ``RELEASING`` with a leftover, the end
        given back; ``uncertain`` → ``GIVEN_UP`` with a leftover naming it: the management end is kept for HANDOVER's
        ``ep``, so the heir can dispose again (also after a give-up, before the end is handed over)."""
        s = ctx.state
        b = s.held.get(p.binding)
        kind = P.outcome(out) if P.is_answer(out) else "refused"
        if b is not None:
            s.leftovers = [x for x in s.leftovers if x.get("sandbox") != p.binding]
            if kind == "uncertain" and b.end is not None:
                b.status = "GIVEN_UP"
                self.leftover(s, {"what": "sandbox", "out": out, "sandbox": p.binding})
                return
            b.status, b.dispose = "RELEASING", None
        if kind != "ok":                            # ``disposed: false``: there was no runtime to remove (sandbox.md §4)
            self.leftover(s, {"what": "sandbox", "out": out})

    # H46
    def on_helper(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s, name = ctx.state, p.helper or ""
        c = s.helpers.get(name)
        if c is None:
            return self.unkept(ctx, call.to, out)
        op = call.req.get("op")
        wname = p.work if p.work in s.work else None
        ok = P.is_answer(out) and P.outcome(out) == "ok"
        if op == "prov":
            end = self.end_of(ctx, out)
            if end is None:
                c.status = "ENDED"
                if wname is not None:
                    F.result(s, wname, out)
                c.task = None
            else:
                c.end = end
                if c.task is None or wname is None:
                    c.close_due = True                                  # its work is gone: closed again (II.5.12)
            return self.maybe_release(s, name)
        if op in ("narrow", "derive"):
            c.wants = [r for r in c.wants if r != p.source]
            end = self.end_of(ctx, out)
            if end is not None:
                c.ends = {**c.ends, p.source or "": end}
            elif wname is not None and p.source == "workspace":         # a setup step refused: the work's result
                F.result(s, wname, out)
                c.task, c.close_due = None, True
            return
        if op in ("task", "message"):
            c.status = "ENDED" if c.once else "READY"
            said = dict(out["ok"]) if ok and isinstance(out["ok"], dict) else None
            if said is not None:
                c.result = {k: v for k, v in said.items() if k not in ("resolvers", "more")}
                self.inherit(ctx, said, c)
            if wname is not None:
                F.result(s, wname, P.ok(c.result) if said is not None else out)
            c.task = None
            return self.maybe_release(s, name)
        if op == "configure":
            c.status = "READY" if ok else c.status
            if not ok:
                c.close_due = True
            if wname is not None:
                F.result(s, wname, P.ok({"helper": name}) if ok else out)
            c.task = None
            return
        if op == "close":
            c.close, c.status = None, "ENDED"
            if ok:
                self.inherit(ctx, out["ok"] if isinstance(out["ok"], dict) else {}, c)
                s.leftovers = [x for x in s.leftovers if x.get("helper") != name]
            else:
                self.leftover(s, {"what": f"helper {name}", "out": out})
            if wname is not None:
                F.result(s, wname, P.ok({"closed": True}) if ok else out)
            if c.task == wname:
                c.task = None
            return self.maybe_release(s, name)
        if op == "unresolved":
            c.unresolved_due = False
            if ok:
                self.inherit(ctx, out["ok"] if isinstance(out["ok"], dict) else {}, c)
            return self.maybe_release(s, name)
        if op == "inspect" and ok:
            c.progress = (out["ok"] or {}).get("progress")
        if wname is not None:
            F.result(s, wname, out)

    def inherit(self, ctx: Any, said: dict, c: Child) -> None:
        """A helper's unknown effects and their resolvers become the Agent's, within ``room`` (II.3.2); the rest stays
        with the helper (``unresolved_due``)."""
        s = ctx.state
        known = {u.call_id for u in s.unsettled if u.call_id}
        ends: dict[str, Endpoint] = {}
        for r in said.get("resolvers") or [] if isinstance(said.get("resolvers"), list) else []:
            e = P.ep(r.get("ep")) if isinstance(r, dict) else None
            if e is not None and ctx.owns(e) and isinstance(r.get("calls"), list):
                for cid in r["calls"]:
                    if isinstance(cid, str):
                        ends[cid] = e
        taken = 0
        for u in said.get("unknown") or [] if isinstance(said.get("unknown"), list) else []:
            if not isinstance(u, dict) or u.get("call_id") in known and u.get("call_id") is not None:
                continue
            if H.room(s) - taken <= 0:
                c.unresolved_due = True
                break
            cid = u.get("call_id") if isinstance(u.get("call_id"), str) else None
            what = u.get("what") if isinstance(u.get("what"), dict) else {}
            x = F.unsettle(s, -1, {"tool": f"helper/{what.get('tool', '?')}", "op": what.get("op"), "request": what.get("request")},
                           "", "", cid, None)
            x.end, x.next, x.end_due = ends.pop(cid, None) if cid else None, None, False
            taken += 1
        for e in set(ends.values()):                                     # a resolver for nothing we kept goes back
            if all(u.end != e for u in s.unsettled):
                s.returns.append(Return(e, e))
        if said.get("more") is True:
            c.unresolved_due = True

    @staticmethod
    def maybe_release(s: AgentState, name: str) -> None:
        c = s.helpers.get(name)
        if c is not None and c.status == "ENDED" and not c.unresolved_due and not any(p.helper == name for p in s.pending.values()):
            c.release_due = True

    on_helper_stop = on_helper                                          # CANCEL_WORK's ``stop``
    on_helper_close = on_helper                                         # CLOSE_HELPERS' ``close`` and ``unresolved``

    # H48
    def on_relay(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        r = s.relayed.pop(p.source or "", None)
        if r is None:
            return self.unkept(ctx, call.to, out)
        self.queue(s, r.job, out)

    # H49
    def on_resolver(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s, end = ctx.state, self.end_of(ctx, out)
        calls = call.req.get("calls") or []
        mine = [u for u in s.unsettled if u.call_id in calls and u.binding == p.binding and not u.given]
        if end is not None and mine:
            for u in mine:
                u.end, u.end_refused, u.asked_end = end, False, False
            return
        if end is not None:
            s.returns.append(Return(end, end))
        first, most = H.timing(s)["resolver_wait_ms"], H.limits(s)["resolver_max_ms"]
        for u in mine:                      # asked again after ``end_wait`` (SETTLE_EFFECTS sets ``end_next``); off: never
            u.end_refused, u.asked_end, u.end_due = True, False, False
            u.end_wait = min(u.end_wait * 2 if u.end_wait else first, most) if first is not None else 0
            u.end_next = None

    def on_reconcile(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        u = next((u for u in s.unsettled if u.call_id == p.effect), None)
        if u is None:
            return
        said = out.get("ok") if P.outcome(out) == "ok" else None
        if isinstance(said, dict) and said.get("disposition") in ("happened", "not_happened"):
            F.tell(s, "user", resolves=u.call_id,
                   text=f"[The tool found what became of the uncertain call {u.what.get('tool')}: {said['disposition']}.]")
            return F.settle(s, u)
        u.reconciled = True
        u.next = "CHECK" if u.candidate else None

    def on_check(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        u = next((u for u in s.unsettled if u.call_id == p.effect), None)
        if u is None:
            return
        got = resolution.looked_up(out)
        if isinstance(got.get("fenced"), str):
            u.fenced = True
        superseding = call.req.get("disposition") == "superseded"
        if superseding:
            if got.get("allowed"):
                u.decision = {"resolution_id": resolution.sha256([u.call_id, "superseded", u.candidate]), "call_id": u.call_id,
                              "disposition": "superseded", "superseded_by": u.candidate, "by": "agent", "at": got["at"],
                              "basis": got["basis"], "retry": "none"}
                u.next = "RECORD"
            else:
                u.candidate, u.next = None, None
            return
        job = u.resolving
        if job is None:
            u.next = "CHECK" if u.candidate else None
            return
        if not got.get("allowed"):
            u.resolving = None
            if got.get("why") == "already_resolved":
                F.settle(s, u)
            self.queue(s, job, P.refused(got.get("why", "unknown_call")))
            return
        u.decision = resolution.decide([u.call_id, P.ref(job.via), job.key], job.req, got)
        u.next = "RECORD"
        d = u.decision
        F.tell(s, "user", resolves=u.call_id, text=f"[Statement by {d.get('by')} about the uncertain call {u.what.get('tool')}: "
                                                    f"{d.get('disposition')}. It is not repeated automatically.]")

    def on_record(self, ctx: Any, p: Any, call: Any, out: dict) -> None:
        s = ctx.state
        u = next((u for u in s.unsettled if u.call_id == p.effect), None)
        if u is None:
            return
        job = u.resolving
        if P.outcome(out) == "ok" or out == P.refused("already_resolved"):
            F.settle(s, u)
            if job is not None:
                self.queue(s, job, P.ok({"resolved": u.call_id}))
        else:
            u.decision, u.resolving, u.next = None, None, None
            if job is not None:
                self.queue(s, job, P.refused(str(out.get("refused", "unknown_call"))))

