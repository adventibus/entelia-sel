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
can do only that, for the calls and the rights it names: to keep it, or to give it to someone else."""

from __future__ import annotations

import logging
import time
from typing import Any, ClassVar, TypeVar

from entelia.errors import ActivationOver, Transient
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, state

from . import bounds, effects, runtime
from . import protocol as P
from .keyed import Job
from .record import Kept, Recorded, RecordState, St

CLASSES = ("read", "idempotent", "deduplicated", "nonrepeatable")       # least to most demanding
UNRESOLVED = 64                             # per calling end
RESOLVERS = 256                             # live resolver channels; at the limit no new one is made
RIGHTS = {"check_effect": "check", "record_resolution": "settle"}
EFFECT_OPS = frozenset({*P.EFFECT_OPS, "resolver"})     # about an effect, not one

log = logging.getLogger("entelia_std")


def unresolved(s: Any, via: Endpoint) -> int:
    """The unsettled effects of the calls made through ``via``: one caller's unknown outcomes stop only its own."""
    return sum(k.st is not St.DONE and k.job.via == via for k in s.record)


class Resolver(State):                      # what the holder of the other end may do: this, and nothing else
    of: Endpoint                            # the channel the calls were made through
    by: Endpoint                            # and the one this was asked for through
    calls: list[str]                        # not settled yet
    rights: list[str]


class ToolState(RecordState):
    omit_defaults = (*RecordState.omit_defaults, "resolvers", "ledger_id", "ledger_seq")
    resolvers: dict[Endpoint, Resolver] = {}    # by our end
    ledger_id: str = ""                     # the effect ledger it is bound to, from its first effect on (X2)
    ledger_seq: int = 0                     # the highest reservation committed: a ledger that ends below it is a stale copy


T = TypeVar("T", bound=ToolState)


def stricter(*classes: str) -> str:
    return max(classes, key=CLASSES.index)


class ToolService(Recorded[T], StandardExecutor[T]):
    effect: ClassVar[str] = "nonrepeatable"         # a Tool that does not say is taken as the most demanding
    LOCAL: frozenset[str] = frozenset()
    READS: frozenset[str] = frozenset()
    HISTORY: tuple[str, ...] = (*Recorded.HISTORY, "resolvers")

    # What it declares of its effects (external-effects.md X1, C-a, C-g): a value, or a method of the state.
    # None: the backend guarantees nothing, and nothing is assumed.
    client_wait_ms: Any = None              # how long this Worker waits for an answer: evidence of nothing
    effect_deadline_ms: Any = None          # after it the **backend** guarantees that the operation can complete no more
    dedup_ttl_ms: Any = None                # how long the **backend** knows an idempotency key (``deduplicated``)
    retain_results: Any = True              # False: the ledger keeps digests of results, never bodies
    reconcile: Any = None                   # ``(state, call_id, row)`` → happened | not_happened | unknown, where the service can say
    gone: Any = None                        # ``(state, row)`` → whether all that the call ran on this host is proven ended; None: no telling

    def __init_subclass__(cls, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if cls.effect not in CLASSES or not cls.LOCAL | cls.READS <= cls.OPS or cls.LOCAL & cls.READS:
            raise TypeError(f"{cls.__name__}: effect is one of {CLASSES}; LOCAL and READS are parts of OPS, with nothing in common")
        if cls.effect == "nonrepeatable" and cls.READS:
            raise TypeError(f"{cls.__name__}: every result of a nonrepeatable Tool comes from an intent (T2): it has no READS")
        if cls.effect != "read":
            cls.OPS, cls.LOCAL = cls.OPS | EFFECT_OPS, cls.LOCAL | EFFECT_OPS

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

    def answer_bytes(self, req: dict) -> int:
        """The most its answer to ``req`` takes."""
        return bounds.RESOLUTION if req["op"] in EFFECT_OPS else bounds.result()

    def room(self, req: dict) -> int:
        return bounds.SMALL + self.answer_bytes(req)

    # ---- what arrives -------------------------------------------------------------------------
    def needs(self, s):
        return super().needs(s) | {k.job.via for k in s.record if k.st is St.UNCERTAIN}     # whoever may say what happened

    def asked(self, ctx: HandlerContext[T], job):
        r = ctx.state.resolvers.get(job.via)
        if r is not None and (why := self.beyond(r, job.req)):
            return self.answer_later(ctx, job, P.refused(why))
        super().asked(ctx, job)

    # ---- what it does -------------------------------------------------------------------------
    @state
    def serve(self, ctx: TransitionContext[T]):
        s = ctx.state
        self.send_answers(ctx)
        self.keep_what_came(ctx)
        for k in [k for k in s.record if k.st is St.INTENT]:
            self.recover(ctx, k)            # an earlier activation's: this one has made none yet
            ctx.commit()
        while s.work:
            job = self.next_call(s)
            s.work.remove(job)
            self.serve_call(ctx, job)
            ctx.commit()
        self.told_by_the_operator(ctx)
        self.drop_released(s)
        self.end_resolvers(ctx)
        self.release_keys(ctx)
        self.close_returned(ctx)

    def next_call(self, s) -> Job:
        """The oldest. Only while the ledger cannot be used do ``READS``, which do not need it, pass the calls that wait for it."""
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
            why = self.unfit(s, job) or ("unresolved_effects" if unresolved(s, job.via) >= UNRESOLVED else None)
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
        super().settle(ctx, k, bounds.fit(out, self.answer_bytes(k.job.req), ran=self.class_of(ctx.state) != "read"))

    def act_local(self, ctx: TransitionContext[T], job):
        if job.req["op"] in EFFECT_OPS and self.class_of(ctx.state) == "read":
            return P.refused("unknown_call")        # it has no effects, and perhaps no ledger
        if job.req["op"] == "resolver":
            return self.make_resolver(ctx, job)
        if job.req["op"] in P.EFFECT_OPS:
            r = ctx.state.resolvers.get(job.via)
            with effects.reported():        # the ledger knows the channel of the call; ``asked`` has checked this one
                out = effects.serve(self, ctx.state, Job(r.of, job.key, job.req) if r else job)
            if job.req["op"] == "record_resolution" and P.outcome(out) == "ok":
                for r in ctx.state.resolvers.values():
                    r.calls = [c for c in r.calls if c != job.req["call_id"]]
                for k in ctx.state.record:
                    if k.call_id == job.req["call_id"] and k.st is St.UNCERTAIN:
                        self.resolved(k, job.req["resolution"]["disposition"])
            return out
        return self.local(ctx, job)

    def resolved(self, k: Kept, said: str):
        """What the same call is answered from now on."""
        k.st, k.out = St.DONE, P.ok({"resolved": said}) if said == "happened" else P.refused("resolved: " + said)

    def told_by_the_operator(self, ctx: TransitionContext[T]):
        """An effect whose caller is gone can be settled only in the ledger, by an operator: it is looked up here."""
        for k in [k for k in ctx.state.record if k.st is St.UNCERTAIN and k.call_id and not self.there(ctx, k.job.via)]:
            assert k.call_id is not None    # kept by the filter above
            try:
                row = effects.ledger().row(k.call_id)
            except effects.Unusable:
                return
            if row is not None and row["resolution"] is not None:
                self.resolved(k, row["resolution"]["disposition"])

    # ---- who may say what happened to an effect -----------------------------------------------
    def beyond(self, r: Resolver, req) -> str | None:
        """Why the holder of this resolver may not ask this. A call it was not given is as one that never was."""
        if req["op"] == "resolver":
            return None                     # ``make_resolver`` gives no more than ``r`` has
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
        except Exception as e:              # it started: never repeated
            log.warning("%s: an invocation failed: %s: %s", self.type, type(e).__name__, str(e)[:300])
            log.debug("where", exc_info=True)
            call.told("uncertain", now)
            return P.uncertain(k.call_id)

    def invoke_again(self, ctx: TransitionContext[T], k) -> dict | None:
        """For the classes that may be repeated. ``None``: not any more (its idempotency key has expired).
        What fails ``FAILURES`` times, each time otherwise than for a while, is the request's fault or the
        package's, and is answered: it would keep every later call waiting. An idempotent call may be made again by anybody.
        Not so a deduplicated one, for another call has another key: what became of it nobody knows."""
        s, job, reserved = ctx.state, k.job, None
        self.reachable(s, job)
        for attempt in range(1, runtime.FAILURES + 1):
            try:
                if self.class_of(s) == "read" or job.req["op"] in self.READS:
                    return self.invoke(s, job)
                call = self.ledger_call(s, k)
                k.call_id = call.call_id
                if not self.reserve(s, call):
                    return None
                reserved = call
                return call.run(lambda: self.invoke(s, job), list(runtime.current_commit()))
            except (Transient, ActivationOver):
                raise                       # later, or on another Worker (``NotHere``): nothing is recorded
            except Exception as e:
                if runtime.transient(e):
                    raise Transient(f"{type(e).__name__}: {e}"[:300]) from e
                log.warning("%s: an invocation failed (%d of %d)", self.type, attempt, runtime.FAILURES,
                            exc_info=attempt == runtime.FAILURES)
                time.sleep(0.1 * attempt)
        unknown = reserved is not None and self.class_of(s) == "deduplicated"
        if reserved is not None:
            reserved.told("uncertain" if unknown else "done", list(runtime.current_commit()))
        return P.uncertain(k.call_id) if unknown else P.refused("program_error")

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
