"""The standard registry (SEL5, SEL8; Core C5, C6, C11.1): names, the endpoints behind them, and who may
change them.

**Operations.** ``lookup(name)`` gives the requester a new channel to the named service: a duplicate across
the entry, its far end transferred with the answer (R-5). It is never more than that: a registry knows nothing
of the services it lists, and scoped access is made only by the service itself. ``resolve(name, budget)`` asks
the registry above (``environment``) for a name not in the table, with ``budget - 1``, never with budget 0
(SEL5.3). ``list(filter)`` shows every entry whose description has the filter's keys and values (SEL8 D1).

Through an admin end only: ``register(name, ep, desc?)`` of an end given in the same commit (C3.3);
``unregister(name)``, after which the end is still owned (``retired``: unregister is neither Stop nor
revocation); ``grantAdmin``, a new admin end; ``members``, the member record; ``migrateOut``; and
``create(name, type, init, move?, desc?, mig?)`` (C11.1): one commit spawns the child and enters it. In
``init``, ``"$self"`` stands for the child's end of its channel and ``"$grant:<entry>"`` for an end to that
entry given to the child: a new one, or, for the entries in ``move``, the entry's own, which leaves the table
(a scoped or admin end is moved: a duplicate would carry no scope).

**Repeats.** The changes are recorded by ``(end, key)`` with their answers until the key is released: the same
request again gets the recorded answer and has no second effect; another request under that key, ``conflict``.

**Members** (SEL5.4, SEL5.5). A member is added by its own notice or by a migration, and removed by ``leave``,
by a migration, or when its end is no longer owned. A migration: ``offer`` over a migration end, ``consent``
back, then one commit answers the member's open requests, removes every trace of it, and hands its end over
with ``moved``. Only that transfers a member's end. A registry is never itself a member.

**When.** Formal ties what a registry does to commits, and ``serve`` is written in that order:

1. **in the commit that reads it**: a forward, an upstream answer passed on, ``grantAdmin`` and every other
   change of the table. Lookups and forwards are judged by the table as observed, so they come before the
   change, and there is at most one; a listing shows the table as the commit leaves it, so it comes after;
2. **on the committed record**: ``members`` and the steps of a migration, which are judged by the member
   record of their commit's view, so they come after ``ctx.commit()``.

Handlers only note what was read. Nothing but ``serve`` decides when, so no message, ``Stop`` included, can
come between a request and its effect."""
from __future__ import annotations

import enum
from typing import Any

from entelia import packages
from entelia.initialization import InitError
from entelia.packages import PackageError
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Answer, Job, Service, ServiceState, mentioned

CHANGES = {"register", "unregister", "grantAdmin", "create"}    # once per (channel, key), recorded
ON_RECORD = {"members", "migrateOut"}
ORDER = {"lookup": 0, "resolve": 0, "list": 2}                  # a change: 1


ANY_END = {"chan": {"init": 0}, "sign": "+"}                    # where only the shape of a state is checked


def known(type_: Any) -> bool:
    """Whether a package known here has this type (its code need not be installed here)."""
    try:
        return isinstance(type_, str) and packages.spec(type_) is not None
    except PackageError:
        return False


def granted(init: Any) -> set[str]:
    """The entries a ``create``'s ``init`` asks an end to."""
    if isinstance(init, str) and init.startswith("$grant:"):
        return {init.removeprefix("$grant:")}
    parts = init.values() if isinstance(init, dict) else init if isinstance(init, list) else ()
    return set().union(*map(granted, parts))


def filled(init: Any, grants: dict[str, Any], me: Any) -> Any:
    """``init`` with its ends: ``grants`` by entry, ``me`` for ``$self``."""
    if init == "$self":
        return me
    if isinstance(init, str) and init.startswith("$grant:"):
        return grants[init.removeprefix("$grant:")]
    if isinstance(init, dict):
        return {k: filled(v, grants, me) for k, v in init.items()}
    return [filled(v, grants, me) for v in init] if isinstance(init, list) else init


class Phase(enum.Enum):
    OPEN = "open"
    ENDED = "ended"


class Entry(State):
    end: Endpoint
    desc: dict | None = None


class Offer(State):                         # a member on its way out (SEL5.5)
    mu: Any                                 # the migration's name: a channel allocated by the offer
    member: Endpoint
    to: Endpoint
    job: Job
    agreed: bool = False


class Consent(State):                       # a member on its way in
    mu: Any
    member: Endpoint
    to: Endpoint
    sent: bool = False


class RegistryState(ServiceState):
    format: int = 3
    phase: Phase = Phase.OPEN
    stopping: bool = False
    environment: Endpoint | None = None     # the registry above this one, given at creation (E1, E2)
    table: dict[str, Entry] = {}
    admins: set[Endpoint] = set()
    members: set[Endpoint] = set()
    retired: set[Endpoint] = set()          # of unregistered names: still owned
    migration: set[Endpoint] = set()        # ends members may move through
    now: list[Job] = []                     # read in this commit: empty in every committed state
    upstream: list[Answer] = []             # the same, for answers from above
    later: list[Job] = []                   # read, answered on the committed record
    forwards: dict[int, Job] = {}           # our key upstream -> the request it is for
    offers: list[Offer] = []
    consents: list[Consent] = []
    record: list[Answer] = []               # the changes answered, until their key is released


class Registry(Service[RegistryState], StandardExecutor[RegistryState]):
    type = "std.registry"
    control_field = "phase"
    OPS = frozenset({"lookup", "resolve", "list"} | CHANGES | ON_RECORD)
    INIT = ("table", "admins", "environment", "migration")
    PARAM_SCHEMAS = {n: {"type": "array", "items": {"type": "endpoint"}, "maxItems": 1} for n in ("admins", "migration")}
    # An end that came back is no admin, member or way for a member any more: nobody holds the other one.
    HISTORY = ("links", "record", "admins", "members", "migration", "retired")

    # ---- what arrives -------------------------------------------------------------------------
    def waiting(self, s):
        return [*s.answers, *s.now, *s.later, *s.forwards.values(), *(o.job for o in s.offers)]

    def room(self, req):
        return super().room(req) if req["op"] in ("list", "members") else 2 * bounds.SMALL

    def check(self, before, after):
        return super().check(before, after) and after.forwards.keys() == after.calls.keys()

    def needs(self, s):
        return super().needs(s) | {e.end for e in s.table.values()} | {s.environment} \
            | {j.via for j in [*s.now, *s.later, *s.forwards.values(), *(a.job for a in s.upstream)]} \
            | {e for o in s.offers for e in (o.member, o.to, o.job.via)} | {e for k in s.consents for e in (k.member, k.to)} \
            | mentioned([j.req for j in [*s.now, *s.later, *s.forwards.values()]])

    def asked(self, ctx: HandlerContext[RegistryState], job):
        s, op = ctx.state, job.req["op"]
        if op in CHANGES | ON_RECORD and ctx.via not in s.admins:
            return self.answer_later(ctx, job, P.refused("not_admin"))
        if op == "resolve" and not (type(job.req.get("budget")) is int and job.req["budget"] >= 0):
            return self.answer_later(ctx, job, P.refused("bad_request"))
        if op in CHANGES and any(j.req["op"] in CHANGES for j in s.now):
            return ctx.defer()              # one change in a commit; unread, so it is not late
        (s.later if op in ON_RECORD else s.now).append(job)

    def answered(self, ctx: HandlerContext[RegistryState], key, call, out):
        ctx.state.upstream.append(Answer(ctx.state.forwards.pop(key), out))

    @handle(P.Release)
    def on_release(self, ctx: HandlerContext[RegistryState], m):
        s, via = ctx.state, ctx.via
        s.record = [a for a in s.record if not (a.job.via == via and P.is_release(m)
                                                and type(a.job.key) is int and a.job.key < m.below)]

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[RegistryState], m):
        if ctx.via not in ctx.state.admins:     # only an admin may; from others it stays unread
            return ctx.defer()
        ctx.state.stopping = True               # data: it ends nothing, so no request beside it is cut off

    @handle(P.Member)
    def on_member(self, ctx: HandlerContext[RegistryState], m):
        assert ctx.via is not None  # a message came through an end
        ctx.state.members.add(ctx.via)

    @handle(P.Leave)
    def on_leave(self, ctx: HandlerContext[RegistryState], m):
        ctx.state.members.discard(ctx.via)

    @handle(P.Offer)
    def on_offer(self, ctx: HandlerContext[RegistryState], m):
        s = ctx.state
        member = P.ep(m.ep)
        if ctx.via not in s.migration or member is None:
            return ctx.defer()
        if all(k.mu != m.mu for k in s.consents):
            s.consents.append(Consent(m.mu, member, ctx.via))

    @handle(P.Consent)
    def on_consent(self, ctx: HandlerContext[RegistryState], m):
        for o in ctx.state.offers:
            if (o.mu, o.member, o.to) == (m.mu, P.ep(m.ep), ctx.via):
                o.agreed = True

    @handle(P.Moved)
    def on_moved(self, ctx: HandlerContext[RegistryState], m):
        s = ctx.state
        for k in [k for k in s.consents if (k.mu, k.member, k.to) == (m.mu, P.ep(m.ep), ctx.via) and ctx.owns(k.member)]:
            s.consents.remove(k)
            s.members.add(k.member)

    # ---- what it does -------------------------------------------------------------------------
    @state(Phase.OPEN)
    def serve(self, ctx: TransitionContext[RegistryState]):
        s = ctx.state
        # 1. what belongs to the commit that read it
        for a in s.upstream:
            self.pass_on(ctx, a.job, a.out)
        for job in sorted(s.now, key=lambda j: ORDER.get(j.req["op"], 1)):
            self.perform(ctx, job)
        s.upstream, s.now = [], []
        s.members = {m for m in s.members if ctx.owns(m)}
        ctx.commit()
        # 2. what is judged by the committed record
        self.send_answers(ctx)
        for job in s.later:
            self.perform(ctx, job)
        s.later = []
        for k in [k for k in s.consents if not k.sent and ctx.owns(k.to)]:
            ctx.send(k.to, P.Consent(k.mu, P.ref(k.member)))
            k.sent = True
        for o in [o for o in s.offers if o.agreed]:
            self.detach(ctx, o)
        self.release_keys(ctx)
        self.close_returned(ctx)
        if s.stopping and not (s.members or s.forwards or s.offers) and self.quiet(ctx):
            self.give_back(ctx)
            ctx.enter(Phase.ENDED)

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[RegistryState]):
        if not ctx.view.endpoints:
            ctx.terminate()

    def perform(self, ctx: TransitionContext[RegistryState], job):
        s, op = ctx.state, job.req["op"]
        if op in CHANGES:
            before = next((a for a in s.record if (a.job.via, a.job.key) == (job.via, job.key)), None)
            if before is not None:          # no second effect
                return self.reply(ctx, job, before.out if before.job == job else P.refused("conflict"))
        out = getattr(self, f"do_{op}")(ctx, job)
        if out is None:
            return                          # asked of another; answered when it answers
        out = self.bounded(out)
        if op in CHANGES:
            s.record.append(Answer(job, out))
        self.reply(ctx, job, out)

    # ---- the operations: each returns its answer ----------------------------------------------
    def do_lookup(self, ctx: TransitionContext[RegistryState], job):
        """A new channel to the service, its far end given to the requester with the answer (R-5)."""
        e = ctx.state.table.get(job.req["name"]) if isinstance(job.req.get("name"), str) else None
        if e is None:
            return P.refused("not_found")
        if not ctx.owns(e.end) or ctx.owns(e.end.dual) or not ctx.owns(job.via):
            return P.refused("unavailable")     # the service has given its end back, or the requester is gone
        new = ctx.duplicate(e.end)
        ctx.transfer(new, via=job.via)
        return P.ok({"ep": P.ref(new)})

    def do_resolve(self, ctx: TransitionContext[RegistryState], job):
        s, name, budget = ctx.state, job.req.get("name"), job.req["budget"]
        if not isinstance(name, str) or name in s.table or budget == 0 or not ctx.owns(s.environment):
            return self.do_lookup(ctx, job)
        key = self.call(ctx, s.environment, {"op": "resolve", "name": name, "budget": budget - 1}, "forward")
        s.forwards[key] = job

    def pass_on(self, ctx: TransitionContext[RegistryState], job, out):
        end = P.ep(P.ok_end(out))
        if end is not None and ctx.owns(end) and ctx.owns(job.via):
            ctx.transfer(end, via=job.via)
            out = P.ok({"ep": P.ref(end)})
        elif out == P.refused("not_found"):
            out = self.do_lookup(ctx, job)  # registered here since it was asked
        elif P.outcome(out) == "ok":
            out = P.refused("unavailable")
        self.reply(ctx, job, out)

    def do_grantAdmin(self, ctx: TransitionContext[RegistryState], job):
        mine = ctx.duplicate(job.via)
        ctx.state.admins.add(mine)
        return P.ok({"ep": P.ref(mine.dual)})

    def do_list(self, ctx: TransitionContext[RegistryState], job):
        want = job.req.get("filter", {})
        if not isinstance(want, dict):
            return P.refused("bad_request")
        return P.ok({"entries": [[n, e.desc] for n, e in sorted(ctx.state.table.items())
                                 if all(k in d and d[k] == v for d in [e.desc or {}] for k, v in want.items())]})

    def do_members(self, ctx: TransitionContext[RegistryState], job):
        return P.ok({"members": [P.ref(m) for m in sorted(ctx.state.members, key=Endpoint.sort_key)]})

    def do_register(self, ctx: TransitionContext[RegistryState], job):
        name, end = job.req.get("name"), P.ep(job.req.get("ep"))
        if not isinstance(name, str) or name in ctx.state.table or end is None or not ctx.owns(end):
            return P.refused("bad_register")
        ctx.state.table[name] = Entry(end, job.req.get("desc"))
        return P.ok()

    def do_unregister(self, ctx: TransitionContext[RegistryState], job):
        s = ctx.state
        e = s.table.pop(job.req.get("name"), None)
        if e is None:
            return P.refused("not_found")
        if ctx.owns(e.end) and all(o.end != e.end for o in s.table.values()):
            s.retired.add(e.end)
        return P.ok()

    def do_create(self, ctx: TransitionContext[RegistryState], job):
        """The child, its channel and the ends it is given: one commit (C11.1)."""
        s, req = ctx.state, job.req
        name, type_, init, move = req.get("name"), req.get("type"), req.get("init", {}), req.get("move", [])
        if not isinstance(name, str) or name in s.table or not known(type_) \
                or not isinstance(init, dict) or not isinstance(move, list):
            return P.refused("bad_create")
        wanted = sorted(granted(init))
        if not set(move) <= set(wanted) or any(n not in s.table or not ctx.owns(s.table[n].end) for n in wanted) \
                or any(s.table[n].end in s.members for n in move):
            return P.refused("bad_grant")
        try:
            packages.initial_payload(type_, filled(init, {n: ANY_END for n in wanted}, ANY_END))
        except (InitError, PackageError):
            return P.refused("bad_init")
        given = {n: s.table.pop(n).end if n in move else ctx.duplicate(s.table[n].end) for n in wanted}
        refs = {n: P.ref(e) for n, e in given.items()}
        child = ctx.spawn(type_, lambda me: filled(init, refs, P.ref(me)))
        for e in given.values():
            ctx.transfer(e, via=child)
        s.table[name] = Entry(child, req.get("desc"))
        if req.get("mig"):
            s.migration.add(child)
        return P.ok()

    # ---- a member moves to another registry (SEL5.5) ------------------------------------------
    def do_migrateOut(self, ctx: TransitionContext[RegistryState], job):
        s, member = ctx.state, P.ep(job.req.get("ep"))
        to = s.table.get(job.req.get("to"))
        if member not in s.members or to is None or to.end not in s.migration or not ctx.owns(to.end) \
                or any(o.member == member for o in s.offers):
            return P.refused("bad_migration")
        mu = ctx.duplicate(to.end).chan.to_json()
        ctx.send(to.end, P.Offer(mu, P.ref(member)))
        s.offers.append(Offer(mu, member, to.end, job))

    def detach(self, ctx: TransitionContext[RegistryState], o):
        """One commit: the member's requests answered, every trace of it gone, its end handed over."""
        s = ctx.state
        s.offers.remove(o)
        if not ctx.owns(o.member) or not ctx.owns(o.to):
            return self.reply(ctx, o.job, P.refused("unavailable"))
        for key, j in list(s.forwards.items()):
            if j.via == o.member:
                del s.forwards[key], s.calls[key]
                self.reply(ctx, j, P.refused("migrated"))
        s.table = {n: e for n, e in s.table.items() if e.end != o.member}
        s.members.discard(o.member)
        s.admins.discard(o.member)
        ctx.transfer(o.member, via=o.to)
        ctx.send(o.to, P.Moved(o.mu, P.ref(o.member)))
        self.reply(ctx, o.job, P.ok())

    def closed(self, s, ends):
        super().closed(s, ends)
        s.record = [a for a in s.record if a.job.via not in ends]
        s.admins, s.members, s.migration, s.retired = (x - ends for x in (s.admins, s.members, s.migration, s.retired))
