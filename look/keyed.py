"""Keyed calls between executors (SEL3): ordinary records and shared handlers, no SDK feature.

Four independent parts, each usable alone: what we asked (``call``, ``on_reply``), what we owe
(``answer_later``, ``send_answers``), what a server may forget (``release_keys``), and the channels
that came back (``close_returned``). ``tend`` is the last three, for a program with no order of its own."""
import logging
from dataclasses import fields
from typing import ClassVar, Generic, TypeVar

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, State, TransitionContext, handle
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.fragments import well_formed


class Job(State):                           # a request read and not answered yet
    via: Endpoint
    key: int | str
    req: dict


class Answer(State):                        # decided where nothing can be sent: in a handler
    job: Job
    out: dict


class Pending(State):                       # a call of ours without an answer yet
    to: Endpoint
    req: dict
    purpose: str
    about: str


class Link(State):                          # what the server behind an endpoint may forget (SEL4 T0')
    low: int                                # keys below it are released
    next: int                               # past the last key sent
    owed: int = 0                           # bytes settled since the last release


class ServiceState(State):
    next_key: int = 0
    calls: dict[int, Pending] = {}
    links: dict[Endpoint, Link] = {}
    answers: list[Answer] = []
    strays: int = 0                         # invalid messages, and answers to nothing we asked


def mentioned(value) -> set:
    """Every endpoint a value names, at any depth, as an ``Endpoint`` or as a reference in a request."""
    if isinstance(value, Endpoint):
        return {value}
    if isinstance(value, State):
        return set().union(*(mentioned(getattr(value, f.name)) for f in fields(value)))
    if isinstance(value, dict):
        e = P.ep(value) if set(value) == {"chan", "sign"} else None
        return {e} if e else set().union(*(mentioned(x) for kv in value.items() for x in kv))
    if isinstance(value, (list, tuple, set)):
        return set().union(*map(mentioned, value))
    return set()


S = TypeVar("S", bound=ServiceState)


class Service(Generic[S]):
    """A program says what it serves (``OPS``), and what a request and an answer mean to it."""
    type: ClassVar[str]
    OPS: frozenset[str] = frozenset()
    HISTORY: tuple[str, ...] = ("links",)                    # fields that never make a returned channel needed (``needs``)

    def asked(self, ctx: HandlerContext[S], job: Job): raise NotImplementedError
    def answered(self, ctx: HandlerContext[S], key: int, call: Pending, out: dict): raise NotImplementedError

    def waiting(self, s) -> list:           # what it has read and not answered yet
        return s.answers

    def full(self, s) -> bool:              # then it reads no request: the sender waits, nothing is lost
        w = self.waiting(s)
        return len(w) >= 32 or bounds.size([x.to_value() for x in w]) > bounds.message()

    # ---- what arrives -------------------------------------------------------------------------
    @handle(P.Call)
    def on_call(self, ctx: HandlerContext[S], m):
        if not P.is_call(m):
            ctx.state.strays += 1
            return
        job, mine = Job(ctx.via, m.key, m.req), ctx.state.calls.get(m.key)
        if ctx.owns(ctx.via.dual):          # both ends are ours: nobody waits for the answer
            if mine is not None and (mine.to, mine.req) == (ctx.via.dual, m.req):
                self.settled(ctx, m.key, P.refused("returned"))     # our own call, that nobody has read
        elif bounds.size(m.req) > bounds.message() // 2:
            self.answer_later(ctx, job, P.refused("too_large"))
        elif m.req["op"] not in self.OPS:
            self.answer_later(ctx, job, P.refused("unknown_op"))
        elif self.full(ctx.state):
            ctx.defer()
        else:
            self.asked(ctx, job)

    @handle(P.Reply)
    def on_reply(self, ctx: HandlerContext[S], m):
        s = ctx.state
        call = s.calls.get(m.key) if P.is_reply(m) else None
        if call is None or call.to != ctx.via or call.req != m.req:
            s.strays += not ctx.owns(ctx.via.dual)
            return
        self.settled(ctx, m.key, m.out)

    def settled(self, ctx: HandlerContext[S], key, out):
        s = ctx.state
        call = s.calls.pop(key)
        s.links[call.to].owed += bounds.size(call.req) + bounds.size(out)
        self.answered(ctx, key, call, out)

    @handle(P.Release)
    def on_release(self, ctx: HandlerContext[S], m):
        pass                                # for a server that keeps a record

    @handle()
    def on_other(self, ctx: HandlerContext[S], m):
        if well_formed(m.payload):
            return ctx.defer()              # known, but not for this program: kept
        ctx.state.strays += 1

    # ---- calls --------------------------------------------------------------------------------
    def call(self, ctx: TransitionContext[S], to, req, purpose, about="") -> int:
        s = ctx.state
        key, s.next_key = s.next_key, s.next_key + 1
        s.calls[key] = Pending(to, req, purpose, about)
        s.links.setdefault(to, Link(0, 0)).next = key + 1
        ctx.send(to, P.Call(key, req))
        return key

    def release_keys(self, ctx: TransitionContext[S]):
        s = ctx.state
        for to, k in list(s.links.items()):
            open_ = [key for key, c in s.calls.items() if c.to == to]
            below = min(open_, default=k.next)
            if not ctx.owns(to):
                if not open_:
                    del s.links[to]
            elif below - k.low >= 8 or below > k.low and k.owed >= 4096:
                ctx.send(to, P.Release(below))
                k.low, k.owed = below, 0 if below == k.next else k.owed

    # ---- answers ------------------------------------------------------------------------------
    def reply(self, ctx: TransitionContext[S], job, out) -> bool:
        """Sends ``out`` as it is: whoever records it has bounded it before (``bounded``). Whether it was sent."""
        there = self.there(ctx, job.via)
        if there:
            ctx.send(job.via, P.Reply(job.key, job.req, out))
        return there

    def there(self, ctx: TransitionContext[S], e) -> bool:
        """Whether someone else has the other end, and so can read what is sent."""
        return ctx.owns(e) and not ctx.owns(e.dual)

    def bounded(self, out, ran=True) -> dict:
        return bounds.fit(out, bounds.result(), ran=ran)

    def answer_later(self, ctx: HandlerContext[S], job, out):
        ctx.state.answers.append(Answer(job, out))

    def send_answers(self, ctx: TransitionContext[S]):
        for a in ctx.state.answers:
            self.reply(ctx, a.job, a.out)
        ctx.state.answers = []

    # ---- channels -----------------------------------------------------------------------------
    def needs(self, s) -> set:
        """The endpoints this program may still use, or owes something through. **The rule; each program adds its own.**"""
        return {a.job.via for a in s.answers} | {c.to for c in s.calls.values()} | mentioned([c.req for c in s.calls.values()])

    def close_returned(self, ctx: TransitionContext[S]):
        """Closes a channel whose other end came back, with nothing unread, that is not needed. If the state
        names it all the same, outside ``HISTORY``, then ``needs`` has forgotten something: it is kept, and said."""
        s = ctx.state
        for e in [e for e in ctx.view.endpoints if e.sign == "+" and ctx.owns(e.dual)
                  and not ctx.view.unread(e) and not ctx.view.unread(e.dual)]:
            ends = {e, e.dual}
            if ends & self.needs(s):
                continue
            if where := [f.name for f in fields(s) if f.name not in self.HISTORY and ends & mentioned(getattr(s, f.name))]:
                logging.getLogger("entelia_std").warning("%s: %s is named in %s, and not in needs()", self.type, e, where)
                continue
            ctx.close(e)
            self.closed(s, ends)

    def closed(self, s, ends: set):
        """What was only for this channel goes with it."""
        s.links = {e: k for e, k in s.links.items() if e not in ends}

    def tend(self, ctx: TransitionContext[S]):
        self.send_answers(ctx)
        self.release_keys(ctx)
        self.close_returned(ctx)

    def quiet(self, ctx: TransitionContext[S]) -> bool:
        s = ctx.state
        return not s.calls and not s.answers and not any(ctx.owns(e.dual) for e in ctx.view.endpoints)

    def give_back(self, ctx: TransitionContext[S]):
        """Every endpoint to the owner of its other end (C6.5)."""
        for e in ctx.view.endpoints:
            ctx.transfer(e, via=e)
