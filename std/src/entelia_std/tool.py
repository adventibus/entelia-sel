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

The library has **no control state** (tool.md §II.1): ``ToolService`` gives functions a state calls by name (keyed
calls, correlation, the effect ledger, end checks, result forms, pure checks) and the envelope handlers, and no
``@state``, no selector, no rest, no retry loop, no ending. Each executor built on it owns its states. ``Tool`` is the
reference Tool executor (§II.4–§II.12): ``SERVE`` serves each call read, once, with its per-call steps in Formal SEL4's
order; ``RECOVER`` closes the intents a lost activation left; ``ADOPT`` takes the operator's ledger resolutions for
calls nobody can settle through the protocol any more, and keeps the ``std.wait`` that wakes it for the next look
(timing.md Pattern B). A waiting state rests with no hint."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any, ClassVar, TypeVar

from entelia.errors import ActivationOver, Transient
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state

from . import bounds, effects, runtime, timing
from . import protocol as P
from .jcs import sha256
from .keyed import Job
from .record import Kept, Recorded, RecordState, St
from .timing import WaitRec

CLASSES = ("read", "idempotent", "deduplicated", "nonrepeatable")       # least to most demanding
UNRESOLVED = 64                             # per calling end
RESOLVERS = 256                             # live resolver channels; at the limit no new one is made
RIGHTS = {"check_effect": "check", "record_resolution": "settle", "reconcile": "settle"}
EFFECT_OPS = frozenset({*P.EFFECT_OPS, "resolver", "reconcile", "unsettled"})     # about an effect, not one: the settlement contract
SHARED = frozenset({"describe"})            # every Tool's, of every class
PAGE = 64                                   # calls in one answer of ``unsettled``
UNSETTLED_BYTES = bounds.SMALL + PAGE * 512 # its answer: a call's name, key (128 characters at most), operation and time each
SERVE, RECOVER, ADOPT = "SERVE", "RECOVER", "ADOPT"     # the reference Tool's control states (tool.md §II.7)
ADOPT_MS = 60_000                           # between two lookups of the operator's resolutions: a policy default (README §8b)
MAX_WAITS = 2                               # tracked Waits (timing.md rule B5): a policy default
ADOPTION = "adopt"                          # the duty a Wait of adoption is for: its ``id`` is ``adopt:<n>``


class NotSent(Exception):
    """Nothing of the call reached the other system."""


class Rejected(Exception):
    """The other system answered that it did nothing: refused with ``kind`` and its typed ``detail`` (README §1)."""

    def __init__(self, kind: str, /, **detail: Any) -> None:
        super().__init__(f"{kind} {detail}" if detail else kind)
        self.kind, self.detail = kind, detail

    @property
    def refusal(self) -> dict:
        return P.refused(self.kind, **self.detail)


class Unknown(Exception):
    """Sent, and no usable answer came: it may have taken effect."""

log = logging.getLogger("entelia_std")


def unresolved(s: Any, via: Endpoint, counts: Callable[[Job], bool] = lambda job: True) -> int:
    """The unsettled calls made through ``via`` that ``counts`` (those that may have an effect, for the bound of tool.md
    §9; an effect-free call left uncertain does not count): one caller's unknown outcomes stop only its own."""
    return sum(k.st is not St.DONE and k.job.via == via and counts(k.job) for k in s.record)


def is_page(req: dict) -> bool:
    """``{limit?: 1..64, cursor?: str}`` (README §7)."""
    limit, cursor = req.get("limit", PAGE), req.get("cursor")
    return type(limit) is int and 1 <= limit <= PAGE and (cursor is None or isinstance(cursor, str) and cursor.isdigit() and len(cursor) <= 20)


class Resolver(State):                      # what the holder of the other end may do: this, and nothing else
    of: Endpoint                            # the channel the calls were made through
    by: Endpoint                            # and the one this was asked for through
    calls: list[str] | None                 # not settled yet; None: every unsettled call of any end, now and later (tool.md change 6)
    rights: list[str]


class ToolState(RecordState):
    omit_defaults = (*RecordState.omit_defaults, "resolvers", "ledger_id", "ledger_seq", "adopt_ms", "adopt_next", "waits",
                     "wait_seq", "last_spawn_ms", "max_waits")
    resolvers: dict[Endpoint, Resolver] = {}    # by our end
    ledger_id: str = ""                     # the effect ledger it is bound to, from its first effect on (X2)
    ledger_seq: int = 0                     # the highest reservation committed: a ledger that ends below it is a stale copy
    adopt_ms: int | None = ADOPT_MS         # between two lookups of the operator's resolutions; None: never adopted. Fixed at creation
    adopt_next: int = 0                     # the earliest time (ms, Worker clock) the ledger is read again for orphans
    waits: list[WaitRec] = []               # the tracked Waits it spawned; ``id`` names the duty (``<duty>:<n>``)
    wait_seq: int = 0                       # the last Wait's number
    last_spawn_ms: int = 0                  # when the last Wait was spawned (timing.md rule B3)
    max_waits: int = MAX_WAITS              # the bound of tracked Waits (rule B5); fixed at creation


T = TypeVar("T", bound=ToolState)


def stricter(*classes: str) -> str:
    return max(classes, key=CLASSES.index)


class ToolService(Recorded[T], StandardExecutor[T]):
    """The library (tool.md §II.1–§II.3): functions over a ``ToolState`` and the envelope handlers; no control state."""
    effect: ClassVar[str] = "nonrepeatable"         # a Tool that does not say is taken as the most demanding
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
        if cls.__dict__.get("BASE"):        # a base with states of its own (``Tool``): its subclasses declare the operations
            return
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
        return super().check(before, after) and (after.adopt_ms is None or type(after.adopt_ms) is int and after.adopt_ms > 0) \
            and type(after.max_waits) is int and after.max_waits >= 1 \
            and (before is None or (before.adopt_ms, before.max_waits) == (after.adopt_ms, after.max_waits))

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
        return self.affects(s, job) and unresolved(s, job.via, lambda j: self.affects(s, j)) >= UNRESOLVED

    # ---- what arrives -------------------------------------------------------------------------
    def needs(self, s):
        return super().needs(s) | {k.job.via for k in s.record if k.st is St.UNCERTAIN}     # whoever may say what happened

    def asked(self, ctx: HandlerContext[T], job):
        r = ctx.state.resolvers.get(job.via)
        if r is not None and (why := self.beyond(ctx.state, r, job.req)):
            return self.answer_later(ctx, job, P.refused(why))
        super().asked(ctx, job)

    @handle(P.Woke)
    def woke(self, ctx: HandlerContext[T], m):
        """H16: a tracked Wait's ``woke`` drops its ``WaitRec`` and marks nothing done: the state that owns the duty
        re-checks its due (timing.md rule B4). One that matches no tracked Wait is a stray."""
        s = ctx.state
        w = next((w for w in s.waits if w.ep == ctx.via and w.id == m.id), None) if P.is_woke(m) else None
        if w is None:
            s.strays += 1
            return
        s.waits.remove(w)

    # ---- what a state reads: pure lookups ------------------------------------------------------------------

    def lost_intents(self, s) -> list[Kept]:
        """The intents a lost activation left (a state makes and settles each within one activation), oldest first."""
        return [k for k in s.record if k.st is St.INTENT]

    def live_calls(self, ctx: TransitionContext[T]) -> set[str] | None:
        """The calls a live resolver names; None: one names every call."""
        s, live = ctx.state, set()
        for e, r in s.resolvers.items():
            if self.there(ctx, e):
                if r.calls is None:
                    return None
                live |= set(r.calls)
        return live

    def orphans(self, ctx: TransitionContext[T]) -> list[Kept]:
        """The unsettled calls nobody can settle through the protocol any more: their calling end and every resolver
        of them gone."""
        s, live = ctx.state, self.live_calls(ctx)
        if live is None:
            return []
        return [k for k in s.record if k.st is St.UNCERTAIN and k.call_id and k.call_id not in live
                and not self.there(ctx, k.job.via)]

    def adoption_due(self, ctx: TransitionContext[T]) -> int | None:
        """When the ledger is to be read for orphans: ``adopt_next`` while orphans exist and ``adopt_ms`` is set."""
        s = ctx.state
        return s.adopt_next if s.adopt_ms is not None and self.orphans(ctx) else None

    def adopt_due(self, ctx: TransitionContext[T], now: int) -> bool:
        """Orphans exist, ``adopt_ms`` is set, and ``now ≥ adopt_next``."""
        due = self.adoption_due(ctx)
        return due is not None and now >= due

    def adopt_wanted(self, ctx: TransitionContext[T]) -> bool:
        """An ``ADOPT`` state's entry condition (tool.md §II.8): the ledger is due to be read for orphans, or the
        adoption's Wait is to be spawned or given back."""
        now = timing.clock()
        return self.adopt_due(ctx, now) or self.adopt_plan(ctx, now) != timing.NOTHING

    def waits_of(self, s, duty: str) -> list[WaitRec]:
        """The tracked Waits of one duty."""
        return [w for w in s.waits if isinstance(w.id, str) and w.id.startswith(duty + ":")]

    def wait_plan(self, ctx: TransitionContext[T], duty: str, dues: list[int | None], now: int) -> timing.Plan:
        """``timing.wait_plan`` for one duty: its dues against its own tracked Waits, every tracked Wait counted against
        ``max_waits`` (tool.md §II.2.7, "Waits of several duties"). Pure."""
        s, mine = ctx.state, self.waits_of(ctx.state, duty)
        return timing.wait_plan(dues, mine, max(1, s.max_waits - (len(s.waits) - len(mine))), s.last_spawn_ms, now,
                                timing.slice_ms())

    def adopt_plan(self, ctx: TransitionContext[T], now: int) -> timing.Plan:
        """The Wait of adoption to spawn and those to give back (``wait_plan`` over the adoption due; none once no orphan
        is left). Pure."""
        return self.wait_plan(ctx, ADOPTION, [self.adoption_due(ctx)], now)

    # ---- the records of Waits: state changes (the calling state spawns, gives back and moves) -----------------------

    def next_wait_id(self, s, duty: str) -> str:
        s.wait_seq += 1
        return f"{duty}:{s.wait_seq}"

    def track(self, s, id_: str, ep: Endpoint, until_ms: int, now: int) -> None:
        """The Wait just spawned, in the commit that spawns it (timing.md rule B2)."""
        s.waits.append(WaitRec(id_, ep, until_ms))
        s.last_spawn_ms = now

    def untrack(self, s, w: WaitRec) -> None:
        """The Wait whose end the calling state has given back (or that came back with its ``woke``)."""
        s.waits = [x for x in s.waits if x != w]

    def retime(self, ctx: TransitionContext[T], w: WaitRec, until_ms: int) -> None:
        """A tracked Wait moved earlier (timing.md rule B3): ``earlier {until_ms}`` sent to it and its record changed,
        in one commit of the calling state. Called only by the state that owns the duty."""
        ctx.send(w.ep, P.Earlier(until_ms))
        ctx.state.waits = timing.retimed(ctx.state.waits, w, until_ms)

    # ---- reading the ledger --------------------------------------------------------------------------------

    def adopt_found(self, ctx: TransitionContext[T]) -> None:
        """Reads the ledger row of each orphan and adopts each one resolved (no ledger write). ``NotHere`` when the
        ledger cannot be used: nothing changed."""
        s = ctx.state
        with effects.reported():
            held = effects.ledger()
            for k in self.orphans(ctx):
                assert k.call_id is not None    # an orphan has a call in the ledger
                row = held.row(k.call_id)
                if row is not None and row["resolution"] is not None:
                    self.adopt(s, k.call_id, row["resolution"])

    # ---- upkeep (README §8a): in every state, starting no request ---------------------------------------------

    def upkeep(self, ctx: TransitionContext[T]):
        """README §8a's five jobs and no others: answers owed, released keys, settled resolvers, channels given back,
        released records. It decides nothing new, never starts a call, and never reads a backend or the ledger."""
        s = ctx.state
        asked = s.next_key
        self.send_answers(ctx)
        self.release_keys(ctx)
        self.end_resolvers(ctx)
        self.close_returned(ctx)
        self.drop_released(s)
        assert s.next_key == asked, "the shared bookkeeping starts no request"

    def next_call(self, s) -> Job | None:
        """``LOCAL`` calls first (a settlement call never waits behind an invocation whose backend this Worker cannot
        reach), then the oldest. Only while the ledger cannot be used do ``READS``, which do not need it, pass the calls
        that wait for it."""
        if not s.work:
            return None
        local = next((j for j in s.work if j.req["op"] in self.LOCAL), None)
        if local is not None:
            return local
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
            s.ledger_id, k.given = call.ledger_id, self.prepare(s, job)
            k.named(call)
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
        if op == "unsettled":
            return self.list_unsettled(s, r.of if r else job.via, r, job.req)
        if op in EFFECT_OPS:
            with effects.reported():            # the ledger knows the channel of the call; ``asked`` has checked this one
                out, kept = effects.serve(self, s, Job(self.made_through(s, r, job), job.key, job.req))
            if kept is not None:            # written to the ledger before this commit, which holds the state and the answer
                self.adopt(s, job.req["call_id"], kept)
            return out
        return self.local(ctx, job)

    def made_through(self, s, r: Resolver | None, job: Job) -> Endpoint:
        """The end the call a settlement request names was made through: the asking end, or, through a resolver, that
        call's own (a resolver over every call names calls of any end)."""
        if r is None:
            return job.via
        k = next((k for k in s.record if k.call_id and k.call_id == job.req.get("call_id")), None)
        return k.job.via if k is not None else r.of

    def adopt(self, s, call_id: str, resolution: dict):
        """The ledger's resolution of ``call_id``: the call is settled, and named by no resolver any more (one over every
        call is left as it is)."""
        for r in s.resolvers.values():
            if r.calls is not None:
                r.calls = [c for c in r.calls if c != call_id]
        for k in s.record:
            if k.call_id == call_id and k.st is St.UNCERTAIN:
                self.resolved(k, resolution)

    def resolved(self, k: Kept, resolution: dict):
        """What the same call is answered from now on."""
        said = resolution["disposition"]
        k.st = St.DONE
        k.out = P.ok({"resolved": "happened"}) if said == "happened" else \
            P.ok({"resolved": "superseded", "by": resolution.get("superseded_by")}) if said == "superseded" else P.refused("resolved", disposition=said)

    def list_unsettled(self, s, of: Endpoint, r: Resolver | None, req: dict) -> dict:
        """The unsettled calls of the end ``of`` (through a resolver: those it names; through one over every call, every
        end's), oldest first by their reservation in the ledger, from after ``cursor``; ``next`` if and only if more are
        left. A cursor is a reservation's number: valid as long as the ledger is, and a call settled meanwhile is simply
        not listed again."""
        if not is_page(req):
            return P.refused("bad_request")
        limit, after = req.get("limit", PAGE), int(req.get("cursor") or 0)
        held = effects.ledger()
        with effects.reported():
            held.usable(s.ledger_id, s.ledger_seq, fenced=False)
            found = []
            for k in s.record:
                if k.st is not St.DONE and k.call_id and (k.job.via == of if r is None else r.calls is None or k.call_id in r.calls):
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
        return {"effects": effects_, "ops": {op: {"revision": self.revision(s, op)} for op in own}, "timed": {"adopt_ms": s.adopt_ms},
                "sizes": self.sizes()}

    def sizes(self) -> dict:
        """``describe.sizes`` (tool.md §4.3): no request up to ``request_bytes`` is ``too_large`` (``Service.on_call``
        keeps the room of its answer beside it), and no answer is larger than ``result_bytes``. Fixed limits of one
        message; running out of room at run time leaves a call unread (``full``)."""
        rooms = [self.answer_room({"op": op}) for op in sorted(self.OPS)]
        return {"request_bytes": min(bounds.message(), self.LIMIT() * 2 // 3) - bounds.SMALL - max(rooms),
                "result_bytes": max(rooms)}

    # ---- who may say what happened to an effect -----------------------------------------------
    def beyond(self, s, r: Resolver, req) -> str | None:
        """Why the holder of this resolver may not ask this. A call it was not given is as one that never was; one over
        every call passes any call that is not settled."""
        if req["op"] in ("resolver", "unsettled"):
            return None                     # ``make_resolver`` gives no more than ``r`` has; ``unsettled`` lists only its calls
        if RIGHTS.get(req["op"]) not in r.rights:
            return "not_permitted"
        given = {k.call_id for k in s.record if k.st is not St.DONE and k.call_id} if r.calls is None else r.calls
        return None if req.get("call_id") in given else "unknown_call"

    def make_resolver(self, ctx: TransitionContext[T], job):
        """A new channel for some of the calls of the one asked through, and some of its rights. The channel,
        what it may do and the answer that gives it are one commit."""
        s, calls, rights = ctx.state, job.req.get("calls"), job.req.get("rights")
        if not all(isinstance(x, list) and x and all(isinstance(y, str) for y in x) and len(set(x)) == len(x) for x in (calls, rights)) \
                or not {*rights} <= {*RIGHTS.values()}:
            return P.refused("bad_request")
        r = s.resolvers.get(job.via)
        of = r.of if r else job.via
        if r is not None and r.calls is None:   # one over every call: any unsettled call of any end
            given = {k.call_id for k in s.record if k.st is St.UNCERTAIN and k.call_id}
            of = next(k.job.via for k in s.record if k.call_id == calls[0]) if {*calls} <= given else of
        else:
            given = {*r.calls} if r else {k.call_id for k in s.record if k.job.via == of and k.st is St.UNCERTAIN}
        if not {*calls} <= given:
            return P.refused("unknown_call")
        if r and not {*rights} <= {*r.rights}:
            return P.refused("not_permitted")
        if any(o.by == job.via and (o.calls is None or {*calls} <= {*o.calls}) and {*rights} <= {*o.rights} for o in s.resolvers.values()):
            return P.refused("already_given")
        if len(s.resolvers) >= RESOLVERS:
            return P.refused("too_many_resolvers")
        mine = ctx.duplicate(job.via)
        s.resolvers[mine] = Resolver(of, job.via, calls, rights)
        return P.ok({"ep": P.ref(mine.dual)})

    def end_resolvers(self, ctx: TransitionContext[T]):
        """One whose calls are all settled goes back to its holder, who closes it (one over every call never does)."""
        s = ctx.state
        for e, r in list(s.resolvers.items()):
            if r.calls is not None and not r.calls and not ctx.view.unread(e) and self.there(ctx, e):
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
        call.generation = runtime.committed_generation(*runtime.own_commit(k.made))     # a restore since: ActivationOver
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
            return e.refusal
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
                k.named(call)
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
                return e.refusal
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


S_ = TypeVar("S_", bound="ToolSteps")


class ToolSteps(ToolState):
    """The reference Tool's state: ``ToolState`` and its control state (tool.md §II.7). A subclass sets the format."""
    omit_defaults = (*ToolState.omit_defaults, "step")
    step: str = SERVE                       # SERVE, RECOVER (only while an intent exists), ADOPT


class Tool(ToolService[S_]):
    """The reference Tool executor (tool.md §II.4–§II.12): ``ToolService`` with three states of its own. A subclass with
    ``OPS`` and ``invoke`` is a working Tool. Its one timed duty is adoption, woken by a Wait ``ADOPT`` keeps."""
    BASE = True
    control_field = "step"

    @state(SERVE)
    def serving(self, ctx: TransitionContext[S_]):
        """Serve each call in ``work``, one commit per call (§II.3.1).
        Waits for: calls (H8), answers owed, a Wait's ``woke``. Sends: each call's reply; a resolver end with its ``ok``.
        Next: ``RECOVER`` when a lost activation left an intent; what ``select`` names; else rests with no hint."""
        s = ctx.state
        if self.lost_intents(s):            # (a) no activation of SERVE leaves one committed: a lost Worker's
            return ctx.enter(RECOVER)
        self.upkeep(ctx)                    # (b)
        self.keep_what_came(ctx)
        while (job := self.next_call(s)) is not None:      # (c) one commit per call
            s.work.remove(job)
            self.serve_call(ctx, job)
            ctx.commit()
        self.upkeep(ctx)                    # (d)
        if (then := self.select(ctx)) is not None:
            return ctx.enter(then)

    def select(self, ctx: TransitionContext[S_]) -> str | None:
        """``ADOPT`` when the ledger is due to be read for orphans, or when the adoption's Wait is to be spawned or given
        back; else None. A pure lookup."""
        return ADOPT if self.adopt_wanted(ctx) else None

    @state(RECOVER)
    def recovering(self, ctx: TransitionContext[S_]):
        """Answer ``uncertain`` once for each intent a lost activation left (§II.3.1, recovery).
        Waits for: nothing. Sends: ``uncertain {call_id}`` per intent (a local operation's answer). Next: ``SERVE``."""
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        lost = self.lost_intents(ctx.state)
        for k in lost:                      # one commit per intent; the last holds the step
            self.recover(ctx, k)
            if k is not lost[-1]:
                ctx.commit()
        ctx.enter(SERVE)

    @state(ADOPT)
    def adopting(self, ctx: TransitionContext[S_]):
        """Adopt the operator's ledger resolutions for orphans, and keep the Wait for the next look (timing.md
        Pattern B). Waits for: ``adopt_next``. Sends: nothing to a caller (nobody is there to be told); spawns a
        ``std.wait``, or gives a tracked one's end back. Next: ``SERVE``."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        if self.adopt_due(ctx, now):        # an unusable ledger: NotHere, nothing committed; another activation looks
            self.adopt_found(ctx)
            s.adopt_next = now + s.adopt_ms
        until, back, earlier = self.adopt_plan(ctx, now)
        for w in back:                      # cancelled: its end back (one already back with its ``woke`` is only dropped)
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            self.untrack(s, w)
        if until is not None:
            wid = self.next_wait_id(s, ADOPTION)
            self.track(s, wid, ctx.spawn("std.wait", timing.wait_init(until, wid)), until, now)
        if earlier is not None:             # B3: the newest tracked Wait moved to an earlier due, no new Wait
            self.retime(ctx, *earlier)
        ctx.enter(SERVE)
