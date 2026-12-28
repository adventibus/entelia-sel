"""What a service has answered, kept so that asking again has no second effect (SEL4, T0–T3).

``St`` is Formal's record: ``DONE`` is ``done(q, r)``. ``INTENT`` **and** ``UNCERTAIN`` are both ``intent(q)``:
begun, and how it ended is not known. Neither is removed by a release or by a closed channel; ``UNCERTAIN``
only says that the caller has been told. A resolution (``tool.ToolService``, ``record_resolution``) makes an
``UNCERTAIN`` entry ``DONE``, answered with it, and then it goes like any other."""

from __future__ import annotations

import enum
from typing import Any, Generic, TypeVar

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, TransitionContext, handle
from entelia.standard import State

from . import bounds
from . import protocol as P
from .jcs import sha256
from .keyed import Job, Service, ServiceState, mentioned


class St(enum.Enum):
    INTENT = "intent"
    UNCERTAIN = "uncertain"
    DONE = "done"


class Kept(State):
    job: Job
    st: St = St.INTENT
    out: dict | None = None                 # what was answered
    call_id: str | None = None              # an external call's name in the effect ledger
    made: list = []                         # the commit of its intent: [right, number in it]
    given: dict = {}                        # what it is done with, besides the request (``ToolService.prepare``)
    target: Any = None                      # its call's identity: the target (never a secret) and the digest of the
    req_digest: str | None = None           # request as identified (X1), from which an operator's recovery rebuilds its row

    def named(self, call: Any) -> None:
        """Its call in the effect ledger (``effects.Call``), with what of its identity the job does not say: kept with the
        intent, so a ledger recovered without this call's row makes it again under the same ``call_id``."""
        self.call_id, self.target, self.req_digest = call.call_id, call.identity["target"], sha256(call.identity["req"])


class RecordState(ServiceState):
    omit_defaults = (*ServiceState.omit_defaults, "work", "record", "low")
    work: list[Job] = []
    record: list[Kept] = []
    low: dict[Endpoint, int] = {}           # the caller behind it sends no key below this again


R = TypeVar("R", bound=RecordState)


class Recorded(Service[R], Generic[R]):
    """The calls it reads go to ``work``. Whoever serves one asks ``repeated`` first, and ends with ``settle``."""
    HISTORY: tuple[str, ...] = ("links", "record", "low")
    LIMIT = staticmethod(bounds.state)      # each call is answered in a commit of its own

    def waiting(self, s):
        return [*s.answers, *s.work]

    def full(self, s, req):
        return len(self.waiting(s)) >= 32 or self.taken(s, req) > self.LIMIT()

    def owed(self, s, req):
        return super().owed(s, req) + sum(self.room(k.job.req) for k in s.record if k.st is St.INTENT)

    def needs(self, s):
        return super().needs(s) | {j.via for j in s.work} | mentioned([j.req for j in s.work]) \
            | {k.job.via for k in s.record if k.st is St.INTENT or self.untold(s, k)}

    def undecided(self, s, job) -> bool:
        """Its intent is recorded and its answer not yet (tool.md H5): a copy waits until it is ``DONE`` or ``UNCERTAIN``,
        then gets the one answer recorded. ``serve`` settles such an intent before anything in ``work``."""
        return any(k.st is St.INTENT and (k.job.via, k.job.key) == (job.via, job.key) for k in s.record)

    def asked(self, ctx: HandlerContext[R], job):
        if type(job.key) is int and job.key < ctx.state.low.get(job.via, 0):
            return self.answer_later(ctx, job, P.refused("released"))
        ctx.state.work.append(job)

    @handle(P.Release)
    def on_release(self, ctx: HandlerContext[R], m):
        s, via = ctx.state, ctx.via
        assert via is not None  # a message came through an end
        if not P.is_release(m):
            s.strays += 1
            return
        below = max(m.below, s.low.get(via, 0))
        if any(isinstance(j, Job) and j.via == via and type(j.key) is int and j.key < below for j in self.waiting(s)):
            return ctx.defer()              # one of them is still to be served
        s.low[via] = below
        self.drop_released(s)

    def keep_what_came(self, ctx: TransitionContext[R]):
        """What was read goes in a commit of its own, unless it and the first answer surely fit in one."""
        s = ctx.state
        jobs = [*s.work, *(k.job for k in s.record if k.st is St.INTENT)]
        if jobs and bounds.size(s.to_value()) + max(self.room(j.req) + bounds.size(j.req) for j in jobs) > bounds.payload() // 8:
            ctx.commit()

    def drop_released(self, s: R):
        """The results below ``low`` (T0′) that have been told. Asked again where a result may have come, or been told,
        after the release."""
        s.record = [k for k in s.record if not (k.st is St.DONE and type(k.job.key) is int
                                                and k.job.key < s.low.get(k.job.via, 0) and not self.untold(s, k))]

    def untold(self, s: R, k: Kept) -> bool:
        return any(a.job == k.job for a in s.answers)

    def entry(self, s, job: Job) -> Kept | None:
        return next((k for k in s.record if (k.job.via, k.job.key) == (job.via, job.key)), None)

    def repeated(self, ctx: TransitionContext[R], job) -> bool:
        """A call recorded before is answered from the record; another request under its key is a conflict. A number
        written otherwise is another request here: a caller sends what it recorded (programs.md §5.1)."""
        k = self.entry(ctx.state, job)
        if k is not None:
            assert k.st is not St.INTENT, "a copy of a call whose answer is not decided waits (undecided)"
            self.reply(ctx, job, P.refused("conflict") if k.job != job else k.out)
        return k is not None

    def settle(self, ctx: TransitionContext[R], k: Kept, out: dict):
        """The answer recorded is the answer sent."""
        k.out, k.st = out, St.UNCERTAIN if P.outcome(out) == "uncertain" else St.DONE
        self.reply(ctx, k.job, out)

    def closed(self, s, ends):
        super().closed(s, ends)
        s.record = [k for k in s.record if k.job.via not in ends or k.st is not St.DONE]
        s.low = {e: b for e, b in s.low.items() if e not in ends}

    def quiet(self, ctx):
        s = ctx.state
        return super().quiet(ctx) and not s.work and all(k.st is not St.INTENT for k in s.record)
