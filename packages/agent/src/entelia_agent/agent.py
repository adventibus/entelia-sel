"""The General Agent (``std.agent``; docs/spec/executors/agent.md Part II). Handlers (``handlers.py``) only digest
messages into the state. The state functions here act, under README §8a: **one responsibility per state function, one
logical step per activation**, the next step reached by an explicit ``ctx.enter`` into a later activation (II.5.0).

- Four **selectors** (``IDLE``, ``PREPARE``, ``ACT``, ``CLOSING``) read the state and enter the one specialised state
  whose start condition holds, or rest. They send nothing.
- Each **specialised** state does one logical step of its own responsibility: it sends the requests it owns that are
  wanted (independent ones together), takes the answers its handlers recorded, or acts on a deadline it owns; then it
  enters ``home(s)``. Its start condition is the same pure ``has_*`` predicate its selector reads.
- The **ending** states (``HANDOVER``, ``ENDED``) answer last, transfer every duty, and terminate.

Every state function begins with the upkeep U (II.5.1): bookkeeping only (queued answers, returned ends, narrowed ends,
notices, give-backs of released bindings, key releases); it never starts a request. Which state may add a ``pending``
entry of each purpose is ``state.OWNER``; ``check`` enforces it at every commit (invariant 25).

``harness`` is pure (the Model's input, tool entries, digests, ``inspect``); ``flows`` changes the state for steps shared
by handlers and state functions. Nothing is kept in a Worker's memory: every decision reads committed state. Every
deadline is a committed due on its own record (``PendingCall.due``, ``Unsettled.end_next``); ``ARM_WAIT`` keeps a
``std.wait`` for the earliest (timing.md Pattern B), whose ``woke`` only ends a rest: each owner compares its own due
with the time. A selector with nothing to do rests with no hint (II.5.1, Time)."""

from __future__ import annotations

from typing import Any

from entelia.raw import Endpoint
from entelia.standard import StandardExecutor, TransitionContext, state
from entelia_std import bounds, decimals, stream, timing
from entelia_std import protocol as P
from entelia_std.keyed import Answer, Job, mentioned

from . import flows as F
from . import harness as H
from .handlers import Ended, Handlers, jobs, keyof
from .harness import LIMITS
from .state import (DUTIES, EFFECT_STEPS, OWNER, P_, QUESTIONS, SELECTORS, AgentState, Child, Closer, Compaction,
                    Inference, Notice, PendingCall, Phase, Plan, Refresh, Turn, Work)


def now_ms() -> int:
    """The Worker's clock (``timing.clock``): read once per activation by the state function (II.5.1, Time)."""
    return timing.clock()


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
                "properties": {k: {"type": "integer", "minimum": 1 if k == "waits" else 0,
                                   "maximum": 86_400_000 if k == "resolver_max_ms" else 1000000} for k in LIMITS}}
FEATURE_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {k: {"type": "boolean"} for k in H.FEATURES}}
NAMES = {"type": "array", "maxItems": 64, "items": {"type": "string", "maxLength": 128}}
HANDS = 16                                  # resolver ends carried by one answer; the rest via ``unresolved``
APPROVE_CHOICES = ("approve", "deny")       # I.6.2: the answers an approval or plan question names, read from ``choice``
CONSENT_CHOICES = ("done", "deny")

# Wait classes (II.5.2): progress calls wait ``call_wait_ms``, questions ``question_wait_ms``, a helper's ``task`` and
# ``message`` ``helper_wait_ms``, a helper's ``close`` and a ``dispose`` ``close_waits_ms[sent − 1]`` (repeated, then given
# up); every other call has no bound. A setting that is off gives no due.
PROGRESS = (P_.DESCRIBE, P_.LOOKUP, P_.REG_LIST, P_.LIST, P_.PROJECT, P_.SKILL_LOCATE, P_.SKILL_INDEX, P_.SKILL_BODY,
            P_.PROV, P_.WS_NARROW, P_.BIND, P_.CREDENTIAL, P_.INFER, P_.SUMMARY, P_.INVOKE)
# Calls that carry no effect and no duty: at ending, past their deadline, they do not hold the last answer (II.5.2). An
# ``infer`` or an Auth call is effect-free only by its ``sent.may_effect`` (``Agent.effect_free``).
EFFECT_FREE = (P_.DESCRIBE, P_.LOOKUP, P_.REG_LIST, P_.LIST, P_.PROJECT, P_.SKILL_LOCATE, P_.SKILL_INDEX, P_.SKILL_BODY,
               P_.WS_NARROW, *QUESTIONS)
SOURCES_OF = {Phase.DISCOVER: (P_.REG_LIST,), Phase.LOAD_TOOLS: (P_.DESCRIBE, P_.LIST), Phase.LOAD_INSTRUCTIONS: (P_.PROJECT,),
              Phase.DISCOVER_SKILLS: (P_.SKILL_LOCATE, P_.SKILL_INDEX)}


class Agent(Handlers, StandardExecutor[AgentState]):
    type = "std.agent"
    control_field = "phase"
    INIT = AgentState.INITS
    PARAMS = {"limits": LIMIT_SCHEMA, "once": {"type": "boolean"}, "features": FEATURE_SCHEMA, "approval": NAMES,
              "allow": {"anyOf": [{"type": "null"}, NAMES]}}
    PARAM_SCHEMAS = {"env": P.ENV_SCHEMA, "admin": {"enum": [False, True, "separate"]},   # I.4.7
                     "handover": {"enum": ["none", "creator", "separate"]},
                     "delegation": {"type": "object", "additionalProperties": H.DELEGATION_SCHEMA}}
    LIMIT = staticmethod(bounds.state)
    HISTORY = ("links", "records", "rights", "relay_ends", "heir", "handover_ep", "owner", "env", "bindings", "tools")

    # ---- invariants (II.3.5) ------------------------------------------------------------------------------------------

    def check(self, before: AgentState | None, after: AgentState) -> bool:
        s = after
        if before is None:
            return super().check(None, s) and P.env_kind(s.env) != "invalid" and s.handover in ("none", "creator", "separate") \
                and all(v != "same" or H.same_refusal(F.role_of(s, k) if k in s.tools else k) is None   # I.3.3, at bind
                        for k, v in s.delegation.items())
        purposes = [p.purpose for p in s.pending.values() if p.gen == (s.inference.id if s.inference else -1)]
        gone = {u.call_id for u in before.unsettled if u.call_id and not u.given} \
            - {*s.settled, *(u.call_id for u in s.unsettled if u.call_id)}
        return (s.turn is None and s.refresh is None
                or s.phase not in (Phase.IDLE, Phase.MAKE_ENDS, Phase.CLOSING, Phase.HANDOVER, Phase.ENDED)) \
            and not (s.inference is not None and s.compaction is not None) \
            and purposes.count(P_.INFER) <= 1 \
            and set(s.pending) <= set(s.calls) \
            and (not before.last_sent or s.last_sent) \
            and (not s.last_sent or s.phase in (Phase.CLOSING, Phase.SETTLE_EFFECTS, Phase.ARCHIVE, Phase.ARM_WAIT,
                                                Phase.HANDOVER, Phase.ENDED)) \
            and self.closing_kept(before, s) \
            and all(u.end is None for u in s.unsettled if u.given) \
            and all(bid in s.held for bid in s.active_bindings.values()) \
            and not gone \
            and self.owned_requests(before, s) \
            and self.duties_kept(before, s) \
            and self.waits_kept(before, s) \
            and self.meaning_kept(before, s)

    @staticmethod
    def closing_kept(before: AgentState, s: AgentState) -> bool:
        """Invariant 2: closing is never left."""
        a, b = before.phase, s.phase
        if a is Phase.ENDED:
            return b is Phase.ENDED
        if a is Phase.HANDOVER:
            return b in (Phase.HANDOVER, Phase.CLOSING, Phase.ENDED)
        if a is Phase.CLOSING:
            return b in (Phase.CLOSING, Phase.TAKE_JOB, Phase.HANDOVER, Phase.RELAY, *DUTIES)
        if (a is Phase.TAKE_JOB or a is Phase.RELAY or a in DUTIES) and before.closer is not None and before.turn is None \
                and before.refresh is None and b is not a:
            return b is Phase.CLOSING
        return True

    @staticmethod
    def owned_requests(before: AgentState, s: AgentState) -> bool:
        """Invariant 25: a new ``pending`` entry only from the state that owns its purpose; invariant 26: a progress,
        question or helper-work call has its deadline from its send."""
        for k in set(s.pending) - set(before.pending):
            p = s.pending[k]
            if before.phase is not Agent.owner(s, p):
                return False
            op = s.calls[k].req.get("op") if k in s.calls else None
            if (p.purpose in PROGRESS or p.purpose in QUESTIONS) and (p.due is None) != (Agent.wait_of(s, p.purpose, op) is None):
                return False
        return True

    @staticmethod
    def waits_kept(before: AgentState, s: AgentState) -> bool:
        """Invariants 25, 27: a Wait is tracked only by ``ARM_WAIT``, at most ``limits.waits``, and spawned within a slice
        (``slice_ms``, committed with the last spawn)
        of the last spawn only when no Wait tracked before is still tracked (a Wait is never given back within a slice,
        so one gone then has woken); ``last_spawn_ms`` is the time of the commit that spawns. A tracked Wait's
        ``until_ms`` only moves earlier, and only in ``ARM_WAIT`` (rule B3's ``earlier``)."""
        was = {(w.id, w.ep): w.until_ms for w in before.waits}
        spawned = [w for w in s.waits if (w.id, w.ep) not in was]
        moved = [w for w in s.waits if (w.id, w.ep) in was and w.until_ms != was[w.id, w.ep]]
        if len(s.waits) > H.limits(s)["waits"] or len(spawned) > 1 or not 0 < s.slice_ms <= timing.SLICE_MS \
                or s.slice_ms != before.slice_ms and not spawned:
            return False
        if moved and (before.phase is not Phase.ARM_WAIT or any(w.until_ms > was[w.id, w.ep] for w in moved)):
            return False
        if spawned:
            sliced = before.last_spawn_ms is None or s.clock >= before.last_spawn_ms + before.slice_ms
            kept = [w for w in s.waits if (w.id, w.ep) in was]
            if before.phase is not Phase.ARM_WAIT or s.last_spawn_ms != s.clock or not sliced and kept:
                return False
        return s.phase is not Phase.ENDED or not s.waits

    @staticmethod
    def meaning_kept(before: AgentState, s: AgentState) -> bool:
        """Invariant 28: every pending call has its recorded meaning from the commit of its send, never changed."""
        return all(p.sent is not None and (k not in before.pending or before.pending[k].sent == p.sent)
                   for k, p in s.pending.items())

    @staticmethod
    def owner(s: AgentState, p: PendingCall) -> Phase | None:
        if p.purpose in (P_.PROV, P_.WS_NARROW):
            b = s.held.get(p.binding) if p.binding is not None else None
            return Phase.PREPARE_SANDBOX if b is not None and b.role == "sandbox" else Phase.DISCOVER
        return OWNER.get(p.purpose)

    @staticmethod
    def duties_kept(before: AgentState, s: AgentState) -> bool:
        """Invariant 24: no duty is dropped at ending. A helper leaves only released (``release_due``), or in a commit of
        ``HANDOVER`` that hands it to a live heir; a given-up Sandbox likewise; ``ENDED`` holds nothing."""
        handed = before.phase is Phase.HANDOVER and s.heir is not None
        for name, c in before.helpers.items():
            if name not in s.helpers and not c.release_due and not (handed and c.status == "GIVEN_UP"):
                return False
        for bid, b in before.held.items():
            if b.status == "GIVEN_UP" and bid not in s.held and not handed:
                return False
        if s.phase is Phase.ENDED and (s.helpers or s.held or s.pending or s.waits or any(not u.given for u in s.unsettled)):
            return False
        return True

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

    # ---- shared by every state function: time, sends with their records, transitions, rest ---------------------------

    @staticmethod
    def now(s: AgentState) -> int:
        """``max(wall clock, clock)``: the committed time never goes back (II.5.0, Time)."""
        return max(now_ms(), s.clock)

    def go(self, ctx: TransitionContext[AgentState], now: int, phase: Phase) -> None:
        """The one transition of an activation: committed with ``clock``; ``phase`` runs in a later activation."""
        ctx.state.clock = now
        ctx.enter(phase)

    def ask(self, ctx: TransitionContext[AgentState], now: int, to: Endpoint, req: dict, purpose: str, **fields: Any) -> int:
        """A call of the Agent's, with its ``PendingCall`` in the same commit: its deadline by its wait class
        (``wait_of``) and its recorded meaning (``harness.sent_of``, README §8c)."""
        s = ctx.state
        sent = H.sent_of(s, purpose, fields.get("binding"), req, s.work.get(fields.get("work") or ""), fields.get("gen", 0))
        key = self.call(ctx, to, req, purpose)
        wait = self.wait_of(s, purpose, req.get("op"))
        s.pending[key] = PendingCall(purpose, due=None if wait is None else now + wait, sent=sent, **fields)
        return key

    @staticmethod
    def wait_of(s: AgentState, purpose: str, op: Any, sent: int = 1) -> int | None:
        """A call's wait by its class (II.5.2), ``None`` with no bound or its setting off. ``sent``: a repeated call's
        number of sends so far (a helper's ``close``, a ``dispose``)."""
        t = H.timing(s)
        if purpose in QUESTIONS:
            return t["question_wait_ms"]
        if purpose == P_.HELPER:
            return t["helper_wait_ms"] if op in ("task", "message") else t["call_wait_ms"]
        if purpose == P_.DISPOSE or purpose == P_.HELPER_CLOSE and op == "close":
            waits = t["close_waits_ms"]
            return waits[sent - 1] if waits is not None and sent <= len(waits) else None
        return t["call_wait_ms"] if purpose in PROGRESS else None

    @staticmethod
    def past(p: PendingCall | None, now: int) -> bool:
        """A call whose deadline has come (``timing.expired``) and was not acted on yet."""
        return p is not None and p.due is not None and not p.abandoned and timing.expired(timing.Deadline(p.due), now)

    def overdue(self, s: AgentState, now: int, purposes: tuple) -> list[tuple[int, PendingCall]]:
        return [(k, p) for k, p in sorted(s.pending.items()) if p.purpose in purposes and self.past(p, now)]

    @staticmethod
    def dues(s: AgentState, now: int) -> list[int]:
        """The committed deadlines still ahead (II.4): every pending call's ``due`` not acted on, and every refused
        resolver's ``end_next``. One already past is acted on by its owner in this activation, never waited for."""
        times = [p.due for p in s.pending.values() if p.due is not None and not p.abandoned]
        times += [u.end_next for u in s.unsettled if u.end_next is not None]
        return [t for t in times if t > now]

    def next_due(self, s: AgentState, now: int) -> int | None:
        return min(self.dues(s, now), default=None)

    def rest(self, ctx: TransitionContext[AgentState], now: int) -> None:
        """Nothing to do on this view (SDK §4.3): the upkeep's commit, and no hint. A Wait's ``woke``, or any other
        message, wakes the Agent (II.5.1, Time)."""
        return None

    def select(self, ctx: TransitionContext[AgentState], now: int, nxt: Phase | None) -> None:
        if nxt is None:
            return self.rest(ctx, now)
        self.go(ctx, now, nxt)

    @staticmethod
    def home(s: AgentState) -> Phase:
        if s.turn is None and s.refresh is None:
            return Phase.CLOSING if s.closer is not None else Phase.IDLE
        return Phase.ACT if s.turn is not None and Agent.open_work(s) else Phase.PREPARE

    @staticmethod
    def open_work(s: AgentState) -> bool:
        """A work of the turn not yet a result event, and not ``LATE``."""
        return s.turn is not None and any(w.turn == s.turn.seq and w.status != "LATE" for w in s.work.values())

    @staticmethod
    def record(s: AgentState, job: Job, out: dict) -> None:
        # the request's digest, not the request: a record must not hold a message of up to ``bounds.message()``
        s.records.setdefault(job.via, {})[keyof(job.key)] = {"req": H.input_digest(job.req), "out": out}

    def answer(self, ctx: TransitionContext[AgentState], job: Job, out: dict) -> None:
        """A reply sent now, with its ``records`` entry in the same commit."""
        if self.there(ctx, job.via):
            self.record(ctx.state, job, out)
            self.reply(ctx, job, out)

    # ---- U: upkeep, bookkeeping only (II.5.1) -------------------------------------------------------------------------

    def upkeep(self, ctx: TransitionContext[AgentState]) -> None:
        """U1–U5, then their commit (with what the handlers digested). Sends only what is decided and needs no answer;
        never adds a ``pending`` entry."""
        self.started_up(ctx)
        self.u1(ctx)
        self.u2(ctx)
        self.u3(ctx)
        self.u4(ctx)
        self.release_keys(ctx)                                          # U5
        self.on_wait_gone(ctx)                                          # H51
        self.close_returned(ctx)
        ctx.commit()

    def u1(self, ctx: TransitionContext[AgentState]) -> None:
        """Queued answers, each with its ``records`` entry; ends given back with their refusals."""
        s = ctx.state
        for r in s.returns:
            if ctx.owns(r.end):
                ctx.transfer(r.end, via=r.via)
        s.returns = []
        for a in self.paced(ctx, list(s.answers), lambda a: bounds.size(a.out) + bounds.size(a.job.req)):   # and its record
            s.answers.remove(a)
            self.answer(ctx, a.job, a.out)

    def u2(self, ctx: TransitionContext[AgentState]) -> None:
        """Accepted ``narrow`` requests: a new end with exactly the rights H18 recorded, answered with it."""
        s = ctx.state
        while s.narrows:
            n = s.narrows.pop(0)
            if self.there(ctx, n.job.via):
                new = ctx.duplicate(n.job.via)
                s.rights[new] = list(n.rights)
                self.answer(ctx, n.job, P.ok({"end": P.ref(new.dual)}))
            ctx.commit()

    def u3(self, ctx: TransitionContext[AgentState]) -> None:
        """Queued notices (``stale``, ``admin_end``, ``handover_end``)."""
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

    def u4(self, ctx: TransitionContext[AgentState]) -> None:
        """Bindings ``RELEASING`` that meet invariant 6: their ends given back, the bindings removed."""
        s = ctx.state
        for bid, b in list(s.held.items()):
            if b.status != "RELEASING" or not self.releasable(s, bid):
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

    # ---- the start conditions: one pure predicate per specialised state (II.5.0) ------------------------------------

    def duty(self, ctx: TransitionContext[AgentState], now: int) -> Phase | None:
        """The first duty state whose start condition holds; it selects, it sends nothing."""
        s = ctx.state
        for phase, has in ((Phase.ARM_WAIT, self.has_arm_wait), (Phase.CANCEL_WORK, self.has_cancel_work),
                           (Phase.WITHDRAW_QUESTIONS, self.has_withdraw),
                           (Phase.RELAY, self.has_relay), (Phase.SETTLE_EFFECTS, self.has_settle_effects),
                           (Phase.CLOSE_HELPERS, self.has_close_helpers), (Phase.DISPOSE_SANDBOX, self.has_dispose_sandbox),
                           (Phase.ARCHIVE, self.has_archive)):
            if has(ctx, now):
                return phase
        return None

    def gather(self, ctx: TransitionContext[AgentState], now: int) -> Phase | None:
        """PREPARE rows 5–10: the first preparing state with work."""
        for phase, has in ((Phase.DISCOVER, self.has_discover), (Phase.PREPARE_SANDBOX, self.has_prepare_sandbox),
                           (Phase.LOAD_TOOLS, self.has_load_tools), (Phase.LOAD_INSTRUCTIONS, self.has_load_instructions),
                           (Phase.DISCOVER_SKILLS, self.has_discover_skills), (Phase.LOAD_SKILL, self.has_load_skill)):
            if has(ctx, now):
                return phase
        return None

    @staticmethod
    def has_make_ends(ctx: TransitionContext[AgentState], now: int) -> bool:
        return ctx.state.admin_due or ctx.state.handover_due

    @staticmethod
    def has_take_job(ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(s.inbox) and s.turn is None and s.refresh is None

    def take_now(self, s: AgentState) -> bool:
        """IDLE row 4: an inbox head, unless it is a turn while the state is more than half full and the archive can still
        free it."""
        if not s.inbox:
            return False
        if s.inbox[0].req["op"] == "refresh" or self.init_refused(s):
            return True
        return not (bounds.size(s.to_value()) > bounds.state() // 2 and H.archiving(s) and H.cut(s) > 0)

    @staticmethod
    def init_refused(s: AgentState) -> bool:
        """The Model cannot be had and none is coming: a turn is refused ``init_failed``."""
        b = s.held.get(s.active_bindings.get("model", -1))
        coming = b is not None and b.status in ("WANTED", "ASKED")
        return s.init_failed is not None and H.active(s, "model") is None and not coming

    # DISCOVER

    @staticmethod
    def wanted_roles(s: AgentState) -> list[tuple[str, dict]]:
        """Roles the services list shows and the features need, not yet bound (pure)."""
        out: list[tuple[str, dict]] = []
        if H.features(s)["helpers"] and H.limits(s)["depth"] > 0:
            for name, desc in sorted(s.services.items()):
                role = f"provider:{name}"
                if role not in s.active_bindings and (desc.get("kind") == "agents" or name == "agents"):
                    out.append((role, {"name": name}))
        prov = H.sandbox_provider(s)                # the Agent's own Sandbox is made through it (II.5.12)
        if H.features(s)["sandbox"] and s.closer is None and "sandbox" not in s.active_bindings and prov is not None \
                and prov not in s.active_bindings and prov.removeprefix("provider:") in s.services:
            out.append((prov, {"name": prov.removeprefix("provider:")}))
        if H.features(s)["tools"]:                  # Registry candidates: a description that declares operations (I.1.1)
            for name, desc in sorted(s.services.items()):
                role = f"service:{name}"
                if role not in s.active_bindings and desc.get("operations"):
                    out.append((role, {"name": name}))
        if H.features(s)["listings"]:               # a Registry description with a listing, or an MCP server's (I.4.5)
            for name, desc in sorted(s.services.items()):
                role = f"listing:{name}"
                if role not in s.active_bindings and (desc.get("kind") == "mcp" or desc.get("interface") == "mcp"
                                                      or isinstance(desc.get("listing"), dict)):
                    out.append((role, {"name": name, "rule": desc.get("listing") if isinstance(desc.get("listing"), dict) else None}))
        return out

    def askable(self, s: AgentState, bid: int) -> bool:
        """A ``WANTED`` binding (not the Sandbox's) DISCOVER can ask for, or record as failed, now."""
        b = s.held[bid]
        if b.status != "WANTED" or s.active_bindings.get(b.role) != bid or b.role == "sandbox":
            return False
        if b.role == "archive":
            return H.active(s, "workspace") is not None
        return H.active(s, "registry") is not None and isinstance(b.name, str) or P.env_kind(s.env) != "pending"

    def registry_due(self, s: AgentState) -> bool:
        x = s.sources.get("registry.list")
        if x is None or self.supplier(s, x) is None:
            return False
        return F.due(s, "registry.list") or x.cursor is not None and x.held != x.gen and not self.asked_now(s, "registry.list")

    def member_due(self, ctx: TransitionContext[AgentState]) -> bool:
        s = ctx.state
        env = P.ep(P.env_ref(s.env)) if P.env_kind(s.env) == "endpoint" else None
        return not s.joined and s.closer is None and env is not None and self.there(ctx, env)

    def discover_overdue(self, s: AgentState, now: int) -> list[tuple[int, PendingCall]]:
        return [(k, p) for k, p in self.overdue(s, now, (P_.LOOKUP, P_.PROV, P_.WS_NARROW, P_.REG_LIST))
                if self.owner(s, p) is Phase.DISCOVER]

    def has_discover(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.wanted_roles(s)) or any(self.askable(s, bid) for bid in s.held) or self.registry_due(s) \
            or self.member_due(ctx) or bool(self.discover_overdue(s, now))

    # LOAD_TOOLS, LOAD_INSTRUCTIONS, DISCOVER_SKILLS

    @staticmethod
    def supplier(s: AgentState, x: Any) -> Any:
        """A source's supplier binding, if it is active and current for its role."""
        b = s.held.get(x.supplier) if x.supplier is not None else None
        if b is None or b.status != "ACTIVE" or b.end is None or s.active_bindings.get(b.role) != x.supplier:
            return None
        return b

    @staticmethod
    def asked_now(s: AgentState, name: str) -> bool:
        return any(p.source == name and not p.abandoned for p in s.pending.values())

    def source_wanted(self, s: AgentState, name: str) -> bool:
        """A source due (or with a page to ask) whose supplier is active; a listing, the project and the Skills come
        after their supplier's ``describe`` (the rule and the scope root are in it)."""
        x = s.sources[name]
        if self.supplier(s, x) is None:
            return False
        if not (F.due(s, name) or x.cursor is not None and x.held != x.gen and not self.asked_now(s, name)):
            return False
        return name.startswith("describe:") or not F.stale(s, f"describe:{x.supplier}")

    def sources_for(self, s: AgentState, phase: Phase) -> list[str]:
        def mine(n: str) -> bool:
            if phase is Phase.LOAD_TOOLS:
                return n.startswith(("describe:", "list:"))
            if phase is Phase.LOAD_INSTRUCTIONS:
                return n == "instr.project"
            return n == "skills.index" or n.startswith("skill:")
        return [n for n in sorted(s.sources) if mine(n) and self.source_wanted(s, n)]

    def has_load_tools(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.sources_for(s, Phase.LOAD_TOOLS)) or bool(self.overdue(s, now, SOURCES_OF[Phase.LOAD_TOOLS]))

    def has_load_instructions(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.sources_for(s, Phase.LOAD_INSTRUCTIONS)) or bool(self.overdue(s, now, SOURCES_OF[Phase.LOAD_INSTRUCTIONS]))

    def has_discover_skills(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.sources_for(s, Phase.DISCOVER_SKILLS)) or bool(self.overdue(s, now, SOURCES_OF[Phase.DISCOVER_SKILLS]))

    # LOAD_SKILL

    @staticmethod
    def loads(s: AgentState) -> list[str]:
        """``OWN`` ``skill__load`` works of the turn whose read is not out."""
        return [n for n, w in s.work.items() if w.status == "OWN" and (w.own or {}).get("step") == "load"
                and s.turn is not None and w.turn == s.turn.seq and not any(p.work == n for p in s.pending.values())]

    @staticmethod
    def stale_bodies(s: AgentState) -> list[str]:
        """Loaded Skill bodies the next inference needs, stale and not being read again."""
        if not H.skills_on(s):
            return []
        return [n for n, k in sorted(s.skill_index.items()) if k.state == "STALE" and n not in s.disabled_skills
                and not any(p.purpose == P_.SKILL_BODY and p.source == f"skill:{n}" and not p.abandoned for p in s.pending.values())]

    def has_load_skill(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.loads(s)) or bool(self.stale_bodies(s)) or bool(self.overdue(s, now, (P_.SKILL_BODY,)))

    # PREPARE_SANDBOX

    @staticmethod
    def own_sandbox(s: AgentState) -> Any:
        """The ``sandbox`` binding if the Agent makes it (none bound by the owner)."""
        b = s.held.get(s.active_bindings.get("sandbox", -1))
        return b if b is not None and b.owned else None

    def sandbox_step(self, s: AgentState) -> str | None:
        """The one step due for the Agent's own Sandbox (II.5.12 guards a–c), or None."""
        if not H.features(s)["sandbox"] or s.closer is not None:
            return None
        bid = s.active_bindings.get("sandbox")
        prov = H.sandbox_provider(s)
        if bid is None:
            return "make" if prov is not None and H.active(s, prov) is not None else None
        b = s.held[bid]
        if not b.owned:
            return None                                                 # bound by the owner: used as it is
        if b.status == "WANTED":
            return "prov" if prov is not None and H.active(s, prov) is not None else None
        if b.status != "ACTIVE" or b.sandbox is None:
            return None
        if b.sandbox.attach == "NONE" and b.sandbox.ws is not None and H.active(s, "workspace") is not None \
                and s.active_bindings.get("workspace") == b.sandbox.ws and not F.stale(s, f"describe:{b.sandbox.ws}"):
            return "narrow"                                             # within the scope root its describe gave
        if b.sandbox.attach == "NARROWED" and b.sandbox.ws_end is not None:
            return "bind"
        return None

    def sandbox_overdue(self, s: AgentState, now: int) -> list[tuple[int, PendingCall]]:
        return [(k, p) for k, p in self.overdue(s, now, (P_.PROV, P_.WS_NARROW, P_.BIND))
                if self.owner(s, p) is Phase.PREPARE_SANDBOX]

    def has_prepare_sandbox(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return self.sandbox_step(s) is not None or bool(self.sandbox_overdue(s, now))

    # INFER, COMPACT

    def has_infer(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s, i = ctx.state, ctx.state.inference
        if s.turn is None or self.outcome(s):
            return False
        if i is None:
            return s.compaction is None and not self.open_work(s) and self.gather(ctx, now) is None \
                and not self.missing(s) and not self.archive_first(s)
        return i.obsolete or any(self.past(p, now) for p in s.pending.values() if p.purpose == P_.INFER and p.gen == i.id)

    @staticmethod
    def archive_first(s: AgentState) -> bool:
        """The conversation is over budget and nothing can be cut until ARCHIVE's writes are acknowledged."""
        if not (H.compact_on(s) and H.archive_on(s) and any(e["arch"] in ("new", "sent") for e in s.events)):
            return False
        return H.build_input(s)[2] == "compact" and H.cut(s) == 0

    def has_compact(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s, c = ctx.state, ctx.state.compaction
        if c is None or s.turn is None or self.outcome(s):
            return False
        upto = [e for e in s.events if e["seq"] <= c.through]
        if not c.asked:
            return not H.archive_on(s) or all(e["arch"] in ("acked", "none") for e in upto) \
                or any(e["arch"] == "failed" for e in upto)
        return c.answer is not None or any(e["arch"] == "failed" for e in upto) \
            or any(self.past(p, now) for p in s.pending.values() if p.purpose == P_.SUMMARY and p.gen == c.id)

    # APPROVE, AUTHORIZE, INVOKE_TOOLS, RUN_HELPERS

    def mine(self, s: AgentState) -> list[str]:
        return [n for n, w in s.work.items() if s.turn is not None and w.turn == s.turn.seq]

    def approvals_wanted(self, s: AgentState) -> list[str]:
        return [n for n in self.mine(s) if s.work[n].status == "CHECKED" and H.needs_approval(s, s.work[n].tool)
                and s.work[n].approval is None]

    @staticmethod
    def plan_wanted(s: AgentState) -> bool:
        pl = s.plan
        return pl is not None and pl.status == "CANDIDATE" and pl.work in s.work

    def has_approve(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.approvals_wanted(s)) or self.plan_wanted(s) or bool(self.overdue(s, now, (P_.APPROVE, P_.PLAN)))

    def credentials_wanted(self, s: AgentState) -> list[str]:
        out = []
        for n in self.mine(s):
            w = s.work[n]
            ready = w.status == "APPROVED" or w.status == "CHECKED" and not H.needs_approval(s, w.tool)
            if w.cred is not None and ready and self.cred_of(s, w) is None or w.status in ("CONSENT", "AUTHORIZED"):
                out.append(n)
        return out

    def has_authorize(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.credentials_wanted(s)) or bool(self.overdue(s, now, (P_.CREDENTIAL, P_.AUTHORIZE)))

    def ready(self, s: AgentState) -> list[str]:
        """Works ready to send, in call order: approved (or needing no approval), with a credential if they take one."""
        out = []
        for n in self.mine(s):
            w = s.work[n]
            if not (w.status == "APPROVED" or w.status == "CHECKED" and not H.needs_approval(s, w.tool)):
                continue
            if w.cred is None or self.cred_of(s, w) is not None:
                out.append(n)
        return out

    def in_flight(self, s: AgentState) -> int:
        """Calls of the turn counted against ``parallel_calls``: sent tool calls and calls to helpers."""
        return sum(s.work[n].status == "SENT" or self.helper_open(s, n) for n in self.mine(s))

    def has_invoke(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.ready(s)) and self.in_flight(s) < H.limits(s)["parallel_calls"] \
            or any(p.work in s.work for _, p in self.overdue(s, now, (P_.INVOKE,)))

    def helper_works(self, s: AgentState) -> list[str]:
        """``OWN`` ``agent__*`` works whose next step has its inputs (II.5.18)."""
        out = []
        for n in self.mine(s):
            w = s.work[n]
            if w.status != "OWN" or w.tool not in H.AGENT_TOOLS or any(p.work == n for p in s.pending.values()):
                continue
            step = (w.own or {}).get("step")
            if step not in ("new", "setup"):
                continue
            if w.tool in ("agent__task", "agent__start") and w.helper is not None:
                c = s.helpers.get(w.helper)
                if c is None or c.end is None or c.status in ("ENDED", "GIVEN_UP") or step == "setup" and c.wants:
                    continue
            out.append(n)
        return out

    def has_run_helpers(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.helper_works(s)) or bool(self.overdue(s, now, (P_.HELPER,)))

    # the duties

    def relays_wanted(self, s: AgentState) -> list[str]:
        if H.active(s, "interaction") is None or s.closer is not None:
            return []
        return [k for k, r in s.relayed.items() if r.call is None]

    def has_relay(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.relays_wanted(s)) or bool(self.overdue(s, now, (P_.RELAY,)))

    def wait_plan(self, s: AgentState, now: int) -> timing.Plan:
        """``timing.wait_plan`` over the dues still ahead (II.5.3): the Wait to spawn (its ``until_ms``) and those to give
        back, with its slice gate (rules B3, B5). Pure."""
        return timing.wait_plan(self.dues(s, now), s.waits, H.limits(s)["waits"], s.last_spawn_ms or 0, now, s.slice_ms)

    def has_arm_wait(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        """ARM_WAIT's start condition: the plan, after the slice gate, has something to do."""
        return self.wait_plan(ctx.state, now) != timing.NOTHING

    @staticmethod
    def has_cancel_work(ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return any(x.due and not x.sent for x in s.started) or any(c.stop_due and c.end is not None for c in s.helpers.values())

    @staticmethod
    def has_withdraw(ctx: TransitionContext[AgentState], now: int) -> bool:
        return bool(ctx.state.withdrawals)

    def steps_due(self, s: AgentState) -> list:
        busy = {p.effect for p in s.pending.values() if p.purpose in (P_.CHECK, P_.RECORD, P_.RECONCILE)}
        return [u for u in s.unsettled if u.next is not None and u.call_id not in busy and not u.given]

    @staticmethod
    def ends_due(s: AgentState) -> list:
        return [u for u in s.unsettled if u.end_due and not u.asked_end and not u.given and u.call_id and u.end is None]

    @staticmethod
    def closing_ends(s: AgentState) -> list:
        """C8: with ``closer`` set, entries with no resolver end, never asked, on a binding still held."""
        if s.closer is None:
            return []
        out = []
        for u in s.unsettled:
            b = s.held.get(u.binding)
            if not u.given and u.end is None and not u.asked_end and not u.end_refused and not u.end_due and u.call_id \
                    and u.end_wait == 0 and b is not None and b.end is not None:
                out.append(u)
        return out

    @staticmethod
    def retries_due(s: AgentState, now: int) -> list:
        """Refused ``resolver`` entries whose retry is to be planned (``end_next`` unset, the setting on) or is due."""
        on = H.timing(s)["resolver_wait_ms"] is not None
        return [u for u in s.unsettled if u.end_refused and (u.end_next is None and on and u.end_wait > 0
                                                             or u.end_next is not None and timing.expired(timing.Deadline(u.end_next), now))]

    def has_settle_effects(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return bool(self.steps_due(s) or self.ends_due(s) or self.closing_ends(s) or self.retries_due(s, now))

    def has_close_helpers(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        for c in s.helpers.values():
            if c.status == "GIVEN_UP":
                continue
            if c.release_due or c.close_due and c.end is not None and c.close is None or c.unresolved_due and c.end is not None \
                    and self.there(ctx, c.end) or c.close is not None and self.past(s.pending.get(c.close["call"]), now):
                return True
        return False

    def has_dispose_sandbox(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        for bid, b in s.held.items():
            if s.closer is not None and b.owned and b.status == "ACTIVE" and b.role == "sandbox":
                return True
            if b.status == "DISPOSE_DUE" and self.releasable(s, bid) and not any(x.binding == bid for x in s.started):
                return True
            if b.status == "DISPOSING" and b.dispose is not None and self.past(s.pending.get(b.dispose["call"]), now):
                return True
        return False

    def has_archive(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        s = ctx.state
        return H.archive_on(s) and H.room(s) > 0 and any(e["arch"] == "new" for e in s.events)

    # ---- outcome, needs (pure) --------------------------------------------------------------------------------------

    @staticmethod
    def unsent(s: AgentState) -> bool:
        """A work of the turn not sent: not ``SENT``/``LATE``, not an Agent's own tool with a helper call open."""
        t = s.turn
        return t is not None and any(w.turn == t.seq and w.status not in ("SENT", "LATE") and not Agent.helper_open(s, n)
                                     for n, w in s.work.items())

    @staticmethod
    def model_failed(s: AgentState) -> str | None:
        model = s.held.get(s.active_bindings.get("model", -1))
        src = s.sources.get(f"describe:{s.active_bindings.get('model')}")
        if model is None or model.status == "FAILED" or src is not None and src.failed is not None:
            return (model.why if model is not None else None) or (src.failed if src is not None else None) or s.init_failed or "none"
        return None

    def outcome(self, s: AgentState) -> bool:
        """The job served is decided (II.5.20): stopped or closing with nothing unsent, a required source failed, or
        ``turn.end`` set; for a ``refresh``, stopped or closing."""
        if s.refresh is not None:
            return s.closer is not None or s.refresh.stopped
        t = s.turn
        if t is None:
            return False
        if s.closer is not None or t.stopped:
            return not self.unsent(s)
        return t.end is not None or self.model_failed(s) is not None

    @staticmethod
    def missing(s: AgentState) -> bool:
        """PREPARE row 11: an answer that a needed source or binding still waits for."""
        for bid, b in s.held.items():
            if s.active_bindings.get(b.role) == bid and (b.status == "ASKED" or b.status == "WANTED" and b.role == "model"):
                return True
        sb = H.active(s, "sandbox")
        if sb is not None and sb.sandbox is not None and sb.sandbox.attach in ("NARROWING", "BINDING", "NARROWED"):
            return True
        for x in s.sources.values():
            if Agent.supplier(s, x) is not None and x.held != x.gen:
                return True
        return any(p.purpose == P_.SKILL_BODY and not p.abandoned and p.work is None for p in s.pending.values())

    # ---- the selectors (II.5.3) ---------------------------------------------------------------------------------------

    @state(Phase.IDLE)
    def idle(self, ctx: TransitionContext[AgentState]) -> None:
        """No turn. Waits for: a job in the inbox, a duty, ``closer``, the member notice due. Sends: nothing (U only).
        Next: MAKE_ENDS, CLOSING, DISCOVER (the member notice, written from creation, agent.md §5.1), a duty, TAKE_JOB,
        or rest."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if self.has_make_ends(ctx, now):
            return self.go(ctx, now, Phase.MAKE_ENDS)
        if s.closer is not None:
            return self.go(ctx, now, Phase.CLOSING)
        if self.member_due(ctx):
            return self.go(ctx, now, Phase.DISCOVER)
        self.select(ctx, now, self.duty(ctx, now) or (Phase.TAKE_JOB if self.take_now(s) else None))

    @state(Phase.PREPARE)
    def prepare(self, ctx: TransitionContext[AgentState]) -> None:
        """A turn (or a ``refresh``) with no open work. Waits for: the answers the next inference needs. Sends: nothing
        (U only). Next: ANSWER, a duty, INFER, COMPACT, DISCOVER, PREPARE_SANDBOX, LOAD_TOOLS, LOAD_INSTRUCTIONS,
        DISCOVER_SKILLS, LOAD_SKILL, or rest."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        self.select(ctx, now, self.prepare_row(ctx, now))

    def prepare_row(self, ctx: TransitionContext[AgentState], now: int) -> Phase | None:
        s = ctx.state
        if s.turn is None and s.refresh is None or self.open_work(s):
            return self.home(s)                 # an answer digested meanwhile (H37) made work: ACT's, not PREPARE's
        if self.outcome(s):                                                         # row 1
            return Phase.ANSWER
        d = self.duty(ctx, now)                                                     # row 2
        if d is not None:
            return d
        if s.inference is not None and self.has_infer(ctx, now):                    # row 3
            return Phase.INFER
        if s.compaction is not None and self.has_compact(ctx, now):                 # row 4
            return Phase.COMPACT
        g = self.gather(ctx, now)                                                   # rows 5–10
        if g is not None:
            return g
        if self.missing(s) or s.inference is not None or s.compaction is not None \
                or s.turn is not None and self.archive_first(s):                    # row 11
            return None
        return Phase.ANSWER if s.refresh is not None else Phase.INFER              # rows 12, 13

    @state(Phase.ACT)
    def act(self, ctx: TransitionContext[AgentState]) -> None:
        """The Model's calls of this round are open. Waits for: their answers, approvals, credentials, helpers. Sends:
        nothing (U only). Next: ANSWER, a duty, LOAD_SKILL, APPROVE, AUTHORIZE, INVOKE_TOOLS, RUN_HELPERS, PREPARE, or
        rest. Results are recorded as they arrive and shown to the Model in call order."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        t = s.turn
        if t is None:
            return self.go(ctx, now, self.home(s))
        if (s.closer is not None or t.stopped) and not self.unsent(s):             # row 1
            return self.go(ctx, now, Phase.ANSWER)
        nxt = self.duty(ctx, now)                                                   # row 2
        for phase, has in ((Phase.LOAD_SKILL, self.has_load_skill), (Phase.APPROVE, self.has_approve),
                           (Phase.AUTHORIZE, self.has_authorize), (Phase.INVOKE_TOOLS, self.has_invoke),
                           (Phase.RUN_HELPERS, self.has_run_helpers)):              # rows 3–7
            if nxt is None and has(ctx, now):
                nxt = phase
        if nxt is None and not self.open_work(s):                                   # row 8
            nxt = Phase.PREPARE
        self.select(ctx, now, nxt)                                                  # row 9: rest

    @state(Phase.CLOSING)
    def closing(self, ctx: TransitionContext[AgentState]) -> None:
        """``closer`` set: nothing new starts. Waits for: what must end before the last answer, then the hand-overs
        (I.8.2, B4). Sends: nothing (U only). Next: TAKE_JOB, DISPOSE_SANDBOX, a duty, HANDOVER, or rest (for good,
        holding no Worker, while a duty is left with no heir and no designated party)."""
        s, now = ctx.state, self.now(ctx.state)
        if s.closer is None:
            s.closer = Closer()
        self.upkeep(ctx)
        if not s.last_sent:
            if s.inbox:                                                             # row 1
                return self.go(ctx, now, Phase.TAKE_JOB)
            if self.has_dispose_sandbox(ctx, now):                                  # row 2
                return self.go(ctx, now, Phase.DISPOSE_SANDBOX)
            d = self.duty(ctx, now)                                                 # row 3
            if d is not None:
                return self.go(ctx, now, d)
            if self.holding(ctx, now):                                              # row 4
                return self.rest(ctx, now)
            return self.go(ctx, now, Phase.HANDOVER)                                # row 5
        if self.has_settle_effects(ctx, now):                                       # row 6
            return self.go(ctx, now, Phase.SETTLE_EFFECTS)
        if self.has_archive(ctx, now):                  # row 6a: a task's answer event, told with the last answer (B3)
            return self.go(ctx, now, Phase.ARCHIVE)
        if self.has_arm_wait(ctx, now):                 # row 6b: the wake-up of a duty still the Agent's
            return self.go(ctx, now, Phase.ARM_WAIT)
        self.select(ctx, now, Phase.HANDOVER if self.has_handover(ctx, now) else None)   # rows 7, 8

    def holding(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        """CLOSING row 4: something still holds the last answer back. Not holding: calls to a given-up helper or Sandbox,
        ``resolver`` retries of refused entries, effect-free calls past their deadline; a live Wait never holds."""
        s = ctx.state
        retry = {u.binding for u in s.unsettled if u.end_wait > 0}
        for k, p in s.pending.items():
            if self.not_holding(s, k, p, now) or p.purpose == P_.RESOLVER and p.binding in retry:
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

    def not_holding(self, s: AgentState, k: int, p: PendingCall, now: int) -> bool:
        if p.helper is not None and p.purpose in (P_.HELPER, P_.HELPER_CLOSE, P_.HELPER_STOP):
            c = s.helpers.get(p.helper)
            if c is None or c.status == "GIVEN_UP":
                return True
        b = s.held.get(p.binding) if p.binding is not None else None
        if b is not None and b.status == "GIVEN_UP":
            return True
        return self.effect_free(s, k, p) and (p.abandoned or p.due is not None and p.due <= now)

    def effect_free(self, s: AgentState, k: int, p: PendingCall) -> bool:
        """II.5.2: by the call's purpose, or for an ``infer`` and an Auth call by what it meant when sent (never by the
        binding active now)."""
        if p.purpose in EFFECT_FREE:
            return True
        if p.purpose == P_.HELPER:
            return (s.calls[k].req.get("op") if k in s.calls else None) in ("narrow", "derive", "inspect")
        return p.purpose in (P_.INFER, P_.SUMMARY, P_.CREDENTIAL) and p.sent is not None and not p.sent.may_effect

    @staticmethod
    def archive_owed(s: AgentState) -> bool:
        """Events still to be archived, with room to write them."""
        return H.archive_on(s) and any(e["arch"] == "sent" or e["arch"] == "new" and H.room(s) > 0 for e in s.events)

    # ---- MAKE_ENDS (II.5.5) -------------------------------------------------------------------------------------------

    @state(Phase.MAKE_ENDS)
    def make_ends(self, ctx: TransitionContext[AgentState]) -> None:
        """Waits for: nothing. Sends: nothing (new ends to the Agent; their notices go by U3). Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_make_ends(ctx, now):
            return self.go(ctx, now, self.home(s))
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
        self.go(ctx, now, self.home(s))

    def creator(self, ctx: TransitionContext[AgentState]) -> Endpoint | None:
        for e, r in sorted(ctx.state.rights.items(), key=lambda x: str(x[0])):
            if "converse" in r and self.there(ctx, e):
                return e
        return None

    # ---- TAKE_JOB (II.5.6) --------------------------------------------------------------------------------------------

    @state(Phase.TAKE_JOB)
    def take_job(self, ctx: TransitionContext[AgentState]) -> None:
        """Waits for: nothing. Sends: nothing (refusals go by U1). Takes the inbox head: a turn, a ``refresh``, or a
        refusal; closing, every queued job is refused ``closed``. Next: home (PREPARE with a turn or refresh)."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_take_job(ctx, now):
            return self.go(ctx, now, self.home(s))
        if s.closer is not None:
            for job in s.inbox:
                s.answers.append(Answer(job, P.refused("closed")))
            s.inbox = []
            return self.go(ctx, now, self.home(s))
        job = s.inbox.pop(0)
        op = job.req["op"]
        if op == "refresh":
            s.refresh = Refresh(job)
            for name in list(s.sources):
                if name.startswith("list:") or name in ("registry.list", "skills.index"):
                    F.invalidate(s, name)
            sb = self.own_sandbox(s)                    # a failed Sandbox is tried again after a refresh (II.5.12)
            if sb is not None and (sb.status == "FAILED" or sb.sandbox is not None and sb.sandbox.attach == "FAILED"):
                F.release(s, s.active_bindings["sandbox"])
        elif self.init_refused(s):
            s.answers.append(Answer(job, P.refused(f"init_failed: {s.init_failed}"[:200])))
            if op == "task" and s.next_seq == 0 and not s.unsettled:
                s.closer = Closer()
        else:
            s.turn = Turn(job, s.next_seq)
            s.turns += 1
            for e in s.events:                                          # a refused archive write is tried again
                if e["arch"] == "failed":
                    e["arch"] = "new"
            text = job.req.get("text") or ""
            if job.req.get("input") is not None:
                text = (text + "\n\n" if text else "") + decimals.dumps(job.req["input"], sort_keys=True)
            F.tell(s, "user", text=text)
        self.go(ctx, now, self.home(s))

    # ---- DISCOVER (II.5.7) --------------------------------------------------------------------------------------------

    @state(Phase.DISCOVER)
    def discover(self, ctx: TransitionContext[AgentState]) -> None:
        """Ends for wanted roles and the services list. Waits for: nothing. Sends: ``lookup`` to the Registry (``narrow``
        to the Workspace for the archive), the Registry's ``list``, ``member``. Past due: the binding or the source
        failed (``no_answer``). Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_discover(ctx, now):
            return self.go(ctx, now, self.home(s))
        for k, p in self.discover_overdue(s, now):
            p.abandoned = True
            b = s.held.get(p.binding) if p.binding is not None else None
            if p.purpose == P_.REG_LIST:
                x = s.sources.get("registry.list")
                if x is not None and x.gen == p.gen:
                    x.held, x.failed, x.cursor = x.gen, "no_answer", None
            elif b is not None and b.status == "ASKED":
                b.status, b.why = "FAILED", "no_answer"
                if b.role == "model":
                    s.init_failed = "no model: no_answer"
        if self.member_due(ctx):                    # SEL5.4: the notice goes through an environment that is committed
            ctx.commit()
            ctx.send(P.ep(P.env_ref(s.env)), P.Member())
            s.joined = True
        for role, kw in self.wanted_roles(s):
            F.bind(s, role, None, "WANTED", **kw)
        registry = H.active(s, "registry")
        for bid in [bid for bid in sorted(s.held) if self.askable(s, bid)]:
            b = s.held[bid]
            if b.role == "archive":
                ws = H.active(s, "workspace")
                assert ws is not None
                self.ask(ctx, now, ws.end, {"op": "narrow", "prefix": s.home, "mode": "rw"}, P_.WS_NARROW, binding=bid)
            elif registry is not None and isinstance(b.name, str):
                self.ask(ctx, now, registry.end, {"op": "lookup", "name": b.name}, P_.LOOKUP, binding=bid)
            else:
                b.status, b.why = "FAILED", "no registry"
                if b.role == "model":
                    s.init_failed = "no model: no registry"
                continue
            b.status = "ASKED"
        if self.registry_due(s):
            x = s.sources["registry.list"]
            b = self.supplier(s, x)
            if not any(H.features(s)[f] for f in ("tools", "listings", "helpers", "sandbox")):
                x.held = x.gen                      # no feature that uses it is on: nothing to read for it now
            else:
                x.asked = x.gen
                self.ask(ctx, now, b.end, {"op": "list", **({"cursor": x.cursor} if x.cursor else {})}, P_.REG_LIST,
                         binding=x.supplier, gen=x.gen, source="registry.list")
        self.go(ctx, now, self.home(s))

    # ---- LOAD_TOOLS, LOAD_INSTRUCTIONS, DISCOVER_SKILLS (II.5.8–II.5.10) --------------------------------------------

    def load_sources(self, ctx: TransitionContext[AgentState], now: int, phase: Phase) -> None:
        """The one step of a source-loading state: its overdue calls failed (``no_answer``), then every source of it that
        is due asked, all together (each by ``source_request``)."""
        s = ctx.state
        for _, p in self.overdue(s, now, SOURCES_OF[phase]):
            p.abandoned = True
            x = s.sources.get(p.source or "")
            if x is not None and x.gen == p.gen and x.held != x.gen:
                x.held, x.failed, x.cursor = x.gen, "no_answer", None
        for name in self.paced(ctx, self.sources_for(s, phase), lambda _: 4 * bounds.SMALL):
            x = s.sources.get(name)
            b = self.supplier(s, x) if x is not None else None
            if b is None:
                continue
            req, purpose = self.source_request(s, name, b, x)
            if req is None:
                x.held = x.gen                      # nothing to read for it now
                continue
            x.asked = x.gen
            for one in req if isinstance(req, list) else [req]:
                self.ask(ctx, now, b.end, one, purpose, binding=x.supplier, gen=x.gen, source=name)
        self.go(ctx, now, self.home(s))

    @state(Phase.LOAD_TOOLS)
    def load_tools(self, ctx: TransitionContext[AgentState]) -> None:
        """What each binding offers. Waits for: nothing. Sends: every due ``describe`` and listing page together. Tools
        are registered by H29 and H31, never here. Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_load_tools(ctx, now):
            return self.go(ctx, now, self.home(s))
        self.load_sources(ctx, now, Phase.LOAD_TOOLS)

    @state(Phase.LOAD_INSTRUCTIONS)
    def load_instructions(self, ctx: TransitionContext[AgentState]) -> None:
        """The project instructions. Waits for: nothing. Sends: the Workspace ``read``. Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_load_instructions(ctx, now):
            return self.go(ctx, now, self.home(s))
        self.load_sources(ctx, now, Phase.LOAD_INSTRUCTIONS)

    @state(Phase.DISCOVER_SKILLS)
    def discover_skills(self, ctx: TransitionContext[AgentState]) -> None:
        """The Skill index. Waits for: nothing. Sends: the locate ``list`` per location, or the front matter ``read`` of
        each name found (always after the locate's answer). Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_discover_skills(ctx, now):
            return self.go(ctx, now, self.home(s))
        self.load_sources(ctx, now, Phase.DISCOVER_SKILLS)

    @staticmethod
    def source_request(s: AgentState, name: str, b: Any, x: Any) -> tuple[Any, str]:
        """The request that makes source ``name`` current (pure but for the locate step's names, cleared as it starts)."""
        if name.startswith("describe:"):
            return {"op": "describe"}, P_.DESCRIBE
        if name.startswith("list:"):
            if not isinstance(b.rule, dict):        # no published and no given rule: nothing is read (H29: ``no_rule``)
                return None, ""
            return {"op": b.rule.get("list_op", "list"), **({"cursor": x.cursor} if x.cursor else {})}, P_.LIST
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

    # ---- LOAD_SKILL (II.5.11) -----------------------------------------------------------------------------------------

    @state(Phase.LOAD_SKILL)
    def load_skill(self, ctx: TransitionContext[AgentState]) -> None:
        """Skill bodies: selected by ``skill__load``, or loaded and stale. Waits for: nothing. Sends: Workspace ``read``s.
        Past due: the work's result ``{error: no_answer}``, or a stale body dropped. The result is recorded by H36.
        Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_load_skill(ctx, now):
            return self.go(ctx, now, self.home(s))
        for _, p in self.overdue(s, now, (P_.SKILL_BODY,)):
            p.abandoned = True
            name = (p.source or "").removeprefix("skill:")
            k = s.skill_index.get(name)
            if p.work is not None and p.work in s.work:
                F.result(s, p.work, {"error": "no_answer"})
            if k is not None and k.state in ("LOADING", "STALE"):
                k.state, k.body, k.body_version = "LISTED", None, None
                s.skill_notes.append(f"{name} (unloaded)")
        ws, wsid = H.active(s, "workspace"), s.active_bindings.get("workspace")
        for n in self.loads(s):
            w = s.work[n]
            name = (w.own or {})["name"]
            k = s.skill_index.get(name)
            if k is None or ws is None:
                F.result(s, n, P.refused("unknown_skill"))
            elif k.state == "LOADED" and k.body is not None:
                F.result(s, n, P.ok({"loaded": name}))
            else:
                k.state = "LOADING"
                self.ask(ctx, now, ws.end, {"op": "read", "path": f"{k.location.rstrip('/')}/{name}/SKILL.md"}, P_.SKILL_BODY,
                         binding=wsid, work=n, source=f"skill:{name}")
        for name in self.stale_bodies(s):
            k = s.skill_index[name]
            if ws is None:
                continue
            self.ask(ctx, now, ws.end, {"op": "read", "path": f"{k.location.rstrip('/')}/{name}/SKILL.md"}, P_.SKILL_BODY,
                     binding=wsid, source=f"skill:{name}")
        self.go(ctx, now, self.home(s))

    # ---- PREPARE_SANDBOX (II.5.12) ------------------------------------------------------------------------------------

    @state(Phase.PREPARE_SANDBOX)
    def prepare_sandbox(self, ctx: TransitionContext[AgentState]) -> None:
        """The Agent's own logical Sandbox, unless the owner bound one. Waits for: nothing. Sends the one step due: ``prov``
        to its ``provider:sandbox`` binding; the Workspace ``narrow``; the Sandbox ``bind`` with the narrowed end (only
        after the ``narrow`` answer is committed). Past due: ``FAILED(no_answer)`` or ``attach FAILED``. Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_prepare_sandbox(ctx, now):
            return self.go(ctx, now, self.home(s))
        for _, p in self.sandbox_overdue(s, now):
            p.abandoned = True
            b = s.held.get(p.binding) if p.binding is not None else None
            if b is None:
                continue
            if p.purpose == P_.PROV and b.status == "ASKED":
                b.status, b.why = "FAILED", "no_answer"
            elif b.sandbox is not None and b.sandbox.attach in ("NARROWING", "BINDING"):
                b.sandbox.attach = "FAILED"
        step = self.sandbox_step(s)
        if step in ("make", "prov"):
            if step == "make":
                F.bind(s, "sandbox", None, "WANTED", name="std.sandbox", owned=True)
            bid = s.active_bindings["sandbox"]
            prov = H.active(s, H.sandbox_provider(s) or "")
            # with a Workspace the Sandbox's own default (``rw``); standalone without one (II.5.12)
            definition = {} if H.active(s, "workspace") is not None else {"mode": "standalone", "connection": None}
            self.ask(ctx, now, prov.end, {"op": "prov", "type": "std.sandbox", "def": definition}, P_.PROV, binding=bid)
            s.held[bid].status = "ASKED"
        elif step == "narrow":
            bid, b = s.active_bindings["sandbox"], self.own_sandbox(s)
            ws = H.active(s, "workspace")
            scope = (s.describes.get(s.active_bindings["workspace"]) or {}).get("scope") or {}
            b.sandbox.attach = "NARROWING"
            self.ask(ctx, now, ws.end, {"op": "narrow", "prefix": scope.get("prefix", "/"), "mode": scope.get("mode", "rw")},
                     P_.WS_NARROW, binding=bid)
        elif step == "bind":
            bid, b = s.active_bindings["sandbox"], self.own_sandbox(s)
            end, b.sandbox.ws_end, b.sandbox.attach = b.sandbox.ws_end, None, "BINDING"
            ctx.transfer(end, via=b.end)
            self.ask(ctx, now, b.end, {"op": "bind", "ws": P.ref(end)}, P_.BIND, binding=bid)
        self.go(ctx, now, self.home(s))

    # ---- INFER (II.5.13) ----------------------------------------------------------------------------------------------

    @state(Phase.INFER)
    def infer(self, ctx: TransitionContext[AgentState]) -> None:
        """The turn's one inference. Waits for: nothing. Sends: the ``infer`` (step a) only. Steps: (a) start: build the
        input and send it, or decide a compaction or a limit; (b) obsolete: dropped; (c) past due: the call
        ``abandoned``, the turn ``failed`` (``no_answer``). An answer is digested by H37 in the commit that reads it
        (Formal A1). A status set here is ``turn.end``; ANSWER answers it. Next: home (ACT with work, else PREPARE)."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_infer(ctx, now):
            return self.go(ctx, now, self.home(s))
        t, i = s.turn, s.inference
        assert t is not None
        if i is None:
            self.start_inference(ctx, now, t)
        elif i.obsolete:                                                # (b)
            s.inference = None
        else:                                                           # (c)
            for _, p in self.overdue(s, now, (P_.INFER,)):
                p.abandoned = True
            s.inference = None
            self.decide(t, "the model did not answer", "failed", "no_answer")
        self.go(ctx, now, self.home(s))

    @staticmethod
    def decide(t: Turn, text: str, status: str, reason: str | None = None) -> None:
        t.end, t.status, t.reason = text, status, reason

    def start_inference(self, ctx: TransitionContext[AgentState], now: int, t: Turn) -> None:
        """(a): the input built (pure); over budget a compaction is wanted (COMPACT sends it) or the turn is at its limit."""
        s = ctx.state
        if t.inferences >= H.limits(s)["turn_inferences"]:
            return self.decide(t, f"stopped after {t.inferences} inferences", "limit", "turn_inferences")
        req, report, why = H.build_input(s)
        if why == "compact" and H.compact_on(s) and H.cut(s) > 0:
            s.compaction = Compaction(s.next_inference, s.events[H.cut(s) - 1]["seq"])
            s.next_inference += 1
            return None
        if why is not None:
            return self.decide(t, "the context is full", "limit", "context_full")
        if H.model_class(s) != "read" and H.room(s) <= 0:
            return self.decide(t, "too many effects of unknown outcome", "limit", "unresolved_effects")
        model = H.active(s, "model")
        assert model is not None and model.end is not None
        iid, s.next_inference = s.next_inference, s.next_inference + 1
        shown = {n: [x.binding, x.rev] for n, x in H.visible(s).items()} | {e["name"]: [None, 0] for e in H.own_tools(s)}
        s.inference = Inference(iid, t.seq, shown, list(s.instr_rev), len(t.steer))
        s.last_input = {"inference": iid, "digest": H.input_digest(req), **report, "request": H.clip(req, bounds.answer() // 2)}
        t.inferences += 1
        s.skill_notes = []
        self.ask(ctx, now, model.end, req, P_.INFER, binding=s.active_bindings["model"], gen=iid)
        return None

    def take_answer(self, s: AgentState, t: Turn, i: Inference, p: PendingCall) -> None:
        """H37: the Model's answer digested, read against its call's recorded meaning ``p`` (the binding it went to,
        ``sent.may_effect``); ``inference`` is None after it in every case. Opaque parts stay with the assistant event
        and that binding, unread (``harness.answer``)."""
        s.inference = None
        a = H.answer(i.answer)
        if "status" in a:
            if P.is_answer(i.answer) and P.outcome(i.answer) == "uncertain" and p.sent is not None and p.sent.may_effect \
                    and P.uncertain_call(i.answer) and p.binding is not None:
                F.unsettle(s, p.binding, {"tool": "model", "op": "infer"}, "", "", P.uncertain_call(i.answer), None)
            return self.decide(t, a["end"], "failed", a["reason"])
        kept = {"parts": a["parts"], "binding": p.binding} if "parts" in a else {}
        if "end" in a:
            if i.steer_shown == len(t.steer):
                t.opaque = kept or None         # kept with the answer event, as an intermediate turn's (change 17)
                return self.decide(t, a["end"], "completed")
            F.tell(s, "assistant", text=a["end"], calls=[], **kept)     # a steer not shown yet: not final
            if t.inferences >= H.limits(s)["turn_inferences"]:
                self.decide(t, a["end"], "limit", "steer_unapplied")
            return None
        calls = a["calls"]
        F.tell(s, "assistant", text=a["text"], calls=[{"id": c["id"], "name": c["name"], "input": c["input"]} for c in calls],
               **kept)
        if t.calls + len(calls) > H.limits(s)["turn_tool_calls"]:
            for c in calls:
                F.tell(s, "result", cid=c["id"], content=P.refused("not_run"))
            return self.decide(t, "too many tool calls", "limit", "turn_tool_calls")
        t.calls += len(calls)
        extra = 0
        for c in calls:
            w = self.checked(s, c, i, t, extra)
            if isinstance(w, Work):
                s.work[c["id"]] = w
                extra += w.binding is not None and H.may_effect(s, w.binding, w.req.get("op", ""))
            else:
                F.tell(s, "result", cid=c["id"], content=w)
        return None

    @staticmethod
    def checked(s: AgentState, c: dict, i: Inference, t: Turn, extra: int) -> Work | dict:
        """The checks 1–6 at the commit that creates a work (II.5.17): the work, or the call's result."""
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

    # ---- COMPACT (II.5.14) --------------------------------------------------------------------------------------------

    @state(Phase.COMPACT)
    def compact(self, ctx: TransitionContext[AgentState]) -> None:
        """The summary of the oldest finished rounds, archived first when the archive is on. Waits for: nothing (entered
        with the archive acknowledged, or with its answer). Sends: the summary ``infer``. A failure (an event's archive
        failed, refused, past due) is ``compact_failed``; an answer replaces the rounds it summarized. Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_compact(ctx, now):
            return self.go(ctx, now, self.home(s))
        t, c = s.turn, s.compaction
        assert t is not None and c is not None
        upto = [e for e in s.events if e["seq"] <= c.through and not (e["seq"] == t.seq)]
        model = H.active(s, "model")
        if any(e["arch"] == "failed" for e in upto) or not c.asked and model is None:
            t.compact_failed, s.compaction = True, None
        elif not c.asked:
            c.asked = True
            self.ask(ctx, now, model.end, H.summarize_request(s.summary, upto, H.limits(s)["summary_chars"]), P_.SUMMARY,
                     binding=s.active_bindings["model"], gen=c.id)
        elif c.answer is not None:
            self.apply_summary(s, t, c)
        else:
            for _, p in self.overdue(s, now, (P_.SUMMARY,)):
                p.abandoned = True
            t.compact_failed, s.compaction = True, None
        self.go(ctx, now, self.home(s))

    @staticmethod
    def apply_summary(s: AgentState, t: Turn, c: Compaction) -> None:
        """A summary answer (H38, in the commit that reads it): the rounds up to ``through`` replaced, the current
        request kept whatever was summarized around it; a cut off or refused one is ``compact_failed``."""
        text = H.summary_of(c.answer)
        if text is not None:
            s.summary, s.summary_through = text[:H.limits(s)["summary_chars"]], c.through
            s.events = [e for e in s.events if e["seq"] > c.through or e["seq"] == t.seq]
        else:
            t.compact_failed = True
        s.compaction = None

    # ---- APPROVE (II.5.15) --------------------------------------------------------------------------------------------

    @state(Phase.APPROVE)
    def approve(self, ctx: TransitionContext[AgentState]) -> None:
        """Approval and plan questions. Waits for: nothing. Sends: one ``ask {kind: approve, choices}`` per call needing
        one, or the plan's ``ask {kind: plan, choices}``. Past due: withdrawn, the outcome ``expired`` (never a denial,
        I.6.2). Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_approve(ctx, now):
            return self.go(ctx, now, self.home(s))
        t = s.turn
        assert t is not None
        for k, p in self.overdue(s, now, (P_.APPROVE, P_.PLAN)):
            p.abandoned = True
            if k not in s.withdrawals:
                s.withdrawals.append(k)
            if p.purpose == P_.PLAN and s.plan is not None and s.plan.call == k:
                n = len(s.plan.steps)
                s.plan = None
                if p.work in s.work:
                    F.result(s, p.work, P.ok({"approved": False, "steps": n, "expired": True}))
            elif p.work in s.work and s.work[p.work].status == "ASKING":
                F.result(s, p.work, P.refused("expired"))
        ask = H.active(s, "interaction")
        conv = stream.conversation_of(s.stream)
        for n in self.paced(ctx, self.approvals_wanted(s), lambda n: bounds.size(s.work[n].req) if n in s.work else 0):
            w, x = s.work[n], s.tool_table.get(s.work[n].tool)
            step = next((a for a in s.approvals if a.range is not None and H.covers(a, w, s, t.seq)), None)
            if step is not None:
                w.status, w.approval = "APPROVED", step
            elif ask is not None and x is not None and H.fits_question(w.req):
                about = {"tool": w.tool, "binding": H.binding_name(s, w.binding), "operation": w.req["op"],
                         "revision": H.tool_revision(x), "input": w.req, "input_digest": w.input_digest, "scope": w.scope,
                         "expires": {"uses": 1, "until": f"turn:{t.seq}"}}
                w.status = "ASKING"
                self.ask(ctx, now, ask.end, {"op": "ask", "question": H.question_text(w.tool, w.req), "kind": "approve",
                                             "choices": list(APPROVE_CHOICES), "about": about,
                                             **({"conversation": conv} if conv else {})},
                         P_.APPROVE, binding=s.active_bindings["interaction"], work=n)
            else:
                F.result(s, n, P.refused("not_approved: too_long" if ask is not None else "not_approved: no one to ask"))
        if self.plan_wanted(s):
            self.ask_plan(ctx, now, t)
        self.go(ctx, now, self.home(s))

    def ask_plan(self, ctx: TransitionContext[AgentState], now: int, t: Turn) -> None:
        """A plan ``CANDIDATE`` asked as one question, its steps checked again against the tools now (E3)."""
        s = ctx.state
        pl, ask = s.plan, H.active(s, "interaction")
        assert pl is not None
        n = pl.work
        for st in pl.steps:
            x = s.tool_table.get(st["tool"])
            if x is None or x.rev != st["tool_rev"] or H.binding_name(s, x.binding) != st["binding"]:
                F.result(s, n, P.refused("bad_plan: tool_changed"))
                s.plan = None
                return
        if ask is None:
            F.result(s, n, P.ok({"approved": False, "steps": len(pl.steps)}))
            s.plan = None
            return
        steps = [{k: v for k, v in st.items() if k != "tool_rev"} for st in pl.steps]
        conv = stream.conversation_of(s.stream)
        text = "Approve this plan? " + "; ".join(f"{st['tool']}: {st['reason']}" for st in steps)
        pl.status = "ASKED"
        pl.call = self.ask(ctx, now, ask.end, {"op": "ask", "question": text[:4000], "kind": "plan",
                                               "choices": list(APPROVE_CHOICES),
                                               "about": {"plan": steps, "expires": {"uses": pl.uses, "until": f"turn:{t.seq}"}},
                                               **({"conversation": conv} if conv else {})},
                           P_.PLAN, binding=s.active_bindings["interaction"], work=n)
        w = s.work[n]
        w.own = {**(w.own or {}), "step": "asked"}

    # ---- AUTHORIZE (II.5.16) ------------------------------------------------------------------------------------------

    @state(Phase.AUTHORIZE)
    def authorize(self, ctx: TransitionContext[AgentState]) -> None:
        """Credentials and consent. Waits for: nothing. Sends: ``acquireCredential``, ``resolveAuthorization`` to Auth
        (refused ``uncertain_not_repeated`` while the same Auth call's effect is open, ``unresolved_effects`` with no room
        for one that may have an effect); ``ask {kind: authorize, choices}`` to Interaction. Past due:
        ``no_credential: no_answer``, or the consent withdrawn and ``expired``. Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_authorize(ctx, now):
            return self.go(ctx, now, self.home(s))
        for k, p in self.overdue(s, now, (P_.CREDENTIAL, P_.AUTHORIZE)):
            p.abandoned = True
            w = s.work.get(p.work or "")
            if p.purpose == P_.AUTHORIZE:
                if k not in s.withdrawals:
                    s.withdrawals.append(k)
                if w is not None and w.status == "CONSENTING":
                    F.result(s, p.work, P.refused("expired"))
            elif w is not None and w.status == "CREDENTIAL":
                F.result(s, p.work, P.refused("no_credential: no_answer"))
        ask, auth = H.active(s, "interaction"), H.active(s, "auth")
        conv = stream.conversation_of(s.stream)
        for n in self.credentials_wanted(s):
            w = s.work[n]
            if w.status == "CONSENT":
                pending = w.auth_pending if isinstance(w.auth_pending, dict) else {}
                if w.consents < 2 and ask is not None and str(pending.get("url", "")).startswith(("https://", "http://")):
                    w.consents, w.status = w.consents + 1, "CONSENTING"
                    service, url = w.cred[0] if w.cred else "?", pending["url"]
                    self.ask(ctx, now, ask.end, {"op": "ask", "kind": "authorize", "choices": list(CONSENT_CHOICES),
                                                 "about": {"service": service, "url": url},
                                                 "question": f"Authorize access to {service}: open {url} and answer done or deny.",
                                                 **({"conversation": conv} if conv else {})},
                             P_.AUTHORIZE, binding=s.active_bindings["interaction"], work=n)
                else:
                    F.result(s, n, P.refused("not_authorized"))
            elif auth is None:
                F.result(s, n, P.refused("no_credential"))
            else:
                if w.status == "AUTHORIZED":
                    req = {"op": "resolveAuthorization", "pending": (w.auth_pending or {}).get("pending")}
                else:
                    assert w.cred is not None
                    req = {"op": "acquireCredential", "resource": w.cred[0], **({"scope": w.cred[1]} if w.cred[1] else {})}
                bid = s.active_bindings["auth"]
                if any(u.digest == H.credential_digest(req, w.cred) and not u.given for u in s.unsettled):
                    F.result(s, n, P.refused("uncertain_not_repeated"))      # I.6.3: the same Auth call is still open
                elif H.may_effect(s, bid, req["op"]) and H.room(s) <= 0:
                    F.result(s, n, P.refused("unresolved_effects"))
                else:
                    w.status = "CREDENTIAL"
                    self.ask(ctx, now, auth.end, req, P_.CREDENTIAL, binding=bid, work=n)
        self.go(ctx, now, self.home(s))

    @staticmethod
    def cred_of(s: AgentState, w: Work) -> dict | None:
        """The credential a work would use: kept for its ``(resource, scope)`` under the active ``auth`` binding only."""
        assert w.cred is not None
        return H.credential(s, w.cred[0], w.cred[1])

    # ---- INVOKE_TOOLS (II.5.17) ---------------------------------------------------------------------------------------

    @state(Phase.INVOKE_TOOLS)
    def invoke_tools(self, ctx: TransitionContext[AgentState]) -> None:
        """The ready tool calls, every tool end alike (published offers, offers, listings). Waits for: nothing. Sends:
        each ready call in call order, up to ``parallel_calls`` in flight, its approval checked again first. Past due: a
        sent call goes ``LATE`` (``{no_answer, outcome: unknown}`` shown; the call stays). Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_invoke(ctx, now):
            return self.go(ctx, now, self.home(s))
        t = s.turn
        assert t is not None
        for _, p in self.overdue(s, now, (P_.INVOKE,)):
            p.abandoned = True
            w = s.work.get(p.work or "")
            if w is not None and w.status == "SENT":
                w.status = "LATE"               # a result of the harness's own: a refusal (Formal A1)
                F.tell(s, "result", cid=w.cid, content=P.refused("no_answer: outcome unknown"))
        sent = self.in_flight(s)
        for n in self.paced(ctx, self.ready(s), lambda n: bounds.size(s.work[n].req) if n in s.work else 0):
            if sent >= H.limits(s)["parallel_calls"]:
                break
            w = s.work[n]
            x = s.tool_table.get(w.tool)
            b = s.held.get(w.binding) if w.binding is not None else None
            if b is None or b.status != "ACTIVE" or s.active_bindings.get(b.role) != w.binding or x is None \
                    or x.binding != w.binding or x.rev != w.tool_rev:
                F.result(s, n, P.refused("tool_changed"))
                continue
            if w.approval is not None and w.approval.range is not None:
                held = next((y for y in s.approvals if y == w.approval and H.covers(y, w, s, t.seq)), None)
                if held is None:
                    w.status, w.approval = "CHECKED", None                  # asked again on its own
                    continue
                held.used += 1
            elif w.approval is not None and not H.covers(w.approval, w, s, t.seq):
                F.result(s, n, P.refused("not_approved: changed"))
                continue
            req = dict(w.req)
            if w.cred is not None:
                req[x.entry["credential"]["field"]] = self.cred_of(s, w)["ref"]
            w.status = "SENT"
            sent += 1
            self.ask(ctx, now, b.end, req, P_.INVOKE, binding=w.binding, work=n)
        self.go(ctx, now, self.home(s))

    @staticmethod
    def helper_open(s: AgentState, n: str) -> bool:
        return any(p.work == n and p.purpose == P_.HELPER and not p.abandoned for p in s.pending.values())

    # ---- RUN_HELPERS (II.5.18) ----------------------------------------------------------------------------------------

    @state(Phase.RUN_HELPERS)
    def run_helpers(self, ctx: TransitionContext[AgentState]) -> None:
        """Make and drive helpers for the Model's ``agent__*`` calls. Waits for: nothing. Sends the next step of every
        such work together: ``prov``; then the Workspace ``narrow``, listing ``derive``/``narrow`` and Auth ``derive``;
        then ``task`` or ``configure`` with those ends; or ``message``, ``steer``, ``inspect``, ``stop``. ``agent__close``
        is recorded for CLOSE_HELPERS. Past due: a setup step refused (``no_answer``), a ``task``/``message`` answered
        ``{no_answer}`` while the helper keeps working. Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_run_helpers(ctx, now):
            return self.go(ctx, now, self.home(s))
        for k, p in self.overdue(s, now, (P_.HELPER,)):
            p.abandoned = True
            op = s.calls[k].req.get("op") if k in s.calls else None
            c = s.helpers.get(p.helper or "")
            if p.work in s.work:
                F.result(s, p.work, P.refused("no_answer: still working" if op in ("task", "message") else "no_answer"))
            if c is not None and c.task == p.work:
                c.task = None
            if c is not None and op in ("narrow", "derive", "configure"):
                c.wants, c.close_due = [], c.end is not None or c.close_due
                for e in c.ends.values():
                    if ctx.owns(e):
                        ctx.transfer(e, via=e)
                c.ends = {}
        sent = self.in_flight(s)
        for n in self.helper_works(s):
            if sent >= H.limits(s)["parallel_calls"] and s.work[n].tool != "agent__close":
                break
            sent += self.helper_step(ctx, now, n, s.work[n])
        self.go(ctx, now, self.home(s))

    def helper_step(self, ctx: TransitionContext[AgentState], now: int, n: str, w: Work) -> int:
        """The next step of one ``agent__*`` work. How many calls to helpers it opened."""
        s = ctx.state
        inp = (w.own or {}).get("input") or {}
        if w.tool in ("agent__task", "agent__start"):
            return self.make_helper(ctx, now, n, w, inp, once=w.tool == "agent__task")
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
        else:                                                           # agent__close: CLOSE_HELPERS sends it
            if c.close is None:
                c.close_due = True
            c.task = n
            w.own = {**(w.own or {}), "step": "closing"}
            return 0
        self.ask(ctx, now, c.end, req, P_.HELPER, helper=name, work=n)
        return 1

    @staticmethod
    def withheld(s: AgentState, role: str) -> str | None:
        """Why the ``same`` binding of ``role`` may not reach a helper now (I.3.3, checked at each delivery), or None: its
        strict conditions over its tool entries and its source's ``describe`` as they stand."""
        bid = s.active_bindings.get(role)
        b = s.held.get(bid) if bid is not None else None
        if b is None:
            return "unbound"
        entries = [x.entry for x in s.tool_table.values() if x.binding == bid]
        return H.same_refusal(role, b.rule, entries, s.describes.get(bid), delivery=True)

    def make_helper(self, ctx: TransitionContext[AgentState], now: int, n: str, w: Work, inp: dict, once: bool) -> int:
        """``agent__task``/``agent__start``, one step per activation: ``prov``; then the setup ends (Workspace ``narrow``,
        a listing's end only as its ``delegation`` allows: ``narrow {tools}`` or, under ``same``, a duplicate; Auth
        ``derive``) together; then ``task`` or ``configure`` with those ends and a duplicate of the Model's end."""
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
            self.ask(ctx, now, pb.end, {"op": "prov", "type": self.type, "def": definition}, P_.HELPER, helper=name, work=n)
            return 1
        name = w.helper
        assert c.end is not None
        spec = c.spec or {}
        if (w.own or {}).get("step") == "new":
            allow, asked, resources, same = spec.get("allow"), [], set(), []
            ws = H.active(s, "workspace")
            if ws is not None and H.features(s)["workspace"]:
                self.ask(ctx, now, ws.end, {"op": "narrow", "prefix": spec["prefix"], "mode": "rw" if spec.get("write") else "r"},
                         P_.HELPER, helper=name, work=n, source="workspace")
                asked.append("workspace")
            for role, bid in sorted(s.active_bindings.items()):
                b = s.held.get(bid)
                if not role.startswith("listing:") or b is None or b.status != "ACTIVE" or b.end is None:
                    continue
                names = [t for t, x in s.tool_table.items() if x.binding == bid and (allow is None or t in allow)]
                narrow = isinstance(b.delegation, dict) and "narrow" in b.delegation
                if not names or b.delegation != "same" and not narrow or b.delegation == "same" and self.withheld(s, role) is not None:
                    continue                    # I.3.3: only as the binding's delegation allows; ``none`` passes nothing
                resources |= {s.tool_table[t].entry["credential"]["resource"] for t in names if s.tool_table[t].entry.get("credential")}
                if b.delegation == "same":
                    same.append(role)           # a duplicate, made with the ``task``
                    continue
                pre = H.role_prefix(s, role) + "__"
                self.ask(ctx, now, b.end, {"op": "narrow", "tools": [t.removeprefix(pre) for t in names]}, P_.HELPER,
                         helper=name, work=n, source=role)
                asked.append(role)
            auth = H.active(s, "auth")
            if auth is not None:
                self.ask(ctx, now, auth.end, {"op": "derive", "grants": [{"resource": r} for r in sorted(resources)]},
                         P_.HELPER, helper=name, work=n, source="auth")
                asked.append("auth")
            c.wants, c.spec = asked, {**spec, "same": same}
            w.own = {**(w.own or {}), "step": "setup"}
            return 1
        ends = dict(c.ends)
        model = H.active(s, "model")
        if model is not None:
            ends["model"] = ctx.duplicate(model.end)
        for role in spec.get("same") or []:
            b = H.active(s, role)
            if b is not None and b.delegation == "same" and self.withheld(s, role) is None:  # checked again as it is sent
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
        self.ask(ctx, now, c.end, req, P_.HELPER, helper=name, work=n)
        return 1

    # ---- RELAY (II.5.19) ----------------------------------------------------------------------------------------------

    @state(Phase.RELAY)
    def relay(self, ctx: TransitionContext[AgentState]) -> None:
        """Helpers' questions passed to ``interaction`` (I.3.3). Waits for: nothing. Sends: each relayed ``ask``. Past due:
        withdrawn; the helper gets Interaction's answer to the withdrawal (H48, U1). Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_relay(ctx, now):
            return self.go(ctx, now, self.home(s))
        for k, p in self.overdue(s, now, (P_.RELAY,)):
            p.abandoned = True
            if k not in s.withdrawals:
                s.withdrawals.append(k)
        ask = H.active(s, "interaction")
        for k in self.relays_wanted(s):
            r = s.relayed[k]
            r.call = self.ask(ctx, now, ask.end, r.job.req, P_.RELAY, binding=s.active_bindings["interaction"], source=k)
        self.go(ctx, now, self.home(s))

    # ---- ANSWER (II.5.20) ---------------------------------------------------------------------------------------------

    @state(Phase.ANSWER)
    def answer_job(self, ctx: TransitionContext[AgentState]) -> None:
        """Answer the job served. Waits for: nothing. Sends: a ``message``'s reply, in the commit that ends the turn (A2);
        a refresh answer is queued; a ``task``'s goes last, with HANDOVER. A turn's sent and late calls stay and are answered later (I.8.3). Next: home (CLOSING with a closer,
        else IDLE)."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if s.refresh is not None:
            r = s.refresh
            if s.closer is not None or r.stopped:
                s.answers.append(Answer(r.job, P.refused("closed" if s.closer is not None else "stopped")))
            elif self.prepare_row(ctx, now) is Phase.ANSWER:
                found = {"tools": sorted(H.visible(s)), "skills": sorted(s.skill_index), "services": sorted(s.services)}
                s.answers.append(Answer(r.job, bounds.fit(P.ok(found), bounds.answer(), ran=True)))
            else:
                return self.go(ctx, now, self.home(s))
            s.refresh = None
            return self.go(ctx, now, self.home(s))
        if s.turn is None or not self.outcome(s):
            return self.go(ctx, now, self.home(s))
        t = s.turn
        opaque: dict = {}
        if s.closer is not None or t.stopped:
            text, status, reason = "the turn was stopped", "stopped", None
        elif t.end is not None:
            text, status, reason = t.end, t.status, t.reason
            opaque = t.opaque or {} if status == "completed" else {}
        else:
            text, status, reason = f"the model cannot be had: {self.model_failed(s)}"[:500], "failed", "no_model"
        s.inference, s.compaction = None, None                          # late answers are dropped by H37, H38
        said: dict = {**H.text_result(text), "status": status, **({"reason": reason} if reason else {})}
        if t.job.req["op"] == "task":                                   # told only in the last answer (B3), its event with it
            if s.closer is None:
                s.closer = Closer()
            s.closer.task, s.closer.result, s.closer.seq, s.closer.text = t.job, said, t.seq, text
            s.closer.opaque = opaque or None
        else:
            F.tell(s, "answer", text=text, **opaque)
            untold = [u for u in s.unsettled if not u.told and not u.given]
            for u in untold:
                u.told = True
            if untold:
                said["unknown"] = [H.unknown_item(u) for u in untold][:64]
            # sent here, in the commit that ends the turn and tells its answer event (Formal A2: the reply is to the
            # message of the turn the commit ends), with its records entry
            self.answer(ctx, t.job, bounds.fit(P.ok(said), bounds.answer(), ran=True))
            if s.once and s.closer is None:
                s.closer = Closer()
        if t.stopped:                           # a stopped turn's runs are stopped with it; a turn that ends keeps them
            for x in s.started:
                if x.turn == t.seq:
                    x.due = True
        s.approvals = [a for a in s.approvals if a.expires.get("until") != f"turn:{t.seq}"]
        if s.plan is not None:
            if s.plan.call is not None and s.plan.call not in s.withdrawals:
                s.withdrawals.append(s.plan.call)
            s.plan = None
        s.turn = None
        self.go(ctx, now, self.home(s))

    # ---- ARM_WAIT (II.5.3) --------------------------------------------------------------------------------------------

    @state(Phase.ARM_WAIT)
    def arm_wait(self, ctx: TransitionContext[AgentState]) -> None:
        """A tracked wake-up for the next due, and none that is not needed (timing.md Pattern B). Waits for: nothing.
        Sends: no message; gives back the end of each Wait the plan names (its ``WaitRec`` dropped; a ``woke`` already on
        its way is ignored by H50), then spawns ``std.wait {until_ms, id}`` if the plan asks, its ``WaitRec`` and
        ``last_spawn_ms`` in the commit of the spawn. Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_arm_wait(ctx, now):
            return self.go(ctx, now, self.home(s))
        until, back, earlier = self.wait_plan(s, now)
        for w in back:
            if ctx.owns(w.ep):
                ctx.transfer(w.ep, via=w.ep)
            s.waits = [x for x in s.waits if x != w]
        if until is not None:
            wid, s.next_wait = s.next_wait, s.next_wait + 1
            init = timing.wait_init(until, wid)
            ep = ctx.spawn("std.wait", init)
            s.slice_ms = init["slice_ms"]           # the gate until the next spawn, the check's too
            s.waits = [*s.waits, timing.WaitRec(wid, ep, until)]
            s.last_spawn_ms = now
        if earlier is not None:             # B3: the newest tracked Wait moved to an earlier due, no new Wait
            w, t = earlier
            ctx.send(w.ep, P.Earlier(t))
            s.waits = timing.retimed(s.waits, w, t)
        self.go(ctx, now, self.home(s))

    # ---- CANCEL_WORK (II.5.21) ----------------------------------------------------------------------------------------

    @state(Phase.CANCEL_WORK)
    def cancel_work(self, ctx: TransitionContext[AgentState]) -> None:
        """Stop what the Agent started. Waits for: nothing. Sends: the stop operation of each started command due, and
        ``stop`` to each helper whose work was stopped. Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_cancel_work(ctx, now):
            return self.go(ctx, now, self.home(s))
        for x in s.started:
            if x.due and not x.sent:
                x.sent = True
                b = s.held.get(x.binding)
                if b is not None and b.end is not None and self.there(ctx, b.end):
                    self.ask(ctx, now, b.end, x.req, P_.STOP_STARTED, binding=x.binding, started=x.id)
        s.started = [x for x in s.started if not x.sent or any(p.started == x.id for p in s.pending.values())]
        for name, c in s.helpers.items():
            if c.stop_due and c.end is not None:
                c.stop_due = False
                if self.there(ctx, c.end):
                    self.ask(ctx, now, c.end, {"op": "stop"}, P_.HELPER_STOP, helper=name)
        self.go(ctx, now, self.home(s))

    # ---- WITHDRAW_QUESTIONS (II.5.22) ---------------------------------------------------------------------------------

    @state(Phase.WITHDRAW_QUESTIONS)
    def withdraw_questions(self, ctx: TransitionContext[AgentState]) -> None:
        """Waits for: nothing. Sends: ``withdraw {key}`` for each recorded withdrawal (the question's own answer is still
        taken by its handler). Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        for key in s.withdrawals:
            call = s.calls.get(key)
            if call is not None and self.there(ctx, call.to) and key not in s.sent_withdrawals:
                ctx.send(call.to, P.Withdraw(key=key))
                s.sent_withdrawals.append(key)
        s.withdrawals = []
        s.sent_withdrawals = [k for k in s.sent_withdrawals if k in s.calls]
        self.go(ctx, now, self.home(s))

    # ---- SETTLE_EFFECTS (II.5.23) -------------------------------------------------------------------------------------

    @state(Phase.SETTLE_EFFECTS)
    def settle_effects(self, ctx: TransitionContext[AgentState]) -> None:
        """Unknown effects towards settlement or hand-over (README §5, B4). Waits for: nothing. Sends: ``reconcile``,
        ``check_effect`` or ``record_resolution`` as each entry's ``next`` names; one ``resolver`` per binding for the
        entries whose resolver end is due. Keeps the retry policy of a refused ``resolver`` (its deadline committed; due,
        its ``resolver`` goes in a later activation). Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_settle_effects(ctx, now):
            return self.go(ctx, now, self.home(s))
        for u in self.paced(ctx, self.steps_due(s), lambda u: bounds.RESOLUTION):   # each a call of at most a resolution
            b = s.held.get(u.binding)
            to = u.end if u.end is not None and ctx.owns(u.end) else b.end if b is not None else None
            if to is None or not self.there(ctx, to):
                u.next = None
                if u.resolving is not None:
                    s.answers.append(Answer(u.resolving, P.refused("unavailable")))
                    u.resolving, u.decision = None, None
                continue
            if u.next == "RECONCILE":
                self.ask(ctx, now, to, {"op": "reconcile", "call_id": u.call_id}, P_.RECONCILE, binding=u.binding, effect=u.call_id)
            elif u.next == "CHECK" and u.resolving is not None:
                req = u.resolving.req
                # ``by`` is for ``superseded`` only (tool.md §4.2): the person is in the decision recorded next
                self.ask(ctx, now, to, {"op": "check_effect", "call_id": u.call_id, "disposition": req["disposition"],
                                        **({"evidence": req["evidence"]} if "evidence" in req else {})},
                         P_.CHECK, binding=u.binding, effect=u.call_id)
            elif u.next == "CHECK" and u.candidate is not None:
                self.ask(ctx, now, to, {"op": "check_effect", "call_id": u.call_id, "disposition": "superseded"},
                         P_.CHECK, binding=u.binding, effect=u.call_id)
            elif u.next == "RECORD" and u.decision is not None:
                self.ask(ctx, now, to, {"op": "record_resolution", "call_id": u.call_id, "resolution": u.decision},
                         P_.RECORD, binding=u.binding, effect=u.call_id)
            u.next = None
        for u in self.closing_ends(s):                                  # C8
            u.end_due = True
        due: dict[int, list[str]] = {}
        for u in self.ends_due(s):
            due.setdefault(u.binding, []).append(u.call_id)
        for bid, calls in sorted(due.items()):
            b = s.held.get(bid)
            mine = [u for u in s.unsettled if u.call_id in calls]
            if b is None or b.end is None or not self.there(ctx, b.end):
                for u in mine:
                    u.end_due = False
                continue
            self.ask(ctx, now, b.end, {"op": "resolver", "calls": calls, "rights": ["check", "settle"]}, P_.RESOLVER, binding=bid)
            for u in mine:
                u.asked_end, u.end_due = True, False
        for u in self.retries_due(s, now):                              # the policy of a refused resolver (B4)
            if u.end_next is None:
                u.end_next = now + u.end_wait
            else:
                u.end_due, u.end_refused, u.end_next = True, False, None
        self.go(ctx, now, self.home(s))

    # ---- ARCHIVE (II.5.24) --------------------------------------------------------------------------------------------

    @state(Phase.ARCHIVE)
    def archive(self, ctx: TransitionContext[AgentState]) -> None:
        """Waits for: nothing. Sends: one exclusive ``write`` per new event while there is room for its unknown outcome.
        Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_archive(ctx, now):
            return self.go(ctx, now, self.home(s))
        b = H.active(s, "archive")
        bid = s.active_bindings["archive"]
        for e in self.paced(ctx, [e for e in s.events if e["arch"] == "new"], lambda e: 2 * H.size(e) + 256):
            if H.room(s) <= 0:
                break
            path, text, d = H.archived(s.home, e, s.archive_head)
            s.archive_head = d
            e["arch"] = "sent"
            self.ask(ctx, now, b.end, {"op": "write", "path": path, "text": text, "exclusive": True}, P_.ARCHIVE, binding=bid,
                     effect=str(e["seq"]))
        self.go(ctx, now, self.home(s))

    # ---- CLOSE_HELPERS (II.5.25) --------------------------------------------------------------------------------------

    @state(Phase.CLOSE_HELPERS)
    def close_helpers(self, ctx: TransitionContext[AgentState]) -> None:
        """End helpers and collect what they leave (I.1.4, I.8.2, A4). Waits for: nothing. Sends: ``close`` (repeated
        under the same key when its call's deadline passes, the new ``due`` from ``close_waits_ms`` in the repeat's
        commit; then given up with its end kept for HANDOVER), ``unresolved``; gives back the ends made for a released
        helper. Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_close_helpers(ctx, now):
            return self.go(ctx, now, self.home(s))
        for name, c in list(s.helpers.items()):
            if c.status == "GIVEN_UP":
                continue
            there = c.end is not None and self.there(ctx, c.end)
            if c.close_due and c.end is not None and c.close is None:
                if there:
                    key = self.ask(ctx, now, c.end, {"op": "close"}, P_.HELPER_CLOSE, helper=name)
                    c.close, c.close_due, c.status = {"call": key, "sent": 1}, False, "CLOSING"
                else:
                    c.close_due, c.status = False, "ENDED"
                    self.maybe_release(s, name)
            elif c.close is not None and self.past(s.pending.get(c.close["call"]), now):
                self.repeat(ctx, now, c.close, c.end if there else None) or self.give_up(ctx, name, c, c.close["sent"])
            if c.unresolved_due and there and c.status != "GIVEN_UP":
                self.ask(ctx, now, c.end, {"op": "unresolved"}, P_.HELPER_CLOSE, helper=name)
                c.unresolved_due = False
            if c.release_due:
                for e in c.ends.values():
                    if ctx.owns(e):
                        ctx.transfer(e, via=e)
                del s.helpers[name]
        self.go(ctx, now, self.home(s))

    def repeat(self, ctx: TransitionContext[AgentState], now: int, rep: dict, to: Endpoint | None) -> bool:
        """A repeated call past its deadline (a helper's ``close``, a ``dispose``): sent again under the same key (README
        §1) with its next ``due`` in this commit, while ``close_waits_ms`` has a wait left; else its deadline is acted on
        for good (``abandoned``) and False: the caller gives up."""
        s, key = ctx.state, rep["call"]
        p = s.pending.get(key)
        wait = self.wait_of(s, p.purpose, "close" if p.purpose == P_.HELPER_CLOSE else "dispose", rep["sent"] + 1) \
            if p is not None else None
        if p is None or wait is None or to is None or key not in s.calls:
            if p is not None:
                p.abandoned = True
            return False
        ctx.send(to, P.Call(key, s.calls[key].req))
        rep["sent"] += 1
        p.due = now + wait
        return True

    def give_up(self, ctx: TransitionContext[AgentState], name: str, c: Child, sent: int) -> None:
        """After the last wait: ``GIVEN_UP``; its end and pending entries kept for HANDOVER (``leftovers[].ep``)."""
        s = ctx.state
        c.status = "GIVEN_UP"
        self.leftover(s, {"what": f"helper {name}", "out": {"no_close_answer": sent}, "helper": name})
        for e in c.ends.values():
            if ctx.owns(e):
                ctx.transfer(e, via=e)
        c.ends, c.stop_due, c.unresolved_due, c.close_due = {}, False, False, False
        if c.task is not None and c.task in s.work:
            F.result(s, c.task, P.refused("given_up: no close answer"))
            c.task = None

    # ---- DISPOSE_SANDBOX (II.5.26) ------------------------------------------------------------------------------------

    @state(Phase.DISPOSE_SANDBOX)
    def dispose_sandbox(self, ctx: TransitionContext[AgentState]) -> None:
        """Release a Sandbox the Agent made (I.8.4). Waits for: nothing. Sends: ``dispose`` once no call or command of it
        is open (repeated under the same key when its call's deadline passes, then given up with its end kept for
        HANDOVER). Closing, an active owned Sandbox is first released. Next: home."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not self.has_dispose_sandbox(ctx, now):
            return self.go(ctx, now, self.home(s))
        for bid, b in list(s.held.items()):
            if s.closer is not None and b.owned and b.status == "ACTIVE" and b.role == "sandbox":
                F.release(s, bid)                                       # DISPOSE_DUE: its dispose in a later activation
            elif b.status == "DISPOSE_DUE" and self.releasable(s, bid) and not any(x.binding == bid for x in s.started):
                if b.end is not None and self.there(ctx, b.end):
                    key = self.ask(ctx, now, b.end, {"op": "dispose"}, P_.DISPOSE, binding=bid)
                    b.status, b.dispose = "DISPOSING", {"call": key, "sent": 1}
                else:
                    b.status = "RELEASING"                              # nobody there to dispose of it: U4 gives it back
            elif b.status == "DISPOSING" and b.dispose is not None and self.past(s.pending.get(b.dispose["call"]), now):
                there = b.end if b.end is not None and self.there(ctx, b.end) else None
                if not self.repeat(ctx, now, b.dispose, there):
                    b.status = "GIVEN_UP"
                    self.leftover(s, {"what": "sandbox", "out": {"no_dispose_answer": b.dispose["sent"]}, "sandbox": bid})
        self.go(ctx, now, self.home(s))

    # ---- HANDOVER (II.5.27) -------------------------------------------------------------------------------------------

    def has_handover(self, ctx: TransitionContext[AgentState], now: int) -> bool:
        """After the last answer: askers; duties left with the heir gone and a designated party there; a released helper;
        or nothing left at all (the exit)."""
        s = ctx.state
        if s.askers or any(c.release_due for c in s.helpers.values()):
            return True
        if self.party(ctx) is not None and self.left_over(s):
            return True
        return self.exit_ready(s)

    def party(self, ctx: TransitionContext[AgentState]) -> Endpoint | None:
        """The designated party, when the heir is gone (I.8.2): never the admin end."""
        s = ctx.state
        if s.heir is not None and self.there(ctx, s.heir):
            return None
        m = s.handover_ep
        return m if m is not None and m != s.heir and self.there(ctx, m) else None

    @staticmethod
    def left_over(s: AgentState) -> bool:
        return any(not u.given and u.end is not None for u in s.unsettled) \
            or any(c.status == "GIVEN_UP" for c in s.helpers.values()) or any(b.status == "GIVEN_UP" for b in s.held.values())

    def exit_ready(self, s: AgentState) -> bool:
        return not any(not u.given for u in s.unsettled) and not s.pending and not s.answers and not s.askers \
            and not s.helpers and not any(b.status == "GIVEN_UP" for b in s.held.values()) and not self.archive_owed(s)

    @state(Phase.HANDOVER)
    def handover(self, ctx: TransitionContext[AgentState]) -> None:
        """The last answer and every transfer of a duty (I.8.2, B4, B5); then the final give-back. Waits for: nothing.
        Sends the one step that holds: the last answer (sent here, with its records, transfers and ``given`` marks in one
        commit); a hand-over (``unresolved`` answers; ``handover`` to the designated party); the exit. Next: CLOSING, or
        ENDED (exit)."""
        s, now = ctx.state, self.now(ctx.state)
        self.upkeep(ctx)
        if not s.last_sent:
            if self.holding(ctx, now):
                return self.go(ctx, now, Phase.CLOSING)
            self.last_answer(ctx, now)
            if self.exit_ready(s):              # nothing left: the exit in the same commit; a session stops a target
                return self.exit(ctx, now)      # that still holds its ends when it reads the ``close`` answer
            return self.go(ctx, now, Phase.CLOSING)
        if s.askers or any(c.release_due for c in s.helpers.values()) or self.party(ctx) is not None and self.left_over(s):
            self.hand_over(ctx)
            return self.go(ctx, now, Phase.CLOSING)
        if not self.exit_ready(s):
            return self.go(ctx, now, Phase.CLOSING)
        self.exit(ctx, now)

    def exit(self, ctx: TransitionContext[AgentState], now: int) -> None:
        """The exit: every end given back, every live Wait's end included (``waits`` emptied), ``ENDED``."""
        s = ctx.state
        for bid, b in list(s.held.items()):
            if b.end is not None and ctx.owns(b.end):
                ctx.transfer(b.end, via=b.end)
            F.gone_binding(s, bid)
        s.active_bindings = {}
        for w in s.waits:
            if ctx.owns(w.ep):
                ctx.transfer(w.ep, via=w.ep)
        s.waits = []
        self.give_back(ctx)
        self.go(ctx, now, Phase.ENDED)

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

    def given_up_ends(self, ctx: TransitionContext[AgentState], to: Endpoint | None, leftovers: list[dict]) -> None:
        """Each given-up helper's and Sandbox's end transferred to the live heir ``to`` as its leftover's ``ep``, its
        pending entries and record removed. With no live heir nothing is transferred: they stay (invariant 24)."""
        s = ctx.state
        if to is None:
            return
        for name, c in list(s.helpers.items()):
            if c.status != "GIVEN_UP":
                continue
            for k in [k for k, p in s.pending.items() if p.helper == name]:
                del s.pending[k]
                s.calls.pop(k, None)
            for x in leftovers:
                if x.get("what") == f"helper {name}" and c.end is not None and ctx.owns(c.end):
                    ctx.transfer(c.end, via=to)
                    x["ep"] = P.ref(c.end)
            del s.helpers[name]
        for bid, b in list(s.held.items()):
            if b.status != "GIVEN_UP":
                continue
            for k in [k for k, p in s.pending.items() if p.binding == bid]:
                del s.pending[k]
                s.calls.pop(k, None)
            for x in leftovers:
                if x.get("what") == "sandbox" and x.get("sandbox") == bid and b.end is not None and ctx.owns(b.end):
                    ctx.transfer(b.end, via=to)
                    x["ep"] = P.ref(b.end)
            F.gone_binding(s, bid)
            if s.active_bindings.get(b.role) == bid:
                del s.active_bindings[b.role]

    @staticmethod
    def shown_leftovers(s: AgentState) -> list[dict]:
        return [{k: v for k, v in x.items() if k not in ("helper", "sandbox")} for x in s.leftovers]

    def last_answer(self, ctx: TransitionContext[AgentState], now: int) -> None:
        """The last answer, one commit (II.5.27): to the ``task`` its ``TurnResult``, to ``close`` its result, to a ``Stop``
        the ``ended`` notice; the resolver ends with exactly one of them, ``given`` only for those transferred."""
        s = ctx.state
        cl = s.closer
        assert cl is not None
        new = [e for e in s.events if e["arch"] == "new"]
        if H.archive_on(s) and new:                                     # knowingly not archived (I.8.5)
            self.leftover(s, {"what": f"archive {new[0]['seq']}–{new[-1]['seq']}", "out": P.refused("unresolved_effects")})
            for e in new:
                e["arch"] = "none"
        targets: list[tuple[str, Any]] = [(k, j) for k, j in (("task", cl.task), ("close", cl.job))
                                          if j is not None and self.there(ctx, j.via)]
        if cl.stop is not None and self.there(ctx, cl.stop):
            targets.append(("stop", cl.stop))
        via = (targets[0][1].via if isinstance(targets[0][1], Job) else targets[0][1]) if targets else None
        designated = s.handover_ep if via is None and s.handover_ep is not None and self.there(ctx, s.handover_ep) else None
        to = via or designated
        if cl.task is not None and cl.text is not None:
            F.tell(s, "answer", text=cl.text, **(cl.opaque or {}))
        handed = self.hand(ctx, to, last=True)
        self.given_up_ends(ctx, to, s.leftovers)
        leftovers = self.shown_leftovers(s)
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
            mine = [k for k, p in s.pending.items() if p.binding == bid]
            if any(u.binding == bid and not u.given for u in s.unsettled) or b.status == "GIVEN_UP":
                continue
            if mine and not all(self.not_holding(s, k, s.pending[k], now) for k in mine):
                continue
            if b.role == "archive" and self.archive_owed(s):
                continue
            for k in mine:                                              # effect-free calls past their deadline: closed with it
                del s.pending[k]
                s.calls.pop(k, None)
            if b.sandbox is not None and b.sandbox.ws_end is not None and ctx.owns(b.sandbox.ws_end):
                ctx.transfer(b.sandbox.ws_end, via=b.sandbox.ws_end)
            if b.end is not None and ctx.owns(b.end):
                ctx.transfer(b.end, via=b.end)
            F.gone_binding(s, bid)
        s.active_bindings = {r: bid for r, bid in s.active_bindings.items() if bid in s.held}
        s.leftovers = [x for x in s.leftovers if "ep" not in x and (x.get("helper") in s.helpers
                                                                    or x.get("sandbox") in s.held)]
        s.last_sent = True

    def hand_over(self, ctx: TransitionContext[AgentState]) -> None:
        """After the last answer: ``unresolved`` answered from what is left; with the heir gone, the rest to the designated
        party only, never the admin end; with none, it stays (B4). A helper released meanwhile goes."""
        s = ctx.state
        for job in list(s.askers):
            s.askers.remove(job)
            self.answer(ctx, job, P.ok(self.hand(ctx, job.via)))
        for name, c in list(s.helpers.items()):
            if c.release_due:
                for e in c.ends.values():
                    if ctx.owns(e):
                        ctx.transfer(e, via=e)
                del s.helpers[name]
        m = self.party(ctx)
        if m is None or not self.left_over(s):
            return
        handed = self.hand(ctx, m)
        self.given_up_ends(ctx, m, s.leftovers)
        leftovers = [x for x in self.shown_leftovers(s) if "ep" in x]
        ctx.send(m, Handover(unknown=handed["unknown"], resolvers=handed.get("resolvers"), more=handed["more"],
                             **({"leftovers": leftovers} if leftovers else {})))
        s.leftovers = [x for x in s.leftovers if "ep" not in x]
        s.heir = m

    # ---- ENDED (II.5.28) ----------------------------------------------------------------------------------------------

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[AgentState]) -> None:
        """Everything is handed over: end once no peer holds an end. Waits for: the peers' ends to come back. Sends:
        answers to calls arriving now (U1), releases; closes returned channels; terminates when nothing is left."""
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


assert set(SELECTORS) | set(DUTIES) <= set(Phase)
