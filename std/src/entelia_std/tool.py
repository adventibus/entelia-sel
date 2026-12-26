"""A Tool (SEL4, T0–T3): each call is recorded with its answer, so that asking again has no second effect.

A Tool is a ``Service`` with ``OPS``, **one** ``effect`` class (SEL4 ``Tool.effectClass``: one whose operations
differ takes the most demanding) and ``invoke``. ``LOCAL`` operations change only its own state and invoke
nothing (``local``); ``READS`` are invoked but change nothing outside, so they are not in the ledger.

An unsettled effect (``St.INTENT``, ``St.UNCERTAIN``) ends when someone with the right to it says what happened
(``record_resolution``): then it is settled, and goes like any other. At ``UNRESOLVED`` of them from one calling
end the Tool takes no new effect through that end; other callers are still served. All of them together are
bounded by the state's size (``full``), like every entry of the record.

A result enters the record in one of two ways:

- ``read``, ``idempotent``, ``deduplicated``: invoked and recorded in one commit. A commit that fails is made
  again, and so is the invocation: harmless for these classes;
- ``nonrepeatable``: first the intent alone, committed; then the invocation, in the same activation; then the
  result. An intent found by a later activation is never invoked: it is ``uncertain`` (H_NR).

Every effect but a read is also reserved in SEL's ledger before it starts (``effects``;
docs/spec/proposals/external-effects.md), which no restore takes back.

Who may say what happened is who holds the channel of the call. With ``resolver`` a holder gets a channel that
can do only that, for the calls and the rights it names: to keep it, or to give it to someone else. ``unsettled``
lists what is still open; ``reconcile`` lets the Tool find out by itself, where its backend can tell; ``describe``
says what the Tool promises of its effects (docs/spec/executors/tool.md, Part I §4.2, §4.3; Part II).

A backend says how it failed (README §3): ``NotSent`` (nothing reached the other system), ``Rejected(kind)`` (it
answered that it did nothing) or ``Unknown`` (sent, and no usable answer); any other exception counts as ``Unknown``.

Control states (``step``; tool.md §II.5), one responsibility each: ``SERVE`` serves each call read, once, with its
per-call steps in Formal SEL4's order; ``RECOVER`` closes the intents a lost activation left; ``ADOPT`` takes the
operator's ledger resolutions for calls nobody can settle through the protocol any more, at most once per
``adopt_wait_ms``. The shared bookkeeping ``upkeep`` (K) runs at the top of every state function and starts no
request. An executor built on it adds the states of its own other responsibilities (``after_serving``).

A state that rests with a timed duty pending (``dues``: here the orphans' lookup at ``adopt_next``; an executor adds
its own) rests with ``RetryLater(min(time until the earliest due, tick_ms))`` (``rest_timed``; README §8a), so the
duty is done with no other traffic and new input waits at most one tick; with none pending it rests without a hint."""

from __future__ import annotations

import logging
import time
from typing import Any, ClassVar, TypeVar

from entelia.errors import ActivationOver, Transient
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, RetryLater, StandardExecutor, State, TransitionContext, state

from . import bounds, effects, runtime, timed
from . import protocol as P
from .jcs import sha256
from .keyed import Job
from .record import Kept, Recorded, RecordState, St

CLASSES = ("read", "idempotent", "deduplicated", "nonrepeatable")       # least to most demanding
UNRESOLVED = 64                             # per calling end
RESOLVERS = 256                             # live resolver channels; at the limit no new one is made
RIGHTS = {"check_effect": "check", "record_resolution": "settle", "reconcile": "settle"}
EFFECT_OPS = frozenset({*P.EFFECT_OPS, "resolver", "reconcile", "unsettled"})     # about an effect, not one: the settlement contract
SHARED = frozenset({"describe"})            # every Tool's, of every class
PAGE = 64                                   # calls in one answer of ``unsettled``
UNSETTLED_BYTES = bounds.SMALL + PAGE * 512 # its answer: a call's name, key (128 characters at most), operation and time each
SERVE, RECOVER, ADOPT = "SERVE", "RECOVER", "ADOPT"     # the shared control states (tool.md §II.5)
ADOPT_WAIT_MS = 60_000
# While the ledger cannot be used, a call that needs it waits in ``work`` and is tried again this often. Not longer: the
# executor is not offered before the time a release names, and calls that need no ledger (``READS``) wait for it too.
LEDGER_AGAIN_MS = 2_000                      # between two lookups of the operator's resolutions: a policy default (README §8a)


def now_ms() -> int:
    """The Worker's clock, in ms: when ``ADOPT`` reads the ledger again (a backend fact, like the ledger's ``at``)."""
    return int(time.time() * 1000)


class NotSent(Exception):
    """Nothing of the call reached the other system."""


class Rejected(Exception):
    """The other system answered that it did nothing: refused with ``kind``."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class Unknown(Exception):
    """Sent, and no usable answer came: it may have taken effect."""

log = logging.getLogger("entelia_std")


def unresolved(s: Any, via: Endpoint) -> int:
    """The unsettled effects of the calls made through ``via``: one caller's unknown outcomes stop only its own."""
    return sum(k.st is not St.DONE and k.job.via == via for k in s.record)


def is_page(req: dict) -> bool:
    """``{limit?: 1..64, cursor?: str}`` (README §7)."""
    limit, cursor = req.get("limit", PAGE), req.get("cursor")
    return type(limit) is int and 1 <= limit <= PAGE and (cursor is None or isinstance(cursor, str) and cursor.isdigit() and len(cursor) <= 20)


class Resolver(State):                      # what the holder of the other end may do: this, and nothing else
    of: Endpoint                            # the channel the calls were made through
    by: Endpoint                            # and the one this was asked for through
    calls: list[str]                        # not settled yet
    rights: list[str]


class ToolState(RecordState):
    omit_defaults = (*RecordState.omit_defaults, "resolvers", "ledger_id", "ledger_seq", "step", "adopt_next", "adopt_wait_ms",
                     "tick_ms")
    resolvers: dict[Endpoint, Resolver] = {}    # by our end
    ledger_id: str = ""                     # the effect ledger it is bound to, from its first effect on (X2)
    ledger_seq: int = 0                     # the highest reservation committed: a ledger that ends below it is a stale copy
    step: str = SERVE                       # the control state: SERVE, RECOVER, ADOPT, or the executor's own
    adopt_next: int = 0                     # the earliest time (ms, Worker clock) ``ADOPT`` reads the ledger again
    adopt_wait_ms: int = ADOPT_WAIT_MS      # fixed at creation
    tick_ms: int = timed.TICK_MS            # the longest rest with a timed duty pending (README §8a); fixed at creation


T = TypeVar("T", bound=ToolState)


def stricter(*classes: str) -> str:
    return max(classes, key=CLASSES.index)


class ToolService(Recorded[T], StandardExecutor[T]):
    effect: ClassVar[str] = "nonrepeatable"         # a Tool that does not say is taken as the most demanding
    control_field = "step"
    LOCAL: frozenset[str] = frozenset()
    READS: frozenset[str] = frozenset()
    HISTORY: tuple[str, ...] = (*Recorded.HISTORY, "resolvers")
    # What its specification states per operation (tool.md §4.3), published by ``describe``; none of them changes the class.
    REPEAT_SAFE: frozenset[str] = frozenset()   # safe to send again under a new key, given the backend and concurrent callers
    EFFECT_FREE: frozenset[str] = frozenset()   # no outside effect at all (``READS`` are also): ``not_happened`` on ``no_effect``
    SUPERSEDABLE: frozenset[str] = frozenset()  # superseding is safe, by the rule ``achieved`` gives

    # What it declares of its effects (external-effects.md X1, C-a, C-g): a value, or a method of the state, never of a
    # Worker's configuration: what changes an answer's meaning is fixed when the executor is made, and the same on every
    # Worker (tool.md §4.3, F1). None: the backend guarantees nothing, and nothing is assumed.
    client_wait_ms: Any = None              # how long this Worker waits for an answer: evidence of nothing
    effect_deadline_ms: Any = None          # after it the **backend** guarantees that the operation can complete no more
    dedup_ttl_ms: Any = None                # how long the **backend** knows an idempotency key (``deduplicated``)
    retain_results: Any = True              # False: the ledger keeps digests of results, never bodies
    reconcile: Any = None                   # ``(state, call_id, row)`` → happened | not_happened | unknown, where the service can say;
                                            # asked again, the same definite answer, and nothing more done (tool.md II.6)
    gone: Any = None                        # ``(state, row)`` → whether all that the call ran on this host is proven ended; None: no telling
    outdated: Any = None                    # ``(state, row)`` → whether the call's version condition no longer holds, at a backend whose
                                            # versions never come back (the fence ``version``); None: no such fence

    def __init_subclass__(cls, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if cls.effect not in CLASSES or not cls.LOCAL | cls.READS <= cls.OPS or cls.LOCAL & cls.READS:
            raise TypeError(f"{cls.__name__}: effect is one of {CLASSES}; LOCAL and READS are parts of OPS, with nothing in common")
        if cls.effect == "nonrepeatable" and cls.READS:
            raise TypeError(f"{cls.__name__}: every result of a nonrepeatable Tool comes from an intent (T2): it has no READS")
        if not cls.REPEAT_SAFE | cls.EFFECT_FREE | cls.SUPERSEDABLE <= cls.OPS - EFFECT_OPS - SHARED:
            raise TypeError(f"{cls.__name__}: REPEAT_SAFE, EFFECT_FREE and SUPERSEDABLE are operations of its own")
        cls.OPS, cls.LOCAL = cls.OPS | SHARED, cls.LOCAL | SHARED
        if cls.effect != "read":
            cls.OPS, cls.LOCAL = cls.OPS | EFFECT_OPS, cls.LOCAL | EFFECT_OPS

    def check(self, before: Any, after: Any) -> bool:
        return super().check(before, after) and after.adopt_wait_ms > 0 and after.tick_ms > 0 \
            and (before is None or (before.adopt_wait_ms, before.tick_ms) == (after.adopt_wait_ms, after.tick_ms))

    def invoke(self, s: Any, job: Job) -> dict:
        """The external operation ``F_T``; its answer."""
        raise NotImplementedError

    def local(self, ctx: TransitionContext[Any], job: Job) -> dict: raise NotImplementedError

    def unfit(self, s: Any, job: Job) -> str | None:
        """Why the call is refused with nothing recorded (asked before an intent)."""

    def prepare(self, s: Any, job: Job) -> dict:
        """What goes into the commit of its intent: changes of the state, and what is kept in ``Kept.given``."""
        return {}

    def reachable(self, s: Any, job: Job) -> None:
        """Raises (``runtime.NotHere``) if this Worker cannot reach the backend the call needs: then nothing is
        recorded and nothing answered, and another Worker serves it. Asked before an intent and before an invocation."""

    def check_worker(self, worker: runtime.StdWorker) -> None:
        """A Worker that starts is to serve this Tool: what would keep it from that is said at once."""
        if self.effect != "read":
            effects.check_configured(worker)

    def class_of(self, s: Any) -> str:
        """Its effect class: the type's, or fixed in the state when the executor was made."""
        return self.effect

    def target(self, s: Any, job: Job) -> Any:
        """What the call acts on, as its identity has it (X1): never a secret."""
        return {"tool": self.type}

    def identified(self, req: dict) -> dict:
        """The request as its identity has it. Without a credential reference: the call sent again with a renewed
        one is the same call; whose it is, ``target`` says."""
        return req

    def shown(self, req: dict) -> Any:
        """What the ledger keeps of a request for the operator to read (its digest is always kept)."""
        return self.identified(req)

    def achieved(self, s: Any, wanted: dict, req: dict, result: Any) -> bool:
        """Whether the recorded ``ok`` result of the later call ``req`` shows the effect that the request ``wanted`` of a
        ``SUPERSEDABLE`` operation asked for achieved (an ``ok`` alone does not: a failed command or a tool's ``error: true``
        can be ``ok``)."""
        return False

    def op_schema(self, op: str) -> Any:
        """What the operation takes, for its ``revision``: its input schema, where the Tool states one."""
        return None

    def declared(self, s: Any, name: str) -> Any:
        v = getattr(self, name)
        return v(s) if callable(v) else v

    def answer_bytes(self, req: dict) -> int:
        """The most its answer to ``req`` takes."""
        return bounds.RESOLUTION if req["op"] in EFFECT_OPS else bounds.result()

    def answer_room(self, req: dict) -> int:
        """``answer_bytes``, except for the operations every Tool shares, whose answers are its own to bound."""
        if req["op"] == "unsettled":
            return UNSETTLED_BYTES
        if req["op"] == "describe":
            return bounds.result()
        return bounds.RESOLUTION if req["op"] in EFFECT_OPS else self.answer_bytes(req)

    def room(self, req: dict) -> int:
        return bounds.SMALL + self.answer_room(req)

    def affects(self, s: Any, job: Job) -> bool:
        """Whether a call may have an outside effect: what the bound of unsettled calls stops (tool.md §9)."""
        op = job.req["op"]
        return self.class_of(s) != "read" and op not in self.LOCAL | self.READS | self.EFFECT_FREE

    def over_bound(self, s: Any, job: Job) -> bool:
        return self.affects(s, job) and unresolved(s, job.via) >= UNRESOLVED

    # ---- what arrives -------------------------------------------------------------------------
    def needs(self, s):
        return super().needs(s) | {k.job.via for k in s.record if k.st is St.UNCERTAIN}     # whoever may say what happened

    def asked(self, ctx: HandlerContext[T], job):
        r = ctx.state.resolvers.get(job.via)
        if r is not None and (why := self.beyond(r, job.req)):
            return self.answer_later(ctx, job, P.refused(why))
        super().asked(ctx, job)

    # ---- what it does: the control states (tool.md §II.5) ----------------------------------------------

    @state(SERVE)
    def serve(self, ctx: TransitionContext[T]):
        """Serve each call read, oldest first, once (§II.5.1).
        Waits for: calls (H8), answers owed. Sends: each call's reply; a resolver end with its ``ok``.
        Next: ``RECOVER`` when a lost activation left an intent; the executor's own state (``after_serving``);
        ``ADOPT`` when an orphan's resolution is due to be looked up; else stays (``rest_timed``)."""
        s = ctx.state
        if self.lost_intents(s):            # (a) no activation of SERVE leaves one committed: a lost Worker's
            return ctx.enter(RECOVER)
        self.upkeep(ctx)                    # (b)
        while (job := self.next_call(s)) is not None:      # (c) one commit per call
            s.work.remove(job)
            self.serve_call(ctx, job)
            ctx.commit()
        self.upkeep(ctx)
        if (own := self.after_serving(ctx)) is not None:   # (d)
            return ctx.enter(own)
        if self.orphans(ctx) and s.adopt_next <= now_ms():     # (e)
            return ctx.enter(ADOPT)
        self.rest_timed(ctx)                # (f) rest; with a timed duty pending, woken by its time or a tick

    @state(RECOVER)
    def recovering(self, ctx: TransitionContext[T]):
        """Close every intent a lost activation left: each such call is answered ``uncertain`` once (§II.5.2).
        Waits for: nothing. Sends: ``uncertain {call_id}`` per intent (a local operation's answer). Next: ``SERVE``."""
        self.upkeep(ctx)
        lost = self.lost_intents(ctx.state)
        for k in lost:                      # one commit per entry; the last holds the step
            self.recover(ctx, k)
            if k is not lost[-1]:
                ctx.commit()
        ctx.enter(SERVE)

    @state(ADOPT)
    def adopting(self, ctx: TransitionContext[T]):
        """Take the operator's resolution, recorded in the ledger, for each orphan (§II.5.3).
        Waits for: the ledger, at ``adopt_next``. Sends: nothing (nobody is there to be told). Next: ``SERVE``."""
        s = ctx.state
        self.upkeep(ctx)
        with effects.reported():            # an unusable ledger: NotHere, nothing committed; another activation tries again
            held = effects.ledger()
            for k in self.orphans(ctx):
                assert k.call_id is not None    # an orphan has a call in the ledger
                row = held.row(k.call_id)
                if row is not None and row["resolution"] is not None:
                    self.adopt(s, k.call_id, row["resolution"])
        s.adopt_next = now_ms() + s.adopt_wait_ms
        ctx.enter(SERVE)

    # ---- what the state functions read: pure lookups -----------------------------------------------------

    def lost_intents(self, s) -> list[Kept]:
        """The intents a lost activation left (``SERVE`` makes and settles each within one activation), oldest first."""
        return [k for k in s.record if k.st is St.INTENT]

    def orphans(self, ctx: TransitionContext[T]) -> list[Kept]:
        """The unsettled calls nobody can settle through the protocol any more: their calling end and every resolver
        of them gone."""
        s = ctx.state
        live = {c for e, r in s.resolvers.items() if self.there(ctx, e) for c in r.calls}
        return [k for k in s.record if k.st is St.UNCERTAIN and k.call_id and k.call_id not in live
                and not self.there(ctx, k.job.via)]

    def after_serving(self, ctx: TransitionContext[T]) -> Any:
        """``SERVE`` (d): the executor's own next state once nothing is left to serve, or None. A selector: it reads the
        state and starts nothing."""
        return None

    def dues(self, ctx: TransitionContext[T]) -> list[int]:
        """The times (ms, Worker clock) of the timed duties pending (README §8a): the lookup of the orphans'
        resolutions at ``adopt_next``. An executor adds its own (a retry, a sweep). A pure lookup."""
        return [ctx.state.adopt_next] if self.orphans(ctx) else []

    def clock_ms(self) -> int:
        """The clock its ``dues`` are in: the Worker's (an executor with a clock of its own says so)."""
        return now_ms()

    def rest_timed(self, ctx: TransitionContext[T]) -> None:
        """The rest of a state function (README §8a, timed duties): with a duty pending, what is done is committed and
        the activation ends with ``RetryLater(min(time until the earliest due, tick_ms))``: a release with a hint keeps
        the executor from being offered before it, whatever arrives (scheduler.md §3), so the hint never exceeds a
        tick; with none, a plain rest (no hint: only a message wakes it)."""
        wake = timed.wake_ms(self.dues(ctx), self.clock_ms(), ctx.state.tick_ms)
        if wake is not None:
            ctx.commit()
            raise RetryLater(wake, "a timed duty is pending")

    # ---- the shared bookkeeping K (tool.md §II.5): in every state, starting no request -------------------

    def upkeep(self, ctx: TransitionContext[T]):
        """K1 answers owed, K2 what was read, K3 released results, K4 settled resolvers, K5 releases of our own keys,
        K6 channels given back. It decides nothing new, and never starts a call or an outside effect."""
        s = ctx.state
        asked = s.next_key
        self.send_answers(ctx)
        self.keep_what_came(ctx)
        self.drop_released(s)
        self.end_resolvers(ctx)
        self.release_keys(ctx)
        self.close_returned(ctx)
        assert s.next_key == asked, "the shared bookkeeping starts no request"

    def next_call(self, s) -> Job | None:
        """The oldest. Only while the ledger cannot be used do ``READS``, which do not need it, pass the calls that wait for it."""
        if not s.work:
            return None
        read = next((j for j in s.work if j.req["op"] in self.READS), None)
        if read is not None and read is not s.work[0]:
            try:
                effects.ledger().usable(s.ledger_id, s.ledger_seq)
            except effects.Unusable:
                return read
        return s.work[0]

    def serve_call(self, ctx: TransitionContext[T], job):
        s, local = ctx.state, job.req["op"] in self.LOCAL
        if self.repeated(ctx, job):
            return
        if self.class_of(s) == "nonrepeatable":
            return self.serve_once(ctx, job, local)
        if self.over_bound(s, job):         # nothing recorded, nothing reserved
            return self.reply(ctx, job, P.refused("unresolved_effects"))
        k = Kept(job)
        s.record.append(k)
        out = self.act_local(ctx, job) if local else self.invoke_again(ctx, k)
        if out is None or P.outcome(out) == "uncertain":
            ctx.commit()                    # ``uncertain`` is said only of an intent already committed
            return self.recover(ctx, k) if out is None else self.settle(ctx, k, out)
        self.settle(ctx, k, out)

    def serve_once(self, ctx: TransitionContext[T], job, local):
        s = ctx.state
        if not local:
            why = self.unfit(s, job) or ("unresolved_effects" if self.over_bound(s, job) else None)
            if why:
                return self.reply(ctx, job, P.refused(why))
            self.reachable(s, job)
            runtime.activation_live()       # the right is ending: no intent, and the next activation serves the call
            runtime.commits_left(2)         # so is the budget: an intent whose activation ends with it would be ``uncertain``
        k = Kept(job, made=list(runtime.current_commit()))
        if not local:
            with effects.reported():        # a ledger that cannot be used: no intent, no answer
                call = self.ledger_call(s, k)
                call.unfenced()
            s.ledger_id, k.call_id, k.given = call.ledger_id, call.call_id, self.prepare(s, job)
        s.record.append(k)
        ctx.commit()                        # from here on, it may have happened
        self.settle(ctx, k, self.act_local(ctx, job) if local else self.invoke_once(ctx, k))

    def settle(self, ctx: TransitionContext[T], k, out):
        """The answer recorded is the answer sent."""
        if P.outcome(out) == "uncertain":
            out = P.uncertain(k.call_id)
        super().settle(ctx, k, bounds.fit(out, self.answer_room(k.job.req), ran=self.class_of(ctx.state) != "read"))

    def act_local(self, ctx: TransitionContext[T], job):
        s, op = ctx.state, job.req["op"]
        if op == "describe":
            return P.ok(self.described(s))
        if op in EFFECT_OPS and self.class_of(s) == "read":
            return P.refused("unknown_call")        # it has no effects, and perhaps no ledger
        if op == "resolver":
            return self.make_resolver(ctx, job)
        r = s.resolvers.get(job.via)
        of = r.of if r else job.via         # the ledger knows the channel of the call; ``asked`` has checked this one
        if op == "unsettled":
            return self.list_unsettled(s, of, r, job.req)
        if op in EFFECT_OPS:
            with effects.reported():
                out, kept = effects.serve(self, s, Job(of, job.key, job.req))
            if kept is not None:            # written to the ledger before this commit, which holds the state and the answer
                self.adopt(s, job.req["call_id"], kept)
            return out
        return self.local(ctx, job)

    def adopt(self, s, call_id: str, resolution: dict):
        """The ledger's resolution of ``call_id``: the call is settled, and named by no resolver any more."""
        for r in s.resolvers.values():
            r.calls = [c for c in r.calls if c != call_id]
        for k in s.record:
            if k.call_id == call_id and k.st is St.UNCERTAIN:
                self.resolved(k, resolution)

    def resolved(self, k: Kept, resolution: dict):
        """What the same call is answered from now on."""
        said = resolution["disposition"]
        k.st = St.DONE
        k.out = P.ok({"resolved": "happened"}) if said == "happened" else \
            P.ok({"resolved": "superseded", "by": resolution.get("superseded_by")}) if said == "superseded" else P.refused("resolved: " + said)

    def list_unsettled(self, s, of: Endpoint, r: Resolver | None, req: dict) -> dict:
        """The unsettled calls of the end ``of`` (through a resolver: those it names), oldest first by their reservation in
        the ledger, from after ``cursor``; ``next`` if and only if more are left. A cursor is a reservation's number:
        valid as long as the ledger is, and a call settled meanwhile is simply not listed again."""
        if not is_page(req):
            return P.refused("bad_request")
        limit, after = req.get("limit", PAGE), int(req.get("cursor") or 0)
        held = effects.ledger()
        with effects.reported():
            held.usable(s.ledger_id, s.ledger_seq, fenced=False)
            found = []
            for k in s.record:
                if k.job.via == of and k.st is not St.DONE and k.call_id and (r is None or k.call_id in r.calls):
                    row = held.row(k.call_id)
                    if row is not None and row["seq"] > after:
                        found.append((row["seq"], row["reserved_at"], k))
        found.sort(key=lambda x: x[0])
        page = found[:limit]
        out: dict = {"calls": [{"call_id": k.call_id, "key": k.job.key, "op": k.job.req["op"], "since": at} for _, at, k in page]}
        if len(found) > limit:
            out["next"] = str(page[-1][0])
        return P.ok(out)

    def fences(self, s) -> list[str]:
        """The fences it can establish (tool.md §6), each permanent."""
        return [f for f, can in (("deadline", self.declared(s, "effect_deadline_ms") is not None),
                                 ("process_gone", callable(self.gone)), ("version", callable(self.outdated))) if can]

    def revision(self, s, op: str) -> str:
        """What the operation takes and does: its input schema and the Tool's class. An approval binds to it (README §6)."""
        return "sha256:" + sha256({"op": op, "input": self.op_schema(op), "class": self.class_of(s)})

    def described(self, s) -> dict:
        """``describe``: ``effects`` and ``ops[op].revision`` (tool.md §4.3). A value the backend does not guarantee is
        absent. An executor adds what its own specification describes."""
        own = sorted(self.OPS - self.LOCAL) + sorted(self.LOCAL - EFFECT_OPS - SHARED)
        effects_ = {"class": self.class_of(s), "repeat_safe": sorted(self.REPEAT_SAFE), "effect_free": sorted(self.EFFECT_FREE | self.READS),
                    "supersedable": sorted(self.SUPERSEDABLE), "fences": self.fences(s), "reconcile": callable(self.reconcile),
                    "unresolved_limit": UNRESOLVED, "retain_results": self.declared(s, "retain_results") is not False}
        for name in ("dedup_ttl_ms", "effect_deadline_ms"):
            if (v := self.declared(s, name)) is not None:
                effects_[name] = v
        return {"effects": effects_, "ops": {op: {"revision": self.revision(s, op)} for op in own}}

    # ---- who may say what happened to an effect -----------------------------------------------
    def beyond(self, r: Resolver, req) -> str | None:
        """Why the holder of this resolver may not ask this. A call it was not given is as one that never was."""
        if req["op"] in ("resolver", "unsettled"):
            return None                     # ``make_resolver`` gives no more than ``r`` has; ``unsettled`` lists only its calls
        if RIGHTS.get(req["op"]) not in r.rights:
            return "not_permitted"
        return None if req.get("call_id") in r.calls else "unknown_call"

    def make_resolver(self, ctx: TransitionContext[T], job):
        """A new channel for some of the calls of the one asked through, and some of its rights. The channel,
        what it may do and the answer that gives it are one commit."""
        s, calls, rights = ctx.state, job.req.get("calls"), job.req.get("rights")
        if not all(isinstance(x, list) and x and all(isinstance(y, str) for y in x) and len(set(x)) == len(x) for x in (calls, rights)) \
                or not {*rights} <= {*RIGHTS.values()}:
            return P.refused("bad_request")
        r = s.resolvers.get(job.via)
        of = r.of if r else job.via
        if not {*calls} <= ({*r.calls} if r else {k.call_id for k in s.record if k.job.via == of and k.st is St.UNCERTAIN}):
            return P.refused("unknown_call")
        if r and not {*rights} <= {*r.rights}:
            return P.refused("not_permitted")
        if any(o.by == job.via and {*calls} <= {*o.calls} and {*rights} <= {*o.rights} for o in s.resolvers.values()):
            return P.refused("already_given")
        if len(s.resolvers) >= RESOLVERS:
            return P.refused("too_many_resolvers")
        mine = ctx.duplicate(job.via)
        s.resolvers[mine] = Resolver(of, job.via, calls, rights)
        return P.ok({"ep": P.ref(mine.dual)})

    def end_resolvers(self, ctx: TransitionContext[T]):
        """One whose calls are all settled goes back to its holder, who closes it."""
        s = ctx.state
        for e, r in list(s.resolvers.items()):
            if not r.calls and not ctx.view.unread(e) and self.there(ctx, e):
                ctx.transfer(e, via=e)
                del s.resolvers[e]

    # ---- invocations --------------------------------------------------------------------------
    def ledger_call(self, s, k):
        with effects.reported():            # a ledger that cannot be used is also said in the Worker's health report
            return effects.Call(self, s, k.job, self.class_of(s), k.made or list(runtime.current_commit()), call_id=k.call_id)

    def reserve(self, s, call) -> bool:
        """The ledger decides: it reserves a call that may not be repeated once, or never."""
        with effects.reported():
            try:
                s.ledger_seq, s.ledger_id = max(s.ledger_seq, call.reserve()), call.ledger_id
                return True
            except effects.NeverAgain:
                return False

    def invoke_once(self, ctx: TransitionContext[T], k):
        s, now = ctx.state, list(runtime.current_commit())
        call = self.ledger_call(s, k)
        call.generation = runtime.committed_generation(*k.made)     # none, if a restore took the intent back
        runtime.activation_live()           # asked before the reservation too: without one, the ledger can say it never started
        if not self.reserve(s, call):       # the next activation was here first and has closed it
            call.unsettled(now)
            return P.uncertain(k.call_id)
        # The right may end between this line and the call's first byte: by its lease, a revoke or a restore.
        # This makes a late call unlikely. Only the other system could refuse it.
        runtime.activation_live()
        try:
            return call.run(lambda: self.invoke(s, k.job), now)
        except ActivationOver:              # the right ended: nothing can be committed. The next activation closes the intent
            raise
        except NotSent:                     # nothing reached the other system (README §3): refused, and nothing to settle
            call.told("done", now)
            return P.refused("unavailable")
        except Rejected as e:               # the other system did nothing
            call.told("done", now)
            return P.refused(e.kind)
        except Exception as e:              # it started (``Unknown``, or anything else): never repeated
            log.warning("%s: an invocation failed: %s: %s", self.type, type(e).__name__, str(e)[:300])
            log.debug("where", exc_info=True)
            call.told("uncertain", now)
            return P.uncertain(k.call_id)

    def invoke_again(self, ctx: TransitionContext[T], k) -> dict | None:
        """For the classes that may be repeated. ``None``: not any more (its idempotency key has expired).
        ``NotSent`` is served later; ``Rejected(kind)`` is ``refused(kind)``. What fails ``FAILURES`` times otherwise
        (``Unknown``, or any other exception, each time otherwise than for a while) is answered, for it would keep every
        later call waiting: a read, which changed nothing, ``refused(unavailable)``; a call that may have landed,
        ``uncertain`` (README §2: never ``refused`` after a possible effect)."""
        s, job, reserved = ctx.state, k.job, None
        read = self.class_of(s) == "read" or job.req["op"] in self.READS
        self.reachable(s, job)
        for attempt in range(1, runtime.FAILURES + 1):
            try:
                if read:
                    out = self.invoke(s, job)
                    return P.refused("unavailable") if P.is_answer(out) and P.outcome(out) == "uncertain" else out
                call = self.ledger_call(s, k)
                k.call_id = call.call_id
                if not self.reserve(s, call):
                    return None
                reserved = call
                return call.run(lambda: self.invoke(s, job), list(runtime.current_commit()))
            except (Transient, ActivationOver):
                raise                       # later, or on another Worker (``NotHere``): nothing is recorded
            except NotSent as e:
                raise Transient(f"not sent: {e}"[:300]) from e      # nothing reached it: later, nothing recorded
            except Rejected as e:
                if reserved is not None:
                    reserved.told("done", list(runtime.current_commit()))
                return P.refused(e.kind)
            except Exception as e:
                if runtime.transient(e):
                    raise Transient(f"{type(e).__name__}: {e}"[:300]) from e
                log.warning("%s: an invocation failed (%d of %d)", self.type, attempt, runtime.FAILURES,
                            exc_info=attempt == runtime.FAILURES)
                time.sleep(0.1 * attempt)
        if reserved is None:                # nothing was sent
            return P.refused("unavailable")
        reserved.told("uncertain", list(runtime.current_commit()))
        return P.uncertain(k.call_id)

    def recover(self, ctx: TransitionContext[T], k):
        """An intent this activation did not make. A local operation is simply done now; an invocation may
        have happened. Telling the ledger so also stops a Worker that has lost its right and not started."""
        if k.job.req["op"] in self.LOCAL:
            return self.settle(ctx, k, self.act_local(ctx, k.job))
        with effects.reported():
            self.ledger_call(ctx.state, k).unsettled(list(runtime.current_commit()))
        self.settle(ctx, k, P.uncertain(k.call_id))

    def closed(self, s, ends):
        super().closed(s, ends)
        s.resolvers = {e: r for e, r in s.resolvers.items() if e not in ends}
