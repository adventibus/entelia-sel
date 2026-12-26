"""The General Agent (``std.agent``; docs/spec/executors/agent.md Part II): one conversation, carried as seven control
states. Handlers (``handlers.py``) only digest messages into the state. The state functions here act: each starts with
the upkeep U (U1–U10, II.5.1), which sends only what a handler or an earlier function recorded as due, then the time
policies W (II.5.1a), then its own guards, one state function per activation.

``harness`` is pure (the Model's input, tool entries, digests, ``inspect``); ``flows`` changes the state for steps shared
by handlers and state functions. Nothing is kept in a Worker's memory: every decision reads committed state, and
real-time waits are ``RetryLater`` with their deadlines committed."""

from __future__ import annotations

import time
from typing import Any

from entelia.raw import Endpoint
from entelia.standard import RetryLater, StandardExecutor, TransitionContext, state
from entelia_std import bounds, decimals, stream
from entelia_std import protocol as P
from entelia_std.keyed import Answer, Job, mentioned

from . import flows as F
from . import harness as H
from .handlers import Ended, Handlers, jobs, keyof
from .harness import LIMITS
from .state import (P_, QUESTIONS, AgentState, Binding, Child, Closer, Compaction, Inference, Notice, PendingCall, Phase,
                    Plan, Refresh, Turn, Work)


def now_ms() -> int:
    """The only clock (W, II.5.1a): read once per activation by the state function."""
    return int(time.time() * 1000)


class AdminEnd(P.StdMessage, tag="admin_end"):          # I.4.6: the separate ``admin`` end, transferred with it
    end: Any = None


class HandoverEnd(P.StdMessage, tag="handover_end"):    # I.4.6: the separate ``handover`` end
    end: Any = None


class Handover(P.StdMessage, tag="handover"):           # I.8.2: the duties left, to the designated party
    unknown: Any = None
    resolvers: Any = None
    more: Any = None
    leftovers: Any = None


class Stale(P.StdMessage, tag="stale"):                 # I.7: an offer following a role whose end changed
    source: Any = None
    role: Any = None
    binding: Any = None


NOTICES = {"admin_end": AdminEnd, "handover_end": HandoverEnd, "stale": Stale}
LIMIT_SCHEMA = {"type": "object", "additionalProperties": False,
                "properties": {k: {"type": "integer", "minimum": 0, "maximum": 1000000} for k in LIMITS}}
FEATURE_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {k: {"type": "boolean"} for k in H.FEATURES}}
NAMES = {"type": "array", "maxItems": 64, "items": {"type": "string", "maxLength": 128}}
HANDS = 16                                  # resolver ends carried by one answer; the rest via ``unresolved``


class Agent(Handlers, StandardExecutor[AgentState]):
    type = "std.agent"
    control_field = "phase"
    INIT = AgentState.INITS
    PARAMS = {"limits": LIMIT_SCHEMA, "once": {"type": "boolean"}, "features": FEATURE_SCHEMA, "approval": NAMES,
              "allow": {"anyOf": [{"type": "null"}, NAMES]}}
    PARAM_SCHEMAS = {"env": P.ENV_SCHEMA, "admin": {"enum": [False, True, "separate"]},   # I.4.7
                     "handover": {"enum": ["none", "creator", "separate"]}}
    LIMIT = staticmethod(bounds.state)
    HISTORY = ("links", "records", "rights", "relay_ends", "heir", "handover_ep", "owner", "env", "bindings", "tools")

    # ---- invariants (II.3.5) ------------------------------------------------------------------------------------------

    def check(self, before: AgentState | None, after: AgentState) -> bool:
        s = after
        if before is None:
            return super().check(None, s) and P.env_kind(s.env) != "invalid" and s.handover in ("none", "creator", "separate")
        purposes = [p.purpose for p in s.pending.values() if p.gen == (s.inference.id if s.inference else -1)]
        gone = {u.call_id for u in before.unsettled if u.call_id and not u.given} \
            - {*s.settled, *(u.call_id for u in s.unsettled if u.call_id)}
        return (s.phase not in (Phase.IDLE, Phase.CLOSING, Phase.ENDED) or s.turn is None) \
            and (s.phase is not Phase.INFER or s.inference is not None) \
            and (s.phase is not Phase.COMPACT or s.compaction is not None) \
            and purposes.count(P_.INFER) <= 1 \
            and set(s.pending) <= set(s.calls) \
            and (not before.last_sent or s.last_sent) \
            and (before.phase not in (Phase.CLOSING, Phase.ENDED) or s.phase in (Phase.CLOSING, Phase.ENDED)) \
            and all(u.end is None for u in s.unsettled if u.given) \
            and all(bid in s.held for bid in s.active_bindings.values()) \
            and not gone                    # an entry leaves only settled (or given, and then it stays, marked)

    def needs(self, s: AgentState) -> set:
        return super().needs(s) | {j.via for j in jobs(s)} | mentioned([j.req for j in jobs(s)])

    def closed(self, s: AgentState, ends: set) -> None:
        super().closed(s, ends)
        s.records = {e: r for e, r in s.records.items() if e not in ends}
        s.rights = {e: r for e, r in s.rights.items() if e not in ends}
        s.relay_ends = {e: n for e, n in s.relay_ends.items() if e not in ends}
        if s.heir in ends:
            s.heir = None
        if s.handover_ep in ends:
            s.handover_ep = None

    # ---- U: upkeep (II.5.1) -------------------------------------------------------------------------------------------

    def upkeep(self, ctx: TransitionContext[AgentState], now: int) -> None:
        self.started_up(ctx)
        self.u1(ctx)
        self.u2(ctx)
        self.u3(ctx)
        self.u4(ctx)
        self.u5(ctx)
        self.u6(ctx)
        self.u7(ctx)
        self.u8(ctx)
        self.u9(ctx, now)
        self.release_keys(ctx)                                          # U10
        self.close_returned(ctx)

    @staticmethod
    def record(s: AgentState, job: Job, out: dict) -> None:
        s.records.setdefault(job.via, {})[keyof(job.key)] = {"req": job.req, "out": out}

    def answer(self, ctx: TransitionContext[AgentState], job: Job, out: dict) -> None:
        """A reply sent now, with its ``records`` entry in the same commit."""
        if self.there(ctx, job.via):
            self.record(ctx.state, job, out)
            self.reply(ctx, job, out)

    def u1(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        for r in s.returns:
            if ctx.owns(r.end):
                ctx.transfer(r.end, via=r.via)
        s.returns = []
        for a in self.paced(ctx, list(s.answers), lambda a: bounds.size(a.out) + bounds.size(a.job.req)):   # and its record
            s.answers.remove(a)
            self.answer(ctx, a.job, a.out)
        for job in list(s.askers):
            s.askers.remove(job)
            self.answer(ctx, job, P.ok(self.hand(ctx, job.via)))

    def hand(self, ctx: TransitionContext[AgentState], via: Endpoint | None, last: bool = False) -> dict:
        """``{unknown, resolvers?, more}`` from what is left (README §5): every entry not given is named; with ``via``, up
        to ``HANDS`` resolver ends are transferred over it and their entries marked ``given`` in this commit (B4)."""
        s = ctx.state
        left = [u for u in s.unsettled if not u.given]
        ends: dict[Endpoint, list[str]] = {}
        for u in left:
            if via is not None and u.end is not None and ctx.owns(u.end) and u.resolving is None and u.call_id \
                    and (u.end in ends or len(ends) < HANDS):
                ends.setdefault(u.end, []).append(u.call_id)
        for e in ends:
            ctx.transfer(e, via=via)
        for u in left:
            if u.end is not None and u.end in ends:
                u.given, u.end, u.end_due, u.asked_end = True, None, False, False
            elif last and u.end is None and u.binding not in s.held and not u.end_refused:
                u.given = True                  # no resolver is held for it, and none can be asked for: named only
        out: dict = {"unknown": [H.unknown_item(u) for u in left][:64],
                     "more": any(not u.given and u.end is not None for u in s.unsettled) or len(left) > 64}
        if ends:
            out["resolvers"] = [{"ep": P.ref(e), "calls": calls} for e, calls in ends.items()]
        return out

    def u2(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        for n in s.notices:
            if self.there(ctx, n.to):
                if n.end is not None and ctx.owns(n.end):
                    ctx.transfer(n.end, via=n.to)
                msg = dict(n.msg)
                ctx.send(n.to, NOTICES[msg.pop("p")](**msg))
            elif n.end is not None and ctx.owns(n.end):
                ctx.transfer(n.end, via=n.end)
        s.notices = []
        env = P.ep(P.env_ref(s.env)) if P.env_kind(s.env) == "endpoint" else None
        if not s.joined and env is not None and self.there(ctx, env) and s.phase not in (Phase.CLOSING, Phase.ENDED):
            ctx.commit()                    # SEL5.4: the notice goes through an environment that is committed
            ctx.send(env, P.Member())
            s.joined = True

    def u3(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        while s.narrows:
            n = s.narrows.pop(0)
            if self.there(ctx, n.job.via):
                new = ctx.duplicate(n.job.via)
                s.rights[new] = list(n.rights)
                self.answer(ctx, n.job, P.ok({"end": P.ref(new.dual)}))
            ctx.commit()

    def u4(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        for key in s.withdrawals:
            call = s.calls.get(key)
            if call is not None and self.there(ctx, call.to) and key not in s.sent_withdrawals:
                ctx.send(call.to, P.Withdraw(key=key))
                s.sent_withdrawals.append(key)
        s.withdrawals = [k for k in s.withdrawals if k in s.calls]
        s.sent_withdrawals = [k for k in s.sent_withdrawals if k in s.calls]
        ask = H.active(s, "interaction")
        for k, r in s.relayed.items():
            if r.call is None and ask is not None:
                r.call = self.ask(ctx, ask.end, r.job.req, P_.RELAY, binding=s.active_bindings["interaction"], source=k)

    def ask(self, ctx: TransitionContext[AgentState], to: Endpoint, req: dict, purpose: str, **fields: Any) -> int:
        """A call of the Agent's, with its ``PendingCall`` in the same commit."""
        key = self.call(ctx, to, req, purpose)
        ctx.state.pending[key] = PendingCall(purpose, **fields)
        return key

    def u5(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        busy = {p.effect for p in s.pending.values() if p.purpose in (P_.CHECK, P_.RECORD, P_.RECONCILE)}
        due = [u for u in s.unsettled if u.next is not None and u.call_id not in busy and not u.given]
        for u in self.paced(ctx, due, lambda u: bounds.RESOLUTION):     # each a call of at most a resolution
            b = s.held.get(u.binding)
            to = u.end if u.end is not None and ctx.owns(u.end) else b.end if b is not None else None
            if to is None or not self.there(ctx, to):
                u.next = None
                if u.resolving is not None:
                    s.answers.append(Answer(u.resolving, P.refused("unavailable")))
                    u.resolving, u.decision = None, None
                continue
            if u.next == "RECONCILE":
                self.ask(ctx, to, {"op": "reconcile", "call_id": u.call_id}, P_.RECONCILE, binding=u.binding, effect=u.call_id)
            elif u.next == "CHECK" and u.resolving is not None:
                req = u.resolving.req
                # ``by`` is for ``superseded`` only (tool.md §4.2): the person is in the decision recorded next
                self.ask(ctx, to, {"op": "check_effect", "call_id": u.call_id, "disposition": req["disposition"],
                                   **({"evidence": req["evidence"]} if "evidence" in req else {})},
                         P_.CHECK, binding=u.binding, effect=u.call_id)
            elif u.next == "CHECK" and u.candidate is not None:
                self.ask(ctx, to, {"op": "check_effect", "call_id": u.call_id, "disposition": "superseded"},
                         P_.CHECK, binding=u.binding, effect=u.call_id)
            elif u.next == "RECORD" and u.decision is not None:
                self.ask(ctx, to, {"op": "record_resolution", "call_id": u.call_id, "resolution": u.decision},
                         P_.RECORD, binding=u.binding, effect=u.call_id)
            u.next = None
        due: dict[int, list[str]] = {}
        for u in s.unsettled:
            if u.end_due and not u.asked_end and not u.given and u.call_id and u.end is None:
                due.setdefault(u.binding, []).append(u.call_id)
        for bid, calls in sorted(due.items()):
            b = s.held.get(bid)
            mine = [u for u in s.unsettled if u.call_id in calls]
            if b is None or b.end is None or not self.there(ctx, b.end):
                for u in mine:
                    u.end_due = False
                continue
            self.ask(ctx, b.end, {"op": "resolver", "calls": calls, "rights": ["check", "settle"]}, P_.RESOLVER, binding=bid)
            for u in mine:
                u.asked_end, u.end_due = True, False

    def u6(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        for x in s.started:
            if x.due and not x.sent:
                x.sent = True
                b = s.held.get(x.binding)
                if b is not None and b.end is not None and self.there(ctx, b.end):
                    self.ask(ctx, b.end, x.req, P_.STOP_STARTED, binding=x.binding, started=x.id)
        s.started = [x for x in s.started if not x.sent or any(p.started == x.id for p in s.pending.values())]

    def u7(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        b = H.active(s, "archive")
        if b is None or not H.archive_on(s):
            return
        bid = s.active_bindings["archive"]
        for e in self.paced(ctx, [e for e in s.events if e["arch"] == "new"], lambda e: 2 * H.size(e) + 256):
            if H.room(s) <= 0:
                break
            path, text, d = H.archived(s.home, e, s.archive_head)
            s.archive_head = d
            e["arch"] = "sent"
            self.ask(ctx, b.end, {"op": "write", "path": path, "text": text, "exclusive": True}, P_.ARCHIVE, binding=bid,
                     effect=str(e["seq"]))

    def u8(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        for bid, b in list(s.held.items()):
            if b.status not in ("RELEASING", "DISPOSE_DUE") or not self.releasable(s, bid):
                continue
            if b.status == "DISPOSE_DUE" and b.end is not None and self.there(ctx, b.end):
                if not any(x.binding == bid for x in s.started):
                    b.status = "DISPOSING"
                    self.ask(ctx, b.end, {"op": "dispose"}, P_.DISPOSE, binding=bid)
                continue
            if b.sandbox is not None and b.sandbox.ws_end is not None and ctx.owns(b.sandbox.ws_end):
                ctx.transfer(b.sandbox.ws_end, via=b.sandbox.ws_end)
            if b.end is not None and ctx.owns(b.end):
                ctx.transfer(b.end, via=b.end)
            F.gone_binding(s, bid)

    @staticmethod
    def releasable(s: AgentState, bid: int) -> bool:
        """Invariant 6: no call open on it, and no unsettled entry on it that still needs it for a resolver."""
        return not any(p.binding == bid for p in s.pending.values()) \
            and not any(u.binding == bid and not u.given and u.end is None for u in s.unsettled)

    def u9(self, ctx: TransitionContext[AgentState], now: int) -> None:
        s = ctx.state
        waits = H.timing(s)["close_waits_ms"]
        for name, c in list(s.helpers.items()):
            if c.status == "GIVEN_UP":
                continue
            there = c.end is not None and self.there(ctx, c.end)
            if c.close_due and there and c.close is None:
                key = self.ask(ctx, c.end, {"op": "close"}, P_.HELPER, helper=name)
                c.close, c.close_due, c.status = {"call": key, "sent": 1, "next": now + waits[0]}, False, "CLOSING"
            elif c.close_due and c.end is not None and not there:
                c.close_due, c.status = False, "ENDED"
                self.maybe_release(s, name)
            if c.stop_due and there:
                self.ask(ctx, c.end, {"op": "stop"}, P_.HELPER, helper=name)
                c.stop_due = False
            if c.unresolved_due and there:
                self.ask(ctx, c.end, {"op": "unresolved"}, P_.HELPER, helper=name)
                c.unresolved_due = False
            if c.release_due:
                for e in c.ends.values():
                    if ctx.owns(e):
                        ctx.transfer(e, via=e)
                del s.helpers[name]

    # ---- W: the time policies (II.5.1a) --------------------------------------------------------------------------------

    def w(self, ctx: TransitionContext[AgentState], now: int) -> None:
        s = ctx.state
        waits = H.timing(s)["close_waits_ms"]
        acted = False
        for name, c in s.helpers.items():                               # W1
            if c.close is None or c.status == "GIVEN_UP" or c.close["next"] > now:
                continue
            acted = True
            key = c.close["call"]
            if c.close["sent"] < len(waits) and key in s.calls and c.end is not None and self.there(ctx, c.end):
                ctx.send(c.end, P.Call(key, s.calls[key].req))          # the same call again: a repeat (README §1)
                c.close = {**c.close, "sent": c.close["sent"] + 1, "next": now + waits[c.close["sent"]]}
                continue
            c.status = "GIVEN_UP"
            self.leftover(s, {"what": f"helper {name}", "out": {"no_close_answer": len(waits)}, "helper": name})
            for e in c.ends.values():
                if ctx.owns(e):
                    ctx.transfer(e, via=e)
            c.ends, c.stop_due, c.unresolved_due, c.close_due = {}, False, False, False
            if c.task is not None and c.task in s.work:
                F.result(s, c.task, P.ok({"closed": False, "given_up": True}))
                c.task = None
        for u in s.unsettled:                                           # W2
            if not u.end_refused:
                continue
            if u.end_next is None:
                u.end_next, acted = now + u.end_wait, True
            elif u.end_next <= now:
                u.end_due, u.end_refused, u.end_next, acted = True, False, None, True
        if acted:
            ctx.commit()
            self.u5(ctx)

    @staticmethod
    def wake(s: AgentState, now: int) -> int | None:
        times = [c.close["next"] for c in s.helpers.values() if c.close is not None and c.status != "GIVEN_UP"] \
            + [u.end_next for u in s.unsettled if u.end_refused and u.end_next is not None]
        return max(1, min(times) - now) if times else None

    def rest(self, ctx: TransitionContext[AgentState], now: int) -> None:
        """Rest; with W's ``RetryLater`` when a deadline is set (II.5.1a)."""
        after = self.wake(ctx.state, now)
        if after is not None:
            ctx.commit()
            raise RetryLater(after, "a helper's close or a refused resolver waits for its deadline")

    # ---- IDLE (II.5.2) ------------------------------------------------------------------------------------------------

    @state(Phase.IDLE)
    def idle(self, ctx: TransitionContext[AgentState]) -> None:
        s, now = ctx.state, now_ms()
        self.upkeep(ctx, now)
        self.w(ctx, now)
        if s.admin_due or s.handover_due:                               # guard 1
            creator = self.creator(ctx)
            if creator is not None and s.admin_due:
                new = ctx.duplicate(creator)
                s.rights[new] = ["admin"]
                s.notices.append(Notice(creator, {"p": "admin_end", "end": P.ref(new.dual)}))
            if creator is not None and s.handover_due:
                new = ctx.duplicate(creator)
                s.rights[new] = ["handover"]
                s.handover_ep = new
                s.notices.append(Notice(creator, {"p": "handover_end", "end": P.ref(new.dual)}))
            s.admin_due = s.handover_due = False
            ctx.commit()
            self.u2(ctx)
        if s.closer is not None:                                        # guard 2
            return ctx.enter(Phase.CLOSING)
        if not s.inbox:                                                 # guard 7
            return self.rest(ctx, now)
        job = s.inbox[0]
        op = job.req["op"]
        if op == "refresh":                                             # guard 3
            s.inbox.pop(0)
            s.refresh = Refresh(job)
            for name in list(s.sources):
                if name.startswith("list:") or name in ("registry.list", "skills.index"):
                    F.invalidate(s, name)
            return ctx.enter(Phase.PREPARE)
        if s.init_failed is not None and H.active(s, "model") is None and not self.model_coming(s):      # guard 4
            s.inbox.pop(0)
            s.answers.append(Answer(job, P.refused(f"init_failed: {s.init_failed}"[:200])))
            if op == "task" and s.next_seq == 0 and not s.unsettled:
                s.closer = Closer()
            ctx.commit()
            return self.u1(ctx)
        if bounds.size(s.to_value()) > bounds.state() // 2 and H.archiving(s) and H.cut(s) > 0:   # guard 5
            return self.rest(ctx, now)
        s.inbox.pop(0)                                                  # guard 6
        s.turn = Turn(job, s.next_seq)
        s.turns += 1
        for e in s.events:                                              # a refused archive write is tried again
            if e["arch"] == "failed":
                e["arch"] = "new"
        text = job.req.get("text") or ""
        if job.req.get("input") is not None:
            text = (text + "\n\n" if text else "") + decimals.dumps(job.req["input"], sort_keys=True)
        F.tell(s, "user", text=text)
        ctx.enter(Phase.PREPARE)

    @staticmethod
    def model_coming(s: AgentState) -> bool:
        b = s.held.get(s.active_bindings.get("model", -1))
        return b is not None and b.status in ("WANTED", "ASKED")

    def creator(self, ctx: TransitionContext[AgentState]) -> Endpoint | None:
        for e, r in sorted(ctx.state.rights.items(), key=lambda x: str(x[0])):
            if "converse" in r and self.there(ctx, e):
                return e
        return None

    # ---- PREPARE (II.5.3) ---------------------------------------------------------------------------------------------

    @state(Phase.PREPARE)
    def prepare(self, ctx: TransitionContext[AgentState]) -> None:
        s, now = ctx.state, now_ms()
        self.upkeep(ctx, now)
        self.w(ctx, now)
        t, r = s.turn, s.refresh
        if t is not None and (s.closer is not None or t.stopped):                         # row 1
            return self.end_turn(ctx, "the turn was stopped", "stopped")
        if t is None:
            if r is not None and (s.closer is not None or r.stopped):
                s.answers.append(Answer(r.job, P.refused("closed" if s.closer is not None else "stopped")))
                s.refresh = None
            if s.refresh is None:
                return ctx.enter(Phase.CLOSING if s.closer is not None else Phase.IDLE)
        model = s.held.get(s.active_bindings.get("model", -1))
        src = s.sources.get(f"describe:{s.active_bindings.get('model')}")
        if t is not None and (model is None or model.status == "FAILED" or src is not None and src.failed is not None):   # row 2
            why = (model.why if model is not None else None) or (src.failed if src is not None else None) or s.init_failed or "none"
            return self.end_turn(ctx, f"the model cannot be had: {why}"[:500], "failed", "no_model")
        self.wanted(s)
        if self.asks(ctx):                                                                  # rows 3–7
            return
        if self.missing(s):                                                                 # row 8
            return self.rest(ctx, now)
        if t is None:                                                                       # row 9
            assert r is not None
            found = {"tools": sorted(H.visible(s)), "skills": sorted(s.skill_index), "services": sorted(s.services)}
            s.answers.append(Answer(r.job, bounds.fit(P.ok(found), bounds.answer(), ran=True)))
            s.refresh = None
            return ctx.enter(Phase.CLOSING if s.closer is not None else Phase.IDLE)
        if t.inferences >= H.limits(s)["turn_inferences"]:                                 # row 10
            return self.end_turn(ctx, f"stopped after {t.inferences} inferences", "limit", "turn_inferences")
        req, report, why = H.build_input(s)                                                # row 11
        if why == "compact" and H.compact_on(s) and H.cut(s) > 0:                           # row 12
            s.compaction = Compaction(s.next_inference, s.events[H.cut(s) - 1]["seq"])
            s.next_inference += 1
            return ctx.enter(Phase.COMPACT)
        if why == "compact" and H.compact_on(s) and H.archive_on(s) and any(e["arch"] in ("new", "sent") for e in s.events):
            return self.rest(ctx, now)                                                      # the archive first (U7)
        if why is not None:                                                                 # row 13
            return self.end_turn(ctx, "the context is full", "limit", "context_full")
        if H.model_class(s) != "read" and H.room(s) <= 0:
            return self.end_turn(ctx, "too many effects of unknown outcome", "limit", "unresolved_effects")
        assert model is not None and model.end is not None                                 # row 14
        iid, s.next_inference = s.next_inference, s.next_inference + 1
        shown = {n: [x.binding, x.rev] for n, x in H.visible(s).items()} | {e["name"]: [None, 0] for e in H.own_tools(s)}
        s.inference = Inference(iid, t.seq, shown, list(s.instr_rev), len(t.steer))
        s.last_input = {"inference": iid, "digest": H.input_digest(req), **report, "request": H.clip(req, bounds.answer() // 2)}
        t.inferences += 1
        s.skill_notes = []
        self.ask(ctx, model.end, req, P_.INFER, binding=s.active_bindings["model"], gen=iid)
        ctx.enter(Phase.INFER)

    @staticmethod
    def wanted(s: AgentState) -> None:
        """Roles to be had that the state already shows (no send): the helpers' provider the Registry lists, a Sandbox to
        make from a provider."""
        if H.features(s)["helpers"] and H.limits(s)["depth"] > 0:
            for name, desc in sorted(s.services.items()):
                role = f"provider:{name}"
                if role not in s.active_bindings and (desc.get("kind") == "agents" or name == "agents"):
                    F.bind(s, role, None, "WANTED", name=name)
        if H.features(s)["listings"]:               # a Registry description with a listing, or an MCP server's (I.4.5)
            for name, desc in sorted(s.services.items()):
                role = f"listing:{name}"
                if role not in s.active_bindings and (desc.get("kind") == "mcp" or desc.get("interface") == "mcp"
                                                      or isinstance(desc.get("listing"), dict)):
                    rule = desc.get("listing") if isinstance(desc.get("listing"), dict) else None
                    F.bind(s, role, None, "WANTED", name=name, rule=rule)
        prov = H.sandbox_provider(s)
        if H.features(s)["sandbox"] and "sandbox" not in s.active_bindings and prov is not None and H.active(s, prov) is not None:
            F.bind(s, "sandbox", None, "WANTED", name="std.sandbox", owned=True)

    def asks(self, ctx: TransitionContext[AgentState]) -> bool:
        """Rows 3–7, in one commit: what is wanted and due. Whether anything was sent."""
        s, sent = ctx.state, False
        registry = H.active(s, "registry")
        wanted = [(bid, b) for bid, b in sorted(s.held.items()) if b.status == "WANTED" and s.active_bindings.get(b.role) == bid]
        for bid, b in self.paced(ctx, wanted, lambda _: bounds.SMALL):   # row 3; paced: each send costs about the state
            if b.role == "archive":
                ws = H.active(s, "workspace")
                if ws is None:
                    continue
                self.ask(ctx, ws.end, {"op": "narrow", "prefix": s.home, "mode": "rw"}, P_.WS_NARROW, binding=bid)
            elif b.role == "sandbox" and b.owned:
                prov = H.sandbox_provider(s)
                pb = H.active(s, prov) if prov else None
                if pb is None:
                    continue
                mode = "standalone" if H.active(s, "workspace") is None else "rw"
                self.ask(ctx, pb.end, {"op": "prov", "type": "std.sandbox", "def": {"mode": mode}}, P_.PROV, binding=bid)
            elif registry is not None and isinstance(b.name, str):
                self.ask(ctx, registry.end, {"op": "lookup", "name": b.name}, P_.LOOKUP, binding=bid)
            elif P.env_kind(s.env) != "pending":
                b.status, b.why = "FAILED", "no registry"
                if b.role == "model":
                    s.init_failed = "no model: no registry"
                continue
            else:
                continue
            b.status, sent = "ASKED", True
        due = [(name, x) for name, x in sorted(s.sources.items())
               if F.due(s, name) or x.cursor is not None and x.held != x.gen and not self.asked_now(s, name)]
        for name, x in self.paced(ctx, due, lambda _: 4 * bounds.SMALL):  # rows 4–6 (a source may ask in parts)
            b = s.held.get(x.supplier) if x.supplier is not None else None
            if b is None or b.status != "ACTIVE" or b.end is None or s.active_bindings.get(b.role) != x.supplier:
                continue
            if not name.startswith("describe:") and name != "registry.list" and F.stale(s, f"describe:{x.supplier}"):
                continue                        # a listing's rule and the Workspace's scope root come with its describe
            req, purpose = self.source_request(s, name, b, x)
            if req is None:
                x.held = x.gen                  # nothing to read for it now
                continue
            x.asked = x.gen
            for one in req if isinstance(req, list) else [req]:
                self.ask(ctx, b.end, one, purpose, binding=x.supplier, gen=x.gen, source=name)
            sent = True
        sb = H.active(s, "sandbox")                                     # row 7
        if sb is not None and sb.owned and sb.sandbox is not None:
            bid = s.active_bindings["sandbox"]
            ws = H.active(s, "workspace")
            if sb.sandbox.attach == "NONE" and sb.sandbox.ws is not None and ws is not None:
                scope = (s.describes.get(s.active_bindings["workspace"]) or {}).get("scope") or {}
                sb.sandbox.attach = "NARROWING"
                self.ask(ctx, ws.end, {"op": "narrow", "prefix": scope.get("prefix", "/"), "mode": scope.get("mode", "rw")},
                         P_.WS_NARROW, binding=bid)
                sent = True
            elif sb.sandbox.attach == "NARROWED" and sb.sandbox.ws_end is not None:
                end, sb.sandbox.ws_end, sb.sandbox.attach = sb.sandbox.ws_end, None, "BINDING"
                ctx.transfer(end, via=sb.end)
                self.ask(ctx, sb.end, {"op": "bind", "ws": P.ref(end)}, P_.BIND, binding=bid)
                sent = True
        return sent

    @staticmethod
    def asked_now(s: AgentState, name: str) -> bool:
        return any(p.source == name for p in s.pending.values())

    @staticmethod
    def source_request(s: AgentState, name: str, b: Binding, x: Any) -> tuple[Any, str]:
        """The request that makes source ``name`` current (pure but for the locate step's names, cleared as it starts)."""
        if name.startswith("describe:"):
            return {"op": "describe"}, P_.DESCRIBE
        if name.startswith("list:"):
            rule = b.rule or H.MCP_RULE
            return {"op": rule.get("list_op", "list"), **({"cursor": x.cursor} if x.cursor else {})}, P_.LIST
        if name == "registry.list":
            if not H.features(s)["tools"] and not H.features(s)["helpers"]:
                return None, ""
            return {"op": "list", **({"cursor": x.cursor} if x.cursor else {})}, P_.REG_LIST
        if name == "instr.project":
            if not H.project_on(s):
                return None, ""
            return {"op": "read", "path": H.resolve_path(H.working_root(s), "AGENTS.md")}, P_.PROJECT
        if name == "skills.index":
            if not H.skills_on(s):
                return None, ""
            s.located = {}
            return [{"op": "list", "path": loc} for loc in s.skills[:16]], P_.SKILL_LOCATE
        if name.startswith("skill:"):
            n = name.removeprefix("skill:")
            loc = s.located.get(n)
            if loc is None or not H.skills_on(s):
                return None, ""
            return {"op": "read", "path": f"{loc.rstrip('/')}/{n}/SKILL.md", "length": 4096}, P_.SKILL_INDEX
        return None, ""

    @staticmethod
    def missing(s: AgentState) -> bool:
        """Row 8: an answer that a needed source or binding still waits for."""
        for bid, b in s.held.items():
            if s.active_bindings.get(b.role) == bid and (b.status == "ASKED" or b.status == "WANTED" and b.role == "model"):
                return True
        sb = H.active(s, "sandbox")
        if sb is not None and sb.sandbox is not None and sb.sandbox.attach in ("NARROWING", "BINDING", "NARROWED"):
            return True
        for x in s.sources.values():
            b = s.held.get(x.supplier) if x.supplier is not None else None
            if b is not None and b.status == "ACTIVE" and s.active_bindings.get(b.role) == x.supplier and x.held != x.gen:
                return True
        return False

    # ---- answering the turn (II.5.8) -------------------------------------------------------------------------------

    def end_turn(self, ctx: TransitionContext[AgentState], text: str, status: str, reason: str | None = None) -> None:
        s, t = ctx.state, ctx.state.turn
        assert t is not None
        s.inference, s.compaction = None, None
        said: dict = {**H.text_result(text), "status": status, **({"reason": reason} if reason else {})}
        if t.job.req["op"] == "task":           # told only in the last answer (B3), its event with it (A2)
            if s.closer is None:
                s.closer = Closer()
            s.closer.task, s.closer.result, s.closer.seq, s.closer.text = t.job, said, t.seq, text
        else:                                   # the reply in this commit, with its record
            F.tell(s, "answer", text=text)
            untold = [u for u in s.unsettled if not u.told and not u.given]
            for u in untold:
                u.told = True
            if untold:
                said["unknown"] = [H.unknown_item(u) for u in untold][:64]
            self.answer(ctx, t.job, bounds.fit(P.ok(said), bounds.answer(), ran=True))
            if s.once and s.closer is None:
                s.closer = Closer()
        if t.stopped:                           # a stopped turn's runs are stopped with it; a turn that ends keeps them
            for x in s.started:
                if x.turn == t.seq:
                    x.due = True
        s.approvals = [a for a in s.approvals if a.expires.get("until") != f"turn:{t.seq}"]
        s.plan = None
        s.turn = None
        ctx.enter(Phase.CLOSING if s.closer is not None else Phase.IDLE)

    # ---- INFER (II.5.4) -----------------------------------------------------------------------------------------------

    @state(Phase.INFER)
    def infer(self, ctx: TransitionContext[AgentState]) -> None:
        s, now = ctx.state, now_ms()
        self.upkeep(ctx, now)
        self.w(ctx, now)
        t, i = s.turn, s.inference
        assert t is not None and i is not None
        if s.closer is not None or t.stopped:                           # guard 1
            return self.end_turn(ctx, "the turn was stopped", "stopped")
        if i.obsolete:                                                  # guard 2
            s.inference = None
            return ctx.enter(Phase.PREPARE)
        if i.answer is None:                                            # guard 3
            return self.rest(ctx, now)
        a = H.answer(i.answer)
        if "status" in a:                                               # guard 4
            if P.is_answer(i.answer) and P.outcome(i.answer) == "uncertain" and H.model_class(s) != "read" \
                    and P.uncertain_call(i.answer):
                F.unsettle(s, s.active_bindings["model"], {"tool": "model", "op": "infer"}, "", "", P.uncertain_call(i.answer), None)
            return self.end_turn(ctx, a["end"], "failed", a["reason"])
        if "end" in a:
            if i.steer_shown == len(t.steer):                           # guard 5
                return self.end_turn(ctx, a["end"], "completed")
            F.tell(s, "assistant", text=a["end"], calls=[])             # guard 6
            s.inference = None
            if t.inferences < H.limits(s)["turn_inferences"]:
                return ctx.enter(Phase.PREPARE)
            return self.end_turn(ctx, a["end"], "limit", "steer_unapplied")
        calls = a["calls"]
        F.tell(s, "assistant", text=a["text"], calls=[{"id": c["id"], "name": c["name"], "input": c["input"]} for c in calls])
        s.inference = None
        if t.calls + len(calls) > H.limits(s)["turn_tool_calls"]:       # guard 7
            for c in calls:
                F.tell(s, "result", cid=c["id"], content=P.refused("not_run"))
            return self.end_turn(ctx, "too many tool calls", "limit", "turn_tool_calls")
        t.calls += len(calls)                                           # guard 8
        extra = 0
        for c in calls:
            w = self.checked(s, c, i, t, extra)
            if isinstance(w, Work):
                s.work[c["id"]] = w
                extra += w.binding is not None and H.may_effect(s, w.binding, w.req.get("op", ""))
            else:
                F.tell(s, "result", cid=c["id"], content=w)
        ctx.enter(Phase.ACT)

    @staticmethod
    def checked(s: AgentState, c: dict, i: Inference, t: Turn, extra: int) -> Work | dict:
        """ACT's checks 1–6 (II.5.5), at the commit that creates the work: the work, or the call's result."""
        name, inp, cid = c["name"], c["input"], c["id"]
        if name not in i.shown:
            x = s.tool_table.get(name)
            return P.refused("tool_withdrawn" if x is not None and x.hidden == "withdrawn" else "unknown_tool")
        if name == H.SKILL_LOAD:
            n = inp.get("name")
            if n in s.disabled_skills:
                return P.refused("skill_disabled")
            if not isinstance(n, str) or n not in s.skill_index:
                return P.refused("unknown_skill")
            return Work(cid, t.seq, name, "OWN", own={"step": "load", "name": n})
        if name == H.PLAN_TOOL:
            if s.plan is not None:
                return P.refused("plan_pending")
            got = H.plan_check(s, inp, i.shown)
            if isinstance(got, str):
                return P.refused(f"bad_plan: {got}")
            s.plan = Plan(cid, t.seq, got[0], got[1])
            return Work(cid, t.seq, name, "OWN", own={"step": "plan"})
        if name in H.AGENT_TOOLS:
            return Work(cid, t.seq, name, "OWN", own={"step": "new", "input": inp})
        x = s.tool_table.get(name)
        if x is None or x.hidden is not None:
            return P.refused("tool_withdrawn" if x is not None and x.hidden == "withdrawn" else "unknown_tool")
        b = s.held.get(x.binding) if x.binding is not None else None
        if [x.binding, x.rev] != i.shown[name] or b is None or b.status != "ACTIVE":
            return P.refused("tool_changed")
        req = H.build_request(s, x.entry, inp, H.needs_approval(s, name))
        if isinstance(req, str):
            return P.refused(req)
        digest = H.effect_digest(b.role, x.entry, inp)
        safe = H.effects_of(s, x.binding).get("repeat_safe") is True
        if any(u.digest == digest and not u.given and not (u.fenced and safe) for u in s.unsettled):
            return P.refused("uncertain_not_repeated")
        if (H.may_effect(s, x.binding, req["op"]) or x.entry.get("stop")) and H.room(s) - extra <= 0:
            return P.refused("unresolved_effects")
        cred = x.entry.get("credential")
        return Work(cid, t.seq, name, "CHECKED", binding=x.binding, tool_rev=x.rev, req=req, digest=digest,
                    input_digest=H.input_digest(req), scope=H.scope_of(s, x.binding, x.entry),
                    cred=[cred["resource"], cred.get("scope")] if cred else None)

    # ---- ACT (II.5.5) -------------------------------------------------------------------------------------------------

    @state(Phase.ACT)
    def act(self, ctx: TransitionContext[AgentState]) -> None:
        s, now = ctx.state, now_ms()
        self.upkeep(ctx, now)
        self.w(ctx, now)
        t = s.turn
        assert t is not None
        if s.closer is not None or t.stopped:                           # guard 1
            F.stop_work(s, t.seq)
            if not any(w.turn == t.seq and w.status != "SENT" and not self.helper_open(s, n) for n, w in s.work.items()):
                return self.end_turn(ctx, "the turn was stopped", "stopped")
            return self.rest(ctx, now)
        ask = H.active(s, "interaction")
        conv = stream.conversation_of(s.stream)
        mine = [n for n, w in s.work.items() if w.turn == t.seq]
        sent = sum(s.work[n].status == "SENT" or self.helper_open(s, n) for n in mine)
        for n in self.paced(ctx, mine, lambda n: bounds.size(s.work[n].req) if n in s.work else 0):
            w = s.work.get(n)
            if w is None:
                continue
            x = s.tool_table.get(w.tool)
            if w.status == "CHECKED" and H.needs_approval(s, w.tool) and w.approval is None:   # guard 2
                step = next((a for a in s.approvals if a.range is not None and H.covers(a, w, s, t.seq)), None)
                if step is not None:
                    w.status, w.approval = "APPROVED", step
                elif ask is not None and x is not None and H.fits_question(w.req):
                    about = {"tool": w.tool, "binding": H.binding_name(s, w.binding), "operation": w.req["op"],
                             "revision": H.tool_revision(x), "input": w.req, "input_digest": w.input_digest, "scope": w.scope,
                             "expires": {"uses": 1, "until": f"turn:{t.seq}"}}
                    w.status = "ASKING"
                    self.ask(ctx, ask.end, {"op": "ask", "question": H.question_text(w.tool, w.req), "kind": "approve",
                                            "about": about, **({"conversation": conv} if conv else {})},
                             P_.APPROVE, binding=s.active_bindings["interaction"], work=n)
                    continue
                else:
                    F.result(s, n, P.refused("not_approved: too_long" if ask is not None else "not_approved: no one to ask"))
                    continue
            if w.cred is not None and w.status in ("CHECKED", "APPROVED") and self.cred_key(w) not in s.credentials:   # guard 3
                auth = H.active(s, "auth")
                if auth is None:
                    F.result(s, n, P.refused("no_credential"))
                    continue
                w.status = "CREDENTIAL"
                self.ask(ctx, auth.end, {"op": "acquireCredential", "resource": w.cred[0], **({"scope": w.cred[1]} if w.cred[1] else {})},
                         P_.CREDENTIAL, binding=s.active_bindings["auth"], work=n)
                continue
            if w.status == "CONSENT":
                pending = w.auth_pending if isinstance(w.auth_pending, dict) else {}
                if w.consents < 2 and ask is not None and str(pending.get("url", "")).startswith(("https://", "http://")):
                    w.consents, w.status = w.consents + 1, "CONSENTING"
                    service, url = w.cred[0] if w.cred else "?", pending["url"]
                    self.ask(ctx, ask.end, {"op": "ask", "kind": "authorize", "about": {"service": service, "url": url},
                                            "question": f"Authorize access to {service}: open {url} and answer done or deny.",
                                            **({"conversation": conv} if conv else {})},
                             P_.AUTHORIZE, binding=s.active_bindings["interaction"], work=n)
                else:
                    F.result(s, n, P.refused("not_authorized"))
                continue
            if w.status == "AUTHORIZED":
                auth = H.active(s, "auth")
                if auth is None:
                    F.result(s, n, P.refused("no_credential"))
                    continue
                w.status = "CREDENTIAL"
                self.ask(ctx, auth.end, {"op": "resolveAuthorization", "pending": (w.auth_pending or {}).get("pending")},
                         P_.CREDENTIAL, binding=s.active_bindings["auth"], work=n)
                continue
            ready = w.status == "APPROVED" or w.status == "CHECKED" and not H.needs_approval(s, w.tool)
            if ready and sent < H.limits(s)["parallel_calls"]:                                 # guard 4
                b = s.held.get(w.binding) if w.binding is not None else None
                if b is None or b.status != "ACTIVE" or s.active_bindings.get(b.role) != w.binding or x is None or x.binding != w.binding:
                    F.result(s, n, P.refused("tool_changed"))
                    continue
                if w.approval is not None and w.approval.range is not None:
                    held = next((y for y in s.approvals if y == w.approval and H.covers(y, w, s, t.seq)), None)
                    if held is None:
                        w.status, w.approval = "CHECKED", None
                        continue
                    held.used += 1
                elif w.approval is not None and not H.covers(w.approval, w, s, t.seq):
                    F.result(s, n, P.refused("not_approved: changed"))
                    continue
                req = dict(w.req)
                if w.cred is not None:
                    req[x.entry["credential"]["field"]] = s.credentials[self.cred_key(w)]["ref"]
                w.status = "SENT"
                sent += 1
                self.ask(ctx, b.end, req, P_.INVOKE, binding=w.binding, work=n)
                continue
            if w.status == "OWN":                                                              # guard 5
                sent += self.own(ctx, n, w, t)
        if not any(w.turn == t.seq for w in s.work.values()):                                  # guard 6
            return ctx.enter(Phase.PREPARE)
        self.rest(ctx, now)                                                                     # guard 7

    @staticmethod
    def cred_key(w: Work) -> str:
        assert w.cred is not None
        return f"{w.cred[0]} {w.cred[1] or ''}"

    @staticmethod
    def helper_open(s: AgentState, n: str) -> bool:
        return any(p.work == n and p.purpose == P_.HELPER for p in s.pending.values())

    def own(self, ctx: TransitionContext[AgentState], n: str, w: Work, t: Turn) -> int:
        """Guard 5: one step of an Agent's own tool. How many calls to helpers it holds open."""
        s = ctx.state
        step = (w.own or {}).get("step")
        if any(p.work == n for p in s.pending.values()):
            return int(self.helper_open(s, n))
        if step == "load":
            name = w.own["name"]
            k, ws = s.skill_index.get(name), H.active(s, "workspace")
            if k is None or ws is None:
                F.result(s, n, P.refused("unknown_skill"))
            elif k.state == "LOADED" and k.body is not None:
                F.result(s, n, P.ok({"loaded": name}))
            else:
                k.state = "LOADING"
                self.ask(ctx, ws.end, {"op": "read", "path": f"{k.location.rstrip('/')}/{name}/SKILL.md"}, P_.SKILL_BODY,
                         binding=s.active_bindings["workspace"], work=n, source=f"skill:{name}")
            return 0
        if step == "plan":
            return self.ask_plan(ctx, n, w, t)
        if step in ("asked", "closing"):
            return 0
        return self.helper_step(ctx, n, w)

    def ask_plan(self, ctx: TransitionContext[AgentState], n: str, w: Work, t: Turn) -> int:
        """A plan ``CANDIDATE`` asked as one question (II.5.15), its steps checked again against the tools now."""
        s = ctx.state
        pl, ask = s.plan, H.active(s, "interaction")
        if pl is None or pl.work != n:
            F.result(s, n, P.refused("bad_plan: gone"))
            return 0
        for st in pl.steps:
            x = s.tool_table.get(st["tool"])
            if x is None or x.rev != st["tool_rev"] or H.binding_name(s, x.binding) != st["binding"]:
                F.result(s, n, P.refused("bad_plan: tool_changed"))
                s.plan = None
                return 0
        if ask is None:
            F.result(s, n, P.ok({"approved": False, "steps": len(pl.steps)}))
            s.plan = None
            return 0
        steps = [{k: v for k, v in st.items() if k != "tool_rev"} for st in pl.steps]
        conv = stream.conversation_of(s.stream)
        text = "Approve this plan? " + "; ".join(f"{st['tool']}: {st['reason']}" for st in steps)
        pl.status = "ASKED"
        pl.call = self.ask(ctx, ask.end, {"op": "ask", "question": text[:4000], "kind": "plan",
                                          "about": {"plan": steps, "expires": {"uses": pl.uses, "until": f"turn:{t.seq}"}},
                                          **({"conversation": conv} if conv else {})},
                           P_.PLAN, binding=s.active_bindings["interaction"], work=n)
        w.own = {**(w.own or {}), "step": "asked"}
        return 0

    # ---- helpers (II.5.12) ---------------------------------------------------------------------------------------------

    def helper_step(self, ctx: TransitionContext[AgentState], n: str, w: Work) -> int:
        s = ctx.state
        inp = (w.own or {}).get("input") or {}
        if w.tool in ("agent__task", "agent__start"):
            return self.make_helper(ctx, n, w, inp, once=w.tool == "agent__task")
        name = inp.get("helper")
        c = s.helpers.get(name) if isinstance(name, str) else None
        if c is None or c.end is None or c.status in ("ENDED", "GIVEN_UP"):
            F.result(s, n, P.refused("unknown_helper"))
            return 0
        if w.tool == "agent__message":
            if c.status != "READY":
                F.result(s, n, P.refused("busy"))
                return 0
            c.status, c.task = "WORKING", n
            req = {"op": "message", **{k: inp[k] for k in ("text", "input") if k in inp}}
        elif w.tool == "agent__steer":
            req = {"op": "steer", "text": inp.get("text", ""), "apply": inp.get("apply", "next")}
        elif w.tool in ("agent__inspect", "agent__stop"):
            req = {"op": w.tool.removeprefix("agent__")}
        else:                                                           # agent__close: U9 sends it, W1 bounds the wait
            if c.close is None:
                c.close_due = True
            c.task = n
            w.own = {**(w.own or {}), "step": "closing"}
            return 0
        self.ask(ctx, c.end, req, P_.HELPER, helper=name, work=n)
        return 1

    def make_helper(self, ctx: TransitionContext[AgentState], n: str, w: Work, inp: dict, once: bool) -> int:
        """``agent__task``/``agent__start``: ``prov``, then the setup ends (Workspace ``narrow``, a derived end per listing,
        Auth ``derive``), then ``task`` or ``configure`` with those ends and a duplicate of the Model's end transferred."""
        s = ctx.state
        c = s.helpers.get(w.helper) if w.helper else None
        if c is None:
            live = sum(x.status not in ("ENDED", "GIVEN_UP") for x in s.helpers.values())
            prov = H.agent_provider(s)
            pb = H.active(s, prov) if prov else None
            if pb is None or live >= H.limits(s)["helpers"]:
                F.result(s, n, P.refused("unavailable" if pb is None else "too_many_helpers"))
                return 0
            prefix = inp.get("prefix")
            spec = {k: inp[k] for k in ("text", "input", "allow", "write") if k in inp}
            spec["prefix"] = H.resolve_path(H.working_root(s), prefix) if isinstance(prefix, str) else H.working_root(s)
            name, s.next_helper = f"h{s.next_helper}", s.next_helper + 1
            s.helpers[name] = Child("MAKING", once=once, task=n, spec=spec, ws=s.active_bindings.get("workspace"))
            w.helper = name
            lim = {**H.limits(s), "depth": H.limits(s)["depth"] - 1}
            definition = {"limits": lim, "once": once, "features": {k: v for k, v in H.features(s).items() if k != "model"}}
            self.ask(ctx, pb.end, {"op": "prov", "type": self.type, "def": definition}, P_.HELPER, helper=name, work=n)
            return 1
        name = w.helper
        if c.end is None or c.status in ("ENDED", "GIVEN_UP"):
            return 0
        spec = c.spec or {}
        step = (w.own or {}).get("step")
        if step == "new":
            allow, asked, resources, same = spec.get("allow"), [], set(), []
            ws = H.active(s, "workspace")
            if ws is not None and H.features(s)["workspace"]:
                self.ask(ctx, ws.end, {"op": "narrow", "prefix": spec["prefix"], "mode": "rw" if spec.get("write") else "r"},
                         P_.HELPER, helper=name, work=n, source="workspace")
                asked.append("workspace")
            for role, bid in sorted(s.active_bindings.items()):
                b = s.held.get(bid)
                if not role.startswith("listing:") or b is None or b.status != "ACTIVE" or b.end is None:
                    continue
                names = [t for t, x in s.tool_table.items() if x.binding == bid and (allow is None or t in allow)]
                if allow is not None and not names:
                    continue
                resources |= {s.tool_table[t].entry["credential"]["resource"] for t in names if s.tool_table[t].entry.get("credential")}
                if (s.describes.get(bid) or {}).get("ends") == "open":
                    same.append(role)           # an open server: a duplicate (delegation same, mcp.md §3)
                    continue
                pre = H.role_prefix(s, role) + "__"
                req = {"op": "narrow", "tools": [t.removeprefix(pre) for t in names]} \
                    if allow is not None and isinstance(b.delegation, dict) and "narrow" in b.delegation else {"op": "derive"}
                self.ask(ctx, b.end, req, P_.HELPER, helper=name, work=n, source=role)
                asked.append(role)
            auth = H.active(s, "auth")
            if auth is not None:
                self.ask(ctx, auth.end, {"op": "derive", "grants": [{"resource": r} for r in sorted(resources)]},
                         P_.HELPER, helper=name, work=n, source="auth")
                asked.append("auth")
            c.wants, c.spec = asked, {**spec, "same": same}
            w.own = {**(w.own or {}), "step": "setup"}
            return 1
        if step != "setup" or c.wants:
            return 0
        ends = dict(c.ends)
        model = H.active(s, "model")
        if model is not None:
            ends["model"] = ctx.duplicate(model.end)
        for role in spec.get("same") or []:
            b = H.active(s, role)
            if b is not None:
                ends[role] = ctx.duplicate(b.end)
        given = {r: P.ref(e) for r, e in ends.items()}
        if H.relay_on(s):                                               # its questions come back through the Agent
            relay = ctx.duplicate(c.end)
            s.relay_ends[relay], s.rights[relay] = name, ["relay"]
            given["interaction"] = P.ref(relay.dual)
        for e in ends.values():
            ctx.transfer(e, via=c.end)
        c.ends = {}
        if c.once:
            req = {"op": "task", **{k: spec[k] for k in ("text", "input") if k in spec}, "bindings": given,
                   **({"allow": spec["allow"]} if isinstance(spec.get("allow"), list) else {})}
            if "text" not in req and "input" not in req:
                req["text"] = ""
            c.status = "WORKING"
        else:
            req = {"op": "configure", "bindings": given}
        w.own = {**(w.own or {}), "step": "task"}
        self.ask(ctx, c.end, req, P_.HELPER, helper=name, work=n)
        return 1

    # ---- COMPACT (II.5.6) ---------------------------------------------------------------------------------------------

    @state(Phase.COMPACT)
    def compact(self, ctx: TransitionContext[AgentState]) -> None:
        s, now = ctx.state, now_ms()
        self.upkeep(ctx, now)
        self.w(ctx, now)
        t, c = s.turn, s.compaction
        assert t is not None and c is not None
        if s.closer is not None or t.stopped:                           # guard 1
            return self.end_turn(ctx, "the turn was stopped", "stopped")
        upto = [e for e in s.events if e["seq"] <= c.through]
        if H.archive_on(s) and any(e["arch"] in ("new", "sent") for e in upto):   # guard 2
            return self.rest(ctx, now)
        if any(e["arch"] == "failed" for e in upto):                    # guard 3
            t.compact_failed, s.compaction = True, None
            return ctx.enter(Phase.PREPARE)
        model = H.active(s, "model")
        if not c.asked:                                                 # guard 4
            if model is None:
                t.compact_failed, s.compaction = True, None
                return ctx.enter(Phase.PREPARE)
            c.asked = True
            self.ask(ctx, model.end, H.summarize_request(s.summary, upto, H.limits(s)["summary_chars"]), P_.SUMMARY,
                     binding=s.active_bindings["model"], gen=c.id)
            return None
        if c.answer is None:                                            # guard 5
            return self.rest(ctx, now)
        text = H.summary_of(c.answer)
        if text is not None:                                            # guard 6
            s.summary, s.summary_through = text[:H.limits(s)["summary_chars"]], c.through
            s.events = [e for e in s.events if e["seq"] > c.through]
        else:                                                           # guard 7
            t.compact_failed = True
        s.compaction = None
        ctx.enter(Phase.PREPARE)

    # ---- CLOSING (II.5.7) ---------------------------------------------------------------------------------------------

    @state(Phase.CLOSING)
    def closing(self, ctx: TransitionContext[AgentState]) -> None:
        s, now = ctx.state, now_ms()
        if s.closer is None:
            s.closer = Closer()
        self.upkeep(ctx, now)
        self.w(ctx, now)
        if not s.last_sent:
            self.closing_rows(ctx)                                      # C1–C11a
            ctx.commit()
            self.upkeep(ctx, now)
            if self.holding(ctx):
                return self.rest(ctx, now)
            self.last_answer(ctx)                                       # C12
            ctx.commit()
        self.hand_over(ctx)                                             # C13
        if any(not u.given for u in s.unsettled) or s.pending or s.answers or s.askers or self.archive_owed(s):   # C14
            return self.rest(ctx, now)
        for bid, b in list(s.held.items()):                             # the exit: every end given back
            if b.end is not None and ctx.owns(b.end):
                ctx.transfer(b.end, via=b.end)
            F.gone_binding(s, bid)
        s.active_bindings = {}
        self.give_back(ctx)
        ctx.enter(Phase.ENDED)

    def closing_rows(self, ctx: TransitionContext[AgentState]) -> None:
        """C1–C11 together: recorded so that nothing new starts and everything open comes to an end."""
        s = ctx.state
        for job in s.inbox:                                             # C1
            s.answers.append(Answer(job, P.refused("closed")))
        s.inbox = []
        if s.refresh is not None:
            s.answers.append(Answer(s.refresh.job, P.refused("closed")))
            s.refresh = None
        for n, w in list(s.work.items()):                               # unsent work: nothing will send it now
            if w.status != "SENT" and not any(p.work == n for p in s.pending.values()) \
                    and not (w.helper and w.helper in s.helpers and s.helpers[w.helper].status not in ("ENDED", "GIVEN_UP")):
                F.result(s, n, P.refused("closed"))
        for x in s.started:                                             # C4
            x.due = True
        for c in s.helpers.values():                                    # C5
            if c.status not in ("ENDED", "GIVEN_UP") and c.close is None:
                c.close_due = True
        for k, p in s.pending.items():                                  # C6: every question to interaction, the Model's own
            mine = p.purpose == P_.INVOKE and p.binding is not None and p.binding in s.held \
                and s.held[p.binding].role == "interaction"             # (an ``interaction__ask``) included
            if (p.purpose in QUESTIONS or mine) and k not in s.withdrawals:
                s.withdrawals.append(k)
        for k, r in list(s.relayed.items()):                            # C7
            if r.call is None:
                del s.relayed[k]
                s.answers.append(Answer(r.job, P.refused("withdrawn")))
        for u in s.unsettled:                                           # C8
            b = s.held.get(u.binding)
            if not u.given and u.end is None and not u.asked_end and not u.end_refused and u.call_id and u.end_wait == 0 \
                    and b is not None and b.end is not None:
                u.end_due = True
        sb = s.active_bindings.get("sandbox")                           # C11
        if sb is not None and s.held[sb].owned and s.held[sb].status == "ACTIVE":
            F.release(s, sb)
        for bid in list(s.active_bindings.values()):                    # a role not had yet: never asked for now
            b = s.held.get(bid)
            if b is not None and b.status in ("WANTED", "FAILED"):
                F.release(s, bid)

    def holding(self, ctx: TransitionContext[AgentState]) -> bool:
        """Whether C2–C11a still hold the last answer back (C12's condition, negated)."""
        s = ctx.state
        retry = {u.binding for u in s.unsettled if u.end_wait > 0}
        for p in s.pending.values():
            c = s.helpers.get(p.helper or "") if p.purpose == P_.HELPER else None
            if p.purpose == P_.HELPER and (c is None or c.status == "GIVEN_UP"):
                continue
            if p.purpose == P_.RESOLVER and p.binding in retry:
                continue
            return True
        if s.work or s.started or s.relayed or s.answers or s.narrows or s.notices:
            return True
        if any(c.status != "GIVEN_UP" for c in s.helpers.values()):
            return True
        if any(not u.given and (u.resolving is not None or u.next is not None or u.end_due and u.end_wait == 0) for u in s.unsettled):
            return True
        if any(b.status in ("DISPOSE_DUE", "DISPOSING") for b in s.held.values()):
            return True
        return self.archive_owed(s)

    @staticmethod
    def archive_owed(s: AgentState) -> bool:
        """Events still to be archived, with room to write them."""
        return H.archive_on(s) and any(e["arch"] == "sent" or e["arch"] == "new" and H.room(s) > 0 for e in s.events)

    def last_answer(self, ctx: TransitionContext[AgentState]) -> None:
        """The last answer, one commit (II.5.7): to the ``task`` its ``TurnResult``, to ``close`` its result, to a ``Stop``
        the ``ended`` notice; the resolver ends with exactly one of them, ``given`` only for those transferred."""
        s = ctx.state
        cl = s.closer
        assert cl is not None
        new = [e for e in s.events if e["arch"] == "new"]
        if H.archive_on(s) and new:
            self.leftover(s, {"what": f"archive {new[0]['seq']}–{new[-1]['seq']}", "out": P.refused("unresolved_effects")})
        targets: list[tuple[str, Any]] = [(k, j) for k, j in (("task", cl.task), ("close", cl.job))
                                          if j is not None and self.there(ctx, j.via)]
        if cl.stop is not None and self.there(ctx, cl.stop):
            targets.append(("stop", cl.stop))
        via = (targets[0][1].via if isinstance(targets[0][1], Job) else targets[0][1]) if targets else None
        designated = s.handover_ep if via is None and s.handover_ep is not None and self.there(ctx, s.handover_ep) else None
        to = via or designated
        if cl.task is not None and cl.text is not None:
            F.tell(s, "answer", text=cl.text)          # archived after it, before the end (C14)
        handed = self.hand(ctx, to, last=True)
        leftovers = [{k: v for k, v in x.items() if k != "helper"} for x in s.leftovers]
        for name, c in list(s.helpers.items()):                         # a GIVEN_UP helper's end goes with it
            if c.status != "GIVEN_UP":
                continue
            for k in [k for k, p in s.pending.items() if p.helper == name]:
                del s.pending[k]
                s.calls.pop(k, None)
            for x in leftovers:
                if x.get("what") == f"helper {name}" and c.end is not None and to is not None and ctx.owns(c.end):
                    ctx.transfer(c.end, via=to)
                    x["ep"] = P.ref(c.end)
            del s.helpers[name]
        plain = {k: v for k, v in handed.items() if k != "resolvers"}
        for i, (kind, target) in enumerate(targets):
            part = handed if i == 0 else plain
            if kind == "task":
                assert cl.result is not None
                out = {**cl.result, **{k: v for k, v in part.items() if k != "unknown" or v}}
                self.answer(ctx, target, P.ok({**out, **({"leftovers": leftovers} if leftovers else {})}))
            elif kind == "close":                   # its fields only when they say something (I.4.1)
                self.answer(ctx, target, P.ok({k: v for k, v in {**part, "leftovers": leftovers}.items() if v}))
            else:
                ctx.send(target, Ended(unknown=part["unknown"], resolvers=part.get("resolvers"), more=part["more"],
                                       leftovers=leftovers))
        if designated is not None:
            ctx.send(designated, Handover(unknown=handed["unknown"], resolvers=handed.get("resolvers"), more=handed["more"],
                                          leftovers=leftovers))
        s.heir = to
        env = P.ep(P.env_ref(s.env)) if P.env_kind(s.env) == "endpoint" else None
        if s.joined and env is not None and self.there(ctx, env):
            ctx.send(env, P.Leave())
        for x in s.tool_table.values():
            x.hidden = x.hidden or "closed"
        for bid, b in list(s.held.items()):                             # every end given back that nothing still needs
            if any(u.binding == bid and not u.given for u in s.unsettled) or any(p.binding == bid for p in s.pending.values()):
                continue
            if b.role == "archive" and self.archive_owed(s):
                continue
            if b.sandbox is not None and b.sandbox.ws_end is not None and ctx.owns(b.sandbox.ws_end):
                ctx.transfer(b.sandbox.ws_end, via=b.sandbox.ws_end)
            if b.end is not None and ctx.owns(b.end):
                ctx.transfer(b.end, via=b.end)
            F.gone_binding(s, bid)
        s.active_bindings = {r: bid for r, bid in s.active_bindings.items() if bid in s.held}
        s.leftovers, s.last_sent = [], True

    def hand_over(self, ctx: TransitionContext[AgentState]) -> None:
        """C13: entries holding a resolver end, not given, with the heir gone: to the designated party only, never the
        admin end; with none, they stay (B4)."""
        s = ctx.state
        if not any(not u.given and u.end is not None for u in s.unsettled):
            return
        if s.heir is not None and self.there(ctx, s.heir):
            return
        m = s.handover_ep
        if m is None or m == s.heir or not self.there(ctx, m):
            return
        handed = self.hand(ctx, m)
        ctx.send(m, Handover(unknown=handed["unknown"], resolvers=handed.get("resolvers"), more=handed["more"]))
        s.heir = m
        ctx.commit()

    # ---- ENDED (II.5.9) -----------------------------------------------------------------------------------------------

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[AgentState]) -> None:
        if not ctx.view.endpoints:
            return ctx.terminate()
        self.u1(ctx)
        self.release_keys(ctx)
        for e in list(ctx.view.endpoints):
            if ctx.owns(e.dual):
                if e.sign == "+" and not ctx.view.unread(e) and not ctx.view.unread(e.dual):
                    ctx.close(e)
            elif not ctx.view.unread(e):
                ctx.transfer(e, via=e)
        return None
