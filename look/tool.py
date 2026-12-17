"""A Tool (SEL4): each call is recorded with its answer, so that asking again has no second effect.

``St`` as Formal's record: ``DONE`` is ``done(q, r)``. ``INTENT`` **and** ``UNCERTAIN`` are both ``intent(q)``: it
may have run and its effect is not known. Neither is ever removed, by a release or by a closed channel;
``UNCERTAIN`` only says that the caller has been told. It ends when someone with the right to it says what
happened (``record_resolution``): then it is settled, and goes like any other. At ``UNRESOLVED`` of them
the Tool takes no new one.

A result enters the record in one of two ways:

- ``read``, ``idempotent``, ``deduplicated``: invoked and recorded in one commit;
- ``nonrepeatable``: first the intent alone, committed; then the invocation, in the same activation; then the result.

Every effect but a read is also reserved in SEL's ledger before it starts (external-effects.md).

Who may say what happened is who holds the channel of the call. With ``resolver`` a holder gets a channel that
can do only that, for the calls and the rights it names: to keep it, or to give it to someone else."""
import enum
import logging

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state
from entelia_std import effects, runtime
from entelia_std import protocol as P

from entelia_std.keyed import Job, Service, ServiceState, mentioned


UNRESOLVED = 64
RESOLVERS = 256                             # live resolver channels; at the limit no new one is made
RIGHTS = {"check_effect": "check", "record_resolution": "settle"}
EFFECT_OPS = frozenset({*P.EFFECT_OPS, "resolver"})     # about an effect, not one


class St(enum.Enum):
    INTENT = "intent"
    DONE = "done"
    UNCERTAIN = "uncertain"


class Kept(State):
    job: Job
    st: St = St.INTENT
    out: dict | None = None
    call_id: str | None = None              # the ledger's name for it
    made: list = []                         # [right, commit] of the intent


class Resolver(State):                      # what the holder of the other end may do: this, and nothing else
    of: Endpoint                            # the channel the calls were made through
    by: Endpoint                            # and the one this was asked for through
    calls: list[str]                        # not settled yet
    rights: list[str]


class ToolState(ServiceState):
    format: int = 3
    work: list[Job] = []
    record: list[Kept] = []
    resolvers: dict[Endpoint, Resolver] = {}    # by our end
    low: dict[Endpoint, int] = {}           # the caller behind it sends no key below this again
    ledger_id: str = ""
    ledger_seq: int = 0


def asdict(job: Job) -> dict:               # as the ledger takes it
    return {"via": P.ref(job.via), "key": job.key, "req": job.req}


class ToolService(Service[ToolState], StandardExecutor[ToolState]):
    """A Tool gives ``OPS``, its one ``effect`` class and ``invoke``; ``LOCAL`` operations act on its own state."""
    effect = "nonrepeatable"                # a Tool that does not say is taken as the most demanding
    LOCAL: frozenset[str] = frozenset()
    HISTORY = ("links", "record", "low", "resolvers")
    # what it declares to the ledger (external-effects.md X1, C-a, C-g)
    client_wait_ms = effect_deadline_ms = dedup_ttl_ms = reconcile = gone = None
    retain_results = True

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if cls.effect != "read":
            cls.OPS, cls.LOCAL = cls.OPS | EFFECT_OPS, cls.LOCAL | EFFECT_OPS

    def invoke(self, s, req: dict) -> dict: raise NotImplementedError
    def local(self, ctx: TransitionContext[ToolState], job: Job) -> dict: raise NotImplementedError
    def reachable(self, s, req: dict) -> None: pass     # raises if this Worker cannot serve it
    def target(self, s, job: dict): return {"tool": self.type}
    def identified(self, req: dict) -> dict: return req
    def shown(self, req: dict): return self.identified(req)

    # ---- what arrives -------------------------------------------------------------------------
    def waiting(self, s):
        return [*s.answers, *s.work]

    def needs(self, s):
        return super().needs(s) | {j.via for j in s.work} | mentioned([j.req for j in s.work]) \
            | {k.job.via for k in s.record if k.st is not St.DONE}      # whoever may say what happened

    def asked(self, ctx: HandlerContext[ToolState], job):
        s = ctx.state
        if type(job.key) is int and job.key < s.low.get(job.via, 0):
            return self.answer_later(ctx, job, P.refused("released"))
        if (r := s.resolvers.get(job.via)) is not None and (why := self.beyond(r, job.req)):
            return self.answer_later(ctx, job, P.refused(why))
        if any((j.via, j.key) == (job.via, job.key) for j in s.work):
            return ctx.defer()
        s.work.append(job)

    @handle(P.Release)
    def on_release(self, ctx: HandlerContext[ToolState], m):
        s, via = ctx.state, ctx.via
        if not P.is_release(m):
            s.strays += 1
            return
        below = max(m.below, s.low.get(via, 0))
        if any(j.via == via and type(j.key) is int and j.key < below for j in s.work):
            return ctx.defer()              # one of them is still to be served
        s.low[via] = below
        s.record = [k for k in s.record if not (k.st is St.DONE and k.job.via == via
                                                and type(k.job.key) is int and k.job.key < below)]

    # ---- what it does -------------------------------------------------------------------------
    @state
    def serve(self, ctx: TransitionContext[ToolState]):
        s = ctx.state
        self.send_answers(ctx)
        for k in [k for k in s.record if k.st is St.INTENT]:
            self.recover(ctx, k)            # an earlier activation's: this one has made none yet
            ctx.commit()
        while s.work:
            self.serve_call(ctx, s.work.pop(0))
            ctx.commit()
        self.end_resolvers(ctx)
        self.release_keys(ctx)
        self.close_returned(ctx)

    def serve_call(self, ctx: TransitionContext[ToolState], job):
        s, local = ctx.state, job.req["op"] in self.LOCAL
        before = next((k for k in s.record if (k.job.via, k.job.key) == (job.via, job.key)), None)
        if before is not None:
            return self.reply(ctx, job, before.out if before.job == job else P.refused("conflict"))
        if self.effect == "nonrepeatable":
            return self.serve_once(ctx, job, local)
        k = Kept(job)
        s.record.append(k)
        out = self.act_local(ctx, job) if local else self.invoke_again(ctx, k)
        if out is None or P.outcome(out) == "uncertain":
            ctx.commit()                    # ``uncertain`` is said only of an intent already committed
            return self.recover(ctx, k) if out is None else self.settle(ctx, k, out)
        self.settle(ctx, k, out)

    def serve_once(self, ctx: TransitionContext[ToolState], job, local):
        s = ctx.state
        if not local:
            if sum(k.st is not St.DONE for k in s.record) >= UNRESOLVED:
                return self.reply(ctx, job, P.refused("unresolved_effects"))
            self.reachable(s, job.req)
            runtime.activation_live()       # the right is ending: no intent, and the next one serves it
        k = Kept(job, made=list(runtime.current_commit()))
        if not local:
            with effects.reported():        # a ledger that cannot be used: no intent, no answer
                call = self.ledger_call(s, k)
                call.unfenced()
            s.ledger_id, k.call_id = call.ledger_id, call.call_id
        s.record.append(k)
        ctx.commit()                        # from here on, it may have happened
        self.settle(ctx, k, self.act_local(ctx, job) if local else self.invoke_once(ctx, k))

    def settle(self, ctx: TransitionContext[ToolState], k, out):
        """The answer recorded is the answer sent."""
        k.out = self.bounded(out)
        k.st = St.UNCERTAIN if P.outcome(k.out) == "uncertain" else St.DONE
        self.reply(ctx, k.job, k.out)

    def act_local(self, ctx: TransitionContext[ToolState], job):
        if job.req["op"] == "resolver":
            return self.make_resolver(ctx, job)
        if job.req["op"] in P.EFFECT_OPS:
            r = ctx.state.resolvers.get(job.via)
            with effects.reported():        # the ledger knows the channel of the call; ``asked`` has checked this one
                out = effects.serve(self, ctx.state, {**asdict(job), **({"via": P.ref(r.of)} if r else {})})
            if job.req["op"] == "record_resolution" and P.outcome(out) == "ok":
                for r in ctx.state.resolvers.values():
                    r.calls = [c for c in r.calls if c != job.req["call_id"]]
                for k in ctx.state.record:
                    if k.call_id == job.req["call_id"] and k.st is St.UNCERTAIN:
                        said = job.req["resolution"]["disposition"]     # what the same call is answered from now on
                        k.st, k.out = St.DONE, P.ok({"resolved": said}) if said == "happened" else P.refused("resolved: " + said)
            return out
        return self.local(ctx, job)

    # ---- who may say what happened to an effect -----------------------------------------------
    def beyond(self, r: Resolver, req) -> str | None:
        """Why the holder of this resolver may not ask this. A call it was not given is as one that never was."""
        if req["op"] == "resolver":
            return None                     # ``make_resolver`` gives no more than ``r`` has
        if RIGHTS.get(req["op"]) not in r.rights:
            return "not_permitted"
        return None if req.get("call_id") in r.calls else "unknown_call"

    def make_resolver(self, ctx: TransitionContext[ToolState], job):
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

    def end_resolvers(self, ctx: TransitionContext[ToolState]):
        """One whose calls are all settled goes back to its holder, who closes it."""
        s = ctx.state
        for e, r in list(s.resolvers.items()):
            if not r.calls and not ctx.view.unread(e) and self.there(ctx, e):
                ctx.transfer(e, via=e)
                del s.resolvers[e]

    # ---- invocations --------------------------------------------------------------------------
    def ledger_call(self, s, k):
        return effects.Call(self, s, {**asdict(k.job), **({"call_id": k.call_id} if k.call_id else {})}, self.effect,
                            k.made or list(runtime.current_commit()))

    def reserve(self, s, call) -> bool:
        """The ledger decides: it reserves a call that may not be repeated once, or never."""
        with effects.reported():
            try:
                s.ledger_seq, s.ledger_id = max(s.ledger_seq, call.reserve()), call.ledger_id
                return True
            except effects.NeverAgain:
                return False

    def invoke_once(self, ctx: TransitionContext[ToolState], k):
        s, now = ctx.state, list(runtime.current_commit())
        call = self.ledger_call(s, k)
        call.generation = runtime.committed_generation(*k.made)     # none, if a restore took the intent back
        if not self.reserve(s, call):       # the next activation was here first and has closed it
            call.unsettled(now)
            return P.uncertain(k.call_id)
        # The right may end between this line and the call's first byte: by its lease, a revoke or a restore.
        # This makes a late call unlikely. Only the other system could refuse it.
        runtime.activation_live()
        try:
            return call.run(lambda: self.invoke(s, k.job.req), now)
        except Exception:                   # it started: never repeated
            logging.getLogger("entelia_std").warning("%s: an invocation failed", self.type, exc_info=True)
            call.told("uncertain", now)
            return P.uncertain(k.call_id)

    def invoke_again(self, ctx: TransitionContext[ToolState], k) -> dict | None:
        """For the classes that may be repeated. ``None``: not any more (its idempotency key has expired)."""
        s, job, now = ctx.state, k.job, list(runtime.current_commit())
        self.reachable(s, job.req)
        name, call = [self.type, P.ref(job.via), job.key], None
        try:
            if self.effect == "read":
                out = self.invoke(s, job.req)
            else:
                call = self.ledger_call(s, k)
                k.call_id = call.call_id
                if not self.reserve(s, call):
                    return None
                out = call.run(lambda: self.invoke(s, job.req), now)
        except runtime.NotHere:
            raise                           # another Worker serves it
        except Exception as e:
            if runtime.transient(e):
                runtime.wait_transient(name, e)
                raise
            if runtime.failed_again(name, e):
                raise
            out = P.refused("program_error")
            if call is not None:
                call.told("done", now)
        runtime.succeeded(name)
        return out

    def recover(self, ctx: TransitionContext[ToolState], k):
        """An intent this activation did not make. A local operation is simply done now; an invocation may
        have happened. Telling the ledger so also stops a Worker that has lost its right and not started."""
        if k.job.req["op"] in self.LOCAL:
            return self.settle(ctx, k, self.act_local(ctx, k.job))
        with effects.reported():
            self.ledger_call(ctx.state, k).unsettled(list(runtime.current_commit()))
        self.settle(ctx, k, P.uncertain(k.call_id))

    def closed(self, s, ends):
        super().closed(s, ends)
        s.record = [k for k in s.record if k.job.via not in ends or k.st is not St.DONE]
        s.low = {e: b for e, b in s.low.items() if e not in ends}
        s.resolvers = {e: r for e, r in s.resolvers.items() if e not in ends}
