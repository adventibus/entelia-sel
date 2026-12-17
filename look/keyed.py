"""Keyed calls between executors (SEL3): ordinary records and shared handlers, no SDK feature.

Four independent parts, each usable alone: what we asked (``call``, ``on_reply``), what we owe
(``answer_later``, ``send_answers``), what a server may forget (``release_keys``), and the channels
that came back (``close_returned``). ``tend`` is the last three, for a program with no order of its own."""
from dataclasses import fields

from entelia.raw import Endpoint
from entelia.standard import State, handle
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


class Service:
    """A program says what it serves (``OPS``), and what a request and an answer mean to it."""
    OPS: frozenset[str] = frozenset()
    HISTORY = ("links",)                    # fields that name a channel without wanting it

    def asked(self, ctx, job: Job): raise NotImplementedError
    def answered(self, ctx, key: int, call: Pending, out: dict): raise NotImplementedError
    def full(self, s) -> bool: return len(s.answers) >= 32      # takes no request for now

    # ---- what arrives -------------------------------------------------------------------------
    @handle(P.Call)
    def on_call(self, ctx, m):
        if not P.is_call(m):
            ctx.state.strays += 1
            return
        job = Job(ctx.via, m.key, m.req)
        if ctx.owns(ctx.via.dual):          # whoever asked gave us their end: nobody reads the answer.
            self.answer_later(ctx, job, P.refused("returned"))      # If it was us, our call is settled
        elif m.req["op"] not in self.OPS:
            self.answer_later(ctx, job, P.refused("unknown_op"))
        elif self.full(ctx.state):
            ctx.defer()
        else:
            self.asked(ctx, job)

    @handle(P.Reply)
    def on_reply(self, ctx, m):
        s = ctx.state
        call = s.calls.get(m.key) if P.is_reply(m) else None
        if call is None or call.to != ctx.via or call.req != m.req:
            s.strays += 1
            return
        del s.calls[m.key]
        s.links[call.to].owed += bounds.size(m.req) + bounds.size(m.out)
        self.answered(ctx, m.key, call, m.out)

    @handle(P.Release)
    def on_release(self, ctx, m):
        pass                                # for a server that keeps a record

    @handle()
    def on_other(self, ctx, m):
        if well_formed(m.payload):
            return ctx.defer()              # known, but not for this program: kept
        ctx.state.strays += 1

    # ---- calls --------------------------------------------------------------------------------
    def call(self, ctx, to, req, purpose, about="") -> int:
        s = ctx.state
        key, s.next_key = s.next_key, s.next_key + 1
        s.calls[key] = Pending(to, req, purpose, about)
        s.links.setdefault(to, Link(0, 0)).next = key + 1
        ctx.send(to, P.Call(key, req))
        return key

    def release_keys(self, ctx):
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
    def reply(self, ctx, job, out):
        """Sends ``out`` as it is: whoever records it has bounded it before (``bounded``)."""
        if ctx.owns(job.via):
            ctx.send(job.via, P.Reply(job.key, job.req, out))

    def bounded(self, out, ran=True) -> dict:
        return bounds.fit(out, bounds.result(), ran=ran)

    def answer_later(self, ctx, job, out):
        ctx.state.answers.append(Answer(job, out))

    def send_answers(self, ctx):
        for a in ctx.state.answers:
            self.reply(ctx, a.job, a.out)
        ctx.state.answers = []

    # ---- channels -----------------------------------------------------------------------------
    def wanted(self, s) -> set:
        """The endpoints the program may still need: **every one its state names**, but in ``HISTORY``."""
        return set().union(*(mentioned(getattr(s, f.name)) for f in fields(s) if f.name not in self.HISTORY))

    def close_returned(self, ctx):
        """Closes a channel whose other end came back, with nothing unread, that the state names nowhere."""
        back = [e for e in ctx.view.endpoints if e.sign == "+" and ctx.owns(e.dual)
                and not ctx.view.unread(e) and not ctx.view.unread(e.dual)]
        wanted = self.wanted(ctx.state) if back else set()
        for e in back:
            if not {e, e.dual} & wanted:
                ctx.close(e)
                self.closed(ctx.state, {e, e.dual})

    def closed(self, s, ends: set):
        """What only this channel could ask for goes with it."""
        s.links = {e: k for e, k in s.links.items() if e not in ends}

    def tend(self, ctx):
        self.send_answers(ctx)
        self.release_keys(ctx)
        self.close_returned(ctx)

    def quiet(self, ctx) -> bool:
        s = ctx.state
        return not s.calls and not s.answers and not any(ctx.owns(e.dual) for e in ctx.view.endpoints)

    def give_back(self, ctx):
        """Every endpoint to the owner of its other end (C6.5)."""
        for e in ctx.view.endpoints:
            ctx.transfer(e, via=e)
