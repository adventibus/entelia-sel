"""Keyed calls between executors (SEL3): ordinary records and shared handlers, no SDK feature.

Four independent parts, each usable alone: what we asked (``call``, ``on_reply``), what we owe
(``answer_later``, ``send_answers``), what a server may forget (``release_keys``), and the channels
that came back (``close_returned``). ``tend`` is the last three, for a program with no order of its own.

**Sizes** (``bounds``). A program that answers in the commit that reads the request keeps its state within
``LIMIT``. A request is left unread while its answer, with those of all that waits, has no room: the
sender waits, and nothing is lost.

**Initialization** (worker-package.md §5). ``INIT`` names the fields a creator may set; every other field
of an initial state has its default (``check``), so a type's descriptor says all there is to know."""
from __future__ import annotations

import builtins
import logging
from dataclasses import fields
from collections.abc import Callable, Iterable, Iterator
from typing import Any, ClassVar, Generic, TypeVar

from entelia import initialization
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, State, TransitionContext, handle

from . import bounds
from . import protocol as P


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
    omit_defaults: ClassVar[tuple[str, ...]] = ("next_key", "calls", "links", "answers", "strays")     # bookkeeping: in no descriptor
    format: int = 1                         # of this type's state (docs/operations/formats.md); each type sets its own
    next_key: int = 0
    calls: dict[int, Pending] = {}
    links: dict[Endpoint, Link] = {}
    answers: list[Answer] = []
    strays: int = 0                         # messages read and dropped: invalid ones, answers to nothing we asked, notices not accepted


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
X = TypeVar("X")


class Service(Generic[S]):
    """A program says what it serves (``OPS``), and what a request and an answer mean to it."""
    type: ClassVar[str]
    State: builtins.type[S]   # set by StandardExecutor, which every program also is (``type`` is ours)
    OPS: frozenset[str] = frozenset()
    INIT: tuple[str, ...] = ()              # the fields a creator may set
    PARAMS: ClassVar[dict[str, dict]] = {}          # of these, what a provider's policy may let a requester choose, with its schema
    PARAM_SCHEMAS: ClassVar[dict[str, dict]] = {}   # narrower schemas than the fields' own
    LIMIT = staticmethod(bounds.service)    # the most this state may take
    HISTORY: tuple[str, ...] = ("links",)   # fields that never make a returned channel needed (``needs``)

    def asked(self, ctx: HandlerContext[S], job: Job): raise NotImplementedError
    def answered(self, ctx: HandlerContext[S], key: int, call: Pending, out: dict): raise NotImplementedError

    # ---- its states ---------------------------------------------------------------------------
    @classmethod
    def descriptor(cls) -> dict | None:
        """The type's initialization descriptor, for its package (scripts/descriptors.py)."""
        own = cls.State.field_schemas()
        return {**initialization.describe(cls, {n: cls.PARAM_SCHEMAS.get(n, own[n]) for n in cls.INIT}), "public": dict(cls.PARAMS)}

    def check(self, before: S | None, after: S) -> bool:
        if before is not None:
            return True
        plain = self.State()
        return all(getattr(after, f.name) == getattr(plain, f.name) for f in fields(after) if f.name not in self.INIT)

    def waiting(self, s: S) -> list[Any]:
        """What it has read and not answered yet: ``Job`` and ``Answer``. **Each program adds its own.**"""
        return list(s.answers)

    def room(self, req: dict) -> int:
        """What is kept free for the answer to ``req``."""
        return bounds.SMALL + bounds.result()

    def full(self, s: S, req: dict) -> bool:
        waiting = self.waiting(s)
        return bool(waiting) and (len(waiting) >= 32 or self.owed(s, req) > bounds.answers()) \
            or self.taken(s, req) > self.LIMIT()

    def owed(self, s: S, req: dict) -> int:
        return self.room(req) + sum(self.room(w.req) if isinstance(w, Job) else bounds.size(w.out) for w in self.waiting(s))

    def taken(self, s: S, req: dict) -> int:
        """What the state comes to with ``req`` and every answer it owes then."""
        return bounds.size(s.to_value()) + bounds.size(req) + self.owed(s, req)

    def undecided(self, s: S, job: Job) -> bool:
        """The same call was begun and its answer is not decided yet: the copy waits for it (a program that keeps a
        record says when)."""
        return False

    def out_of_turn(self, ctx: HandlerContext[S], job: Job) -> bool:
        """An earlier call of the same caller is unread, and there may be room for one of them only. The earlier
        goes first: a caller releases no key while one below it is open, so with the later one kept, nothing
        would ever make room for the earlier."""
        if type(job.key) is not int or ctx.view.unread(job.via) < 2 or self.taken(ctx.state, job.req) <= self.LIMIT() // 2:
            return False
        return any(P.is_call(c) and type(c.key) is int and c.key < job.key for c in ctx.view.messages(job.via, P.Call))

    # ---- what arrives -------------------------------------------------------------------------
    @handle(P.Call)
    def on_call(self, ctx: HandlerContext[S], m):
        via = ctx.via
        assert via is not None  # a message came through an end
        if not P.is_call(m):
            ctx.state.strays += 1
            return
        job, mine = Job(via, m.key, m.req), ctx.state.calls.get(m.key)
        if ctx.owns(via.dual):              # both ends are ours: nobody waits for the answer
            if mine is not None and (mine.to, mine.req) == (via.dual, m.req):
                self.settled(ctx, m.key, P.refused("returned"))     # our own call, that nobody has read
        elif bounds.size(m.req) + self.room(m.req) > min(bounds.message(), self.LIMIT() * 2 // 3):
            self.answer_later(ctx, job, P.refused("too_large"))
        elif m.req["op"] not in self.OPS:
            self.answer_later(ctx, job, P.refused("unknown_op"))
        elif self.full(ctx.state, m.req) or any((j.via, j.key) == (job.via, job.key) for j in self.waiting(ctx.state)
                                                if isinstance(j, Job)) or self.undecided(ctx.state, job) or self.out_of_turn(ctx, job):
            ctx.defer()                     # no room; or the same call again, while the first is served
        else:
            self.asked(ctx, job)

    @handle(P.Reply)
    def on_reply(self, ctx: HandlerContext[S], m):
        s, via = ctx.state, ctx.via
        assert via is not None  # a message came through an end
        call = s.calls.get(m.key) if P.is_reply(m) else None
        if call is None or call.to != via or call.req != m.req:
            s.strays += not ctx.owns(via.dual)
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
        """A message no handler of this program takes: a notice it does not accept (``withdraw``, ``Stop``, ``env``…),
        or bytes of no message at all. Read, counted, and without effect or answer (tool.md H14, H15): never left
        unread, for an unread message keeps its channel from being given back and closed. A program that accepts a
        notice has a handler of its own for it, with the condition under which it is taken."""
        ctx.state.strays += 1

    # ---- calls --------------------------------------------------------------------------------
    def call(self, ctx: TransitionContext[S], to, req, purpose, about="") -> int:
        s = ctx.state
        key, s.next_key = s.next_key, s.next_key + 1
        s.calls[key] = Pending(to, req, purpose, about)
        s.links.setdefault(to, Link(0, 0)).next = key + 1
        ctx.send(to, P.Call(key, req))
        return key

    @staticmethod
    def paced(ctx: TransitionContext[S], items: Iterable[X], size: Callable[[X], int]) -> Iterator[X]:
        """``items``, for each of which one message of at most ``size`` is sent, in as few commits as they take: one at the
        end of what has room, and one at the end of all if together they were large. ``size`` counts what the state
        keeps of the item too (a record of the answer, say): the commit holds the state after it, about twice."""
        spent = 0
        for x in items:
            held = bounds.size(ctx.state.to_value())
            cost = 2 * (held + size(x))     # the state and the write that carries the rest
            if spent and spent + cost + held + size(x) > min(bounds.transition(held), bounds.payload()):
                ctx.commit()
                spent = 0
            spent += cost
            yield x
        if spent > bounds.payload() // 16:
            ctx.commit()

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
        """All of them in this commit if they are small, else in as many as they take."""
        s = ctx.state
        held = bounds.size(s.to_value())
        sizes = [bounds.size(a.to_value()) for a in s.answers]
        if several := sum(2 * (held + n) for n in sizes) > bounds.payload() // 8:
            ctx.commit()
        while s.answers:
            now = bounds.batch(held, sizes) if several else len(sizes)
            batch, s.answers, sizes = s.answers[:now], s.answers[now:], sizes[now:]
            for a in batch:
                self.reply(ctx, a.job, a.out)
            if several:
                ctx.commit()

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
        """Every endpoint to the owner of its other end (C6.5). A channel whose other end came back (both ends here) is
        closed at its ``+`` end, never given over itself, which would only bring it back here: its ``-`` end, met later
        in the same pass, is then no longer held and is skipped."""
        for e in ctx.view.endpoints:
            if not ctx.owns(e):             # closed with its other end just before
                continue
            if not ctx.owns(e.dual):
                ctx.transfer(e, via=e)
            elif e.sign == "+":
                ctx.close(e)
                self.closed(ctx.state, {e, e.dual})
