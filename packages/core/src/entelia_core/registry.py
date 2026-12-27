"""The standard registry (SEL5, SEL8; Core C5, C6, C11.1): names, the endpoints behind them, and who may
change them.

**Operations.** ``lookup(name)`` gives the requester a new channel to the named service: a duplicate across
the entry, its far end transferred with the answer (R-5). It is never more than that: a registry knows nothing
of the services it lists, and scoped access is made only by the service itself. ``resolve(name, budget)`` asks
the registry above (``environment``) for a name not in the table, with ``budget - 1``, never with budget 0
(SEL5.3). ``list(filter)`` shows every entry whose description has the filter's keys and values (SEL8 D1).

``list`` is paged (``limit``, ``cursor``; ``next`` if and only if cut): a cursor carries the table's ``version``,
and one of an older table is ``cursor_stale``.

Through an admin end only (through any other, ``not_permitted``): ``register(name, ep, desc?)`` of an end given
in the same commit (C3.3); ``unregister(name)``, after which the end is given back to its service as soon as
nothing depends on it (``retired``: unregister is neither Stop nor revocation, and ends lent before keep
working); ``grantAdmin``, a new admin end; ``members``, the member record; ``migrateOut``; ``approve(types,
at)``, the types ``create`` may make, as version ``at`` (an older or equal one changes nothing); and
``create(name, type, init, move?, desc?, mig?)`` (C11.1): one commit spawns the child and enters it. In
``init``, ``"$self"`` stands for the child's end of its channel and ``"$grant:<entry>"`` for an end to that
entry given to the child: a new one, or, for the entries in ``move``, the entry's own, which leaves the table
(a scoped or admin end is moved: a duplicate would carry no scope).

**What a type means is committed state** (registry.md §4.6, D2): a ``type`` outside ``approved`` is
``not_approved`` on every Worker alike. For an approved type the descriptor is read here, to check ``init``; a
Worker without it raises ``NotHere`` before anything is committed, and one that has it serves the request.

Every request has a schema: a field missing, of another type or unknown is ``bad_request``.

**Repeats.** The changes are recorded by ``(end, key)`` with their answers until the key is released: the same
request again gets the recorded answer and has no second effect; another request under that key, ``conflict``.

**Members** (SEL5.4, SEL5.5). A member is added by its own notice or by a migration, and removed by ``leave``,
by a migration, or when its end is no longer owned. A migration: ``offer`` over a migration end, ``consent``
back, then one commit answers the member's open requests, removes every trace of it, and hands its end over
with ``moved``. Only that transfers a member's end. A registry is never itself a member.

**When.** Formal ties what a registry does to commits (registry.md II.5), one state per responsibility:

1. **in the commit that reads it**: ``SERVE`` serves requests (a forward, ``grantAdmin`` and every other change of
   the table; lookups and forwards are judged by the table as observed, so they come before the change, and there
   is at most one; a listing shows the table as the commit leaves it, so it comes after), and ``PASS_ON`` passes
   each forwarded answer on. Each defers what the other reads, so ``now`` and ``upstream`` are empty in every
   committed state;
2. **on the committed record**: ``MEMBERS`` answers ``members`` reads after ``ctx.commit()``, and the steps of a
   migration (``OFFER``, ``CONSENT``, ``MOVE``) are judged by the member record of their commit's view.

``RETURN`` gives back ends nothing needs: an unregistered end once nothing depends on it, and an end that came with
an answer nobody can take. The next state is one pure lookup, ``next_phase``. Handlers only note what was read, so
no message, ``Stop`` included, can come between a request and its effect."""
from __future__ import annotations

import enum
from dataclasses import fields
from typing import Any

from entelia import packages
from entelia.initialization import InitError
from entelia.packages import PackageError
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Answer, Job, Service, ServiceState, mentioned
from entelia_std.runtime import NotHere

from entelia_core import requests as Q

CHANGES = {"register", "unregister", "grantAdmin", "create", "approve"}    # once per (channel, key), recorded
ON_RECORD = {"members", "migrateOut"}
ORDER = {"lookup": 0, "resolve": 0, "list": 2}                  # a change: 1


ANY_END = {"chan": {"init": 0}, "sign": "+"}                    # where only the shape of a state is checked
APPROVED_MAX, TYPE_LONGEST = 1024, 128                          # policy defaults (README §8a): the approved list's bound

SCHEMAS: dict[str, tuple[dict, dict]] = {                       # each request's fields: required, optional (R2)
    "lookup": ({"name": Q.text}, {}),
    "resolve": ({"name": Q.text, "budget": Q.integer(0)}, {}),
    "list": ({}, {"filter": Q.mapping, **Q.PAGE}),
    "register": ({"name": Q.text, "ep": Q.end}, {"desc": Q.mapping}),
    "unregister": ({"name": Q.text}, {}),
    "create": ({"name": Q.text, "type": Q.text, "init": Q.mapping}, {"move": Q.texts(), "desc": Q.mapping, "mig": Q.flag}),
    "approve": ({"types": Q.texts(APPROVED_MAX, TYPE_LONGEST), "at": Q.integer(1)}, {}),
    "grantAdmin": ({}, {}),
    "members": ({}, {}),
    "migrateOut": ({"ep": Q.end, "to": Q.text}, {}),
}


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


class Phase(enum.Enum):                     # the control state (registry.md II.5): one responsibility each
    SERVE = "serve"                         # serve the requests read: lookups and resolves, the one change, listings
    PASS_ON = "pass_on"                     # pass each forwarded answer on to its requester
    MEMBERS = "members"                     # answer ``members`` reads from the committed record
    RETURN = "return"                       # give back ends nothing needs
    OFFER = "offer"                         # start each member's move out (``migrateOut``)
    CONSENT = "consent"                     # accept each member offered here
    MOVE = "move"                           # move each agreed member out
    ENDING = "ending"                       # give every end back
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
    format: int = 6
    phase: Phase = Phase.SERVE
    stopping: bool = False
    environment: Endpoint | None = None     # the registry above this one, given at creation (E1, E2)
    table: dict[str, Entry] = {}
    version: int = 0                        # of the table: raised by every change of it, carried by a listing's cursor
    approved: list[str] = []                # the types ``create`` may make (D2), sorted
    approved_at: int = 0                    # the version of ``approved``: only grows
    admins: set[Endpoint] = set()
    members: set[Endpoint] = set()
    retired: set[Endpoint] = set()          # of unregistered names: still owned
    returning: list[Endpoint] = []          # ends that came with an answer nobody can take: given back by RETURN
    migration: set[Endpoint] = set()        # ends members may move through
    now: list[Job] = []                     # read in this commit and served in it by SERVE: empty in every committed state
    upstream: list[Answer] = []             # read in this commit and passed on in it by PASS_ON: empty in every committed state
    later: list[Job] = []                   # read, answered on the committed record
    forwards: dict[int, Job] = {}           # our key upstream -> the request it is for
    offers: list[Offer] = []
    consents: list[Consent] = []
    record: list[Answer] = []               # the changes answered, until their key is released


class Registry(Service[RegistryState], StandardExecutor[RegistryState]):
    type = "std.registry"
    control_field = "phase"
    OPS = frozenset({"lookup", "resolve", "list"} | CHANGES | ON_RECORD)
    INIT = ("table", "admins", "environment", "migration", "approved", "approved_at")
    PARAM_SCHEMAS = {**{n: {"type": "array", "items": {"type": "endpoint"}, "maxItems": 1} for n in ("admins", "migration")},
                     "approved": {"type": "array", "items": {"type": "string", "maxLength": TYPE_LONGEST}, "maxItems": APPROVED_MAX},
                     "approved_at": {"type": "integer", "minimum": 0}}
    # An end that came back is no admin, member or way for a member any more: nobody holds the other one.
    HISTORY = ("links", "record", "admins", "members", "migration", "retired", "returning")

    # ---- what arrives -------------------------------------------------------------------------
    def waiting(self, s):
        return [*s.answers, *s.now, *s.later, *s.forwards.values(), *(o.job for o in s.offers)]

    def room(self, req):
        return super().room(req) if req["op"] in ("list", "members") else 2 * bounds.SMALL

    def needs(self, s):
        return super().needs(s) | {e.end for e in s.table.values()} | {s.environment} \
            | {j.via for j in [*s.now, *s.later, *s.forwards.values(), *(a.job for a in s.upstream)]} \
            | {e for o in s.offers for e in (o.member, o.to, o.job.via)} | {e for k in s.consents for e in (k.member, k.to)} \
            | mentioned([j.req for j in [*s.now, *s.later, *s.forwards.values()]]) | set(s.returning)

    def check(self, before, after):
        return super().check(before, after) and after.forwards.keys() == after.calls.keys() \
            and (before is None or after.now == [] or before.phase is Phase.SERVE) \
            and (before is None or after.upstream == [] or before.phase is Phase.PASS_ON) \
            and after.approved == sorted(set(after.approved)) and (before is None or before.approved_at <= after.approved_at) \
            and (before is None or after.calls.keys() <= before.calls.keys() or before.phase is Phase.SERVE) \
            and (before is None or before.forwards.keys() <= after.forwards.keys() or before.phase in (Phase.PASS_ON, Phase.MOVE)) \
            and (before is None or all(o.mu in [b.mu for b in before.offers] for o in after.offers) or before.phase is Phase.OFFER) \
            and (before is None or after.phase not in (Phase.ENDING, Phase.ENDED) or after.stopping)
        # requests are read only in SERVE and forwarded answers only in PASS_ON, each served in the commit that reads it
        # (SEL5.2: ``now`` and ``upstream`` are empty in every committed state, the in-commit checker's ``unserved``); a
        # forward is started only by SERVE and answered only by PASS_ON or MOVE, an offer started only by OFFER; ENDING
        # and ENDED only once stopping

    def asked(self, ctx: HandlerContext[RegistryState], job):
        s, op = ctx.state, job.req["op"]
        if op in CHANGES | ON_RECORD and ctx.via not in s.admins:
            return self.answer_later(ctx, job, P.refused("not_permitted"))
        if not Q.well_formed(job.req, *SCHEMAS[op]):
            return self.answer_later(ctx, job, P.refused("bad_request"))
        if op in ON_RECORD:
            return s.later.append(job)
        if ctx.control is not Phase.SERVE:
            return ctx.defer()              # until SERVE: what is read is served in the commit that reads it (SEL5.2)
        if op in CHANGES and any(j.req["op"] in CHANGES for j in s.now):
            return ctx.defer()              # one change in a commit; unread, so it is not late
        s.now.append(job)

    def answered(self, ctx: HandlerContext[RegistryState], key, call, out):
        if ctx.control is not Phase.PASS_ON:
            return ctx.defer()              # until PASS_ON, which passes it on in the commit that reads it (SEL5.2)
        ctx.state.upstream.append(Answer(ctx.state.forwards.pop(key), out))

    @handle(P.Reply)
    def on_reply(self, ctx: HandlerContext[RegistryState], m):
        """H11, H13: an answer to a forward of ours, as ``keyed``; one that matches no call (late, after its requester
        moved; never asked) is counted, and an end it brings, named nowhere here, is given back by RETURN."""
        s, via = ctx.state, ctx.via
        assert via is not None  # a message came through an end
        call = s.calls.get(m.key) if P.is_reply(m) else None
        if call is not None and call.to == via and call.req == m.req:
            return self.settled(ctx, m.key, m.out)
        s.strays += not ctx.owns(via.dual)
        end = P.ep(P.ok_end(m.out)) if P.is_reply(m) else None
        if self.unnamed(ctx, end):
            s.returning.append(end)

    def unnamed(self, ctx, end) -> bool:
        """An end owned here that the state names nowhere: one that came with an answer (R-2: never a registered one)."""
        s = ctx.state
        named = mentioned([getattr(s, f.name) for f in fields(s) if f.name != "upstream"])     # upstream: what brought it
        return end is not None and ctx.owns(end) and end not in named

    @handle(P.Release)
    def on_release(self, ctx: HandlerContext[RegistryState], m):
        s, via = ctx.state, ctx.via
        s.record = [a for a in s.record if not (a.job.via == via and P.is_release(m)
                                                and type(a.job.key) is int and a.job.key < m.below)]

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[RegistryState], m):
        if ctx.via not in ctx.state.admins:     # only an admin may; from any other end it is read and means nothing (R4)
            ctx.state.strays += 1
            return
        ctx.state.stopping = True               # data: it ends nothing, so no request beside it is cut off

    def held(self, s, via) -> bool:
        """An end the Registry holds toward a service, its registry above or a migration peer: never a caller's."""
        return via in {e.end for e in s.table.values()} or via in s.retired or via == s.environment or via in s.migration

    @handle(P.Member)
    def on_member(self, ctx: HandlerContext[RegistryState], m):
        s, via = ctx.state, ctx.via
        if via is None or self.held(s, via) or via in s.members:    # R12: only an end toward a caller joins, once
            s.strays += 1
            return
        s.members.add(via)

    @handle(P.Leave)
    def on_leave(self, ctx: HandlerContext[RegistryState], m):
        s = ctx.state
        if ctx.via not in s.members:            # R12: only a member leaves
            s.strays += 1
            return
        s.members.discard(ctx.via)

    @handle(P.Offer)
    def on_offer(self, ctx: HandlerContext[RegistryState], m):
        s = ctx.state
        member = P.ep(m.ep)
        if ctx.via not in s.migration or member is None:
            s.strays += 1                       # R9: read, and means nothing
            return
        if all(k.mu != m.mu for k in s.consents):
            s.consents.append(Consent(m.mu, member, ctx.via))

    @handle(P.Consent)
    def on_consent(self, ctx: HandlerContext[RegistryState], m):
        match = [o for o in ctx.state.offers if (o.mu, o.member, o.to) == (m.mu, P.ep(m.ep), ctx.via)]
        for o in match:
            o.agreed = True
        ctx.state.strays += not match           # R11

    @handle(P.Moved)
    def on_moved(self, ctx: HandlerContext[RegistryState], m):
        s = ctx.state
        match = [k for k in s.consents if (k.mu, k.member, k.to) == (m.mu, P.ep(m.ep), ctx.via) and ctx.owns(k.member)]
        for k in match:
            s.consents.remove(k)
            s.members.add(k.member)
        s.strays += not match                   # R11

    # ---- what it does -------------------------------------------------------------------------
    def upkeep(self, ctx: TransitionContext[RegistryState]):
        """Bookkeeping K, in every state function (README §8a's five jobs); it starts no request and gives back no
        end: members whose end is gone dropped (the records of a returned channel), owed answers sent, releases,
        returned channels."""
        s = ctx.state
        s.members = {m for m in s.members if ctx.owns(m)}
        self.send_answers(ctx)
        self.release_keys(ctx)
        self.close_returned(ctx)

    # ---- what a state reads: pure lookups -----------------------------------------------------
    def answer_waiting(self, ctx: TransitionContext[RegistryState]) -> bool:
        """A forwarded answer waits unread: a ``reply`` on ``environment`` to a key in ``forwards``, or our own forward
        returned unread on ``environment``'s dual."""
        s, up = ctx.state, ctx.state.environment
        if up is None or not s.forwards:
            return False
        replies = [m for m in ctx.view.messages(up, P.Reply) if P.is_reply(m)] if ctx.owns(up) else []
        returned = [m for m in ctx.view.messages(up.dual, P.Call) if P.is_call(m)] if ctx.owns(up.dual) else []
        return any(m.key in s.forwards for m in [*replies, *returned])

    def returns_due(self, ctx: TransitionContext[RegistryState]) -> list[Endpoint]:
        """The ends RETURN gives back: retired ends nothing depends on, and those in ``returning``."""
        s = ctx.state
        retired = [e for e in sorted(s.retired, key=Endpoint.sort_key) if ctx.owns(e) and not self.depended(s, e)]
        return retired + [e for e in s.returning if ctx.owns(e) and e not in retired]

    def can_end(self, ctx: TransitionContext[RegistryState]) -> bool:
        s = ctx.state
        return s.stopping and not (s.members or s.forwards or s.offers or s.later) and self.quiet(ctx) and not self.unread(ctx)

    def next_phase(self, ctx: TransitionContext[RegistryState]) -> Phase:
        """The state that has work, in this order (registry.md II.5); SERVE when none has."""
        s = ctx.state
        if self.answer_waiting(ctx):
            return Phase.PASS_ON
        if any(j.req["op"] == "members" for j in s.later):
            return Phase.MEMBERS
        if self.returns_due(ctx):
            return Phase.RETURN
        if any(j.req["op"] == "migrateOut" for j in s.later):
            return Phase.OFFER
        if self.consent_due(ctx):
            return Phase.CONSENT
        if any(o.agreed for o in s.offers):
            return Phase.MOVE
        if self.can_end(ctx):
            return Phase.ENDING
        return Phase.SERVE

    @staticmethod
    def unread(ctx: TransitionContext[RegistryState]) -> bool:
        return any(ctx.view.unread(e) for e in ctx.view.endpoints)

    def consent_due(self, ctx: TransitionContext[RegistryState]) -> list[Consent]:
        return [k for k in ctx.state.consents if not k.sent and ctx.owns(k.to)]

    @state(Phase.SERVE)
    def serve(self, ctx: TransitionContext[RegistryState]):
        """Waits for: requests (``now``, filled only while SERVE runs). Sends: answers, looked-up ends, forwards
        upstream, children; C1 holds them with what was read; then K. Next: ``next_phase``; rests when it is SERVE."""
        s = ctx.state
        for job in sorted(s.now, key=lambda j: ORDER.get(j.req["op"], 1)):
            self.perform(ctx, job)
        s.now = []
        s.members = {m for m in s.members if ctx.owns(m)}
        ctx.commit()                        # C1: what belongs to the commit that read it
        self.upkeep(ctx)
        if (then := self.next_phase(ctx)) is not Phase.SERVE:
            ctx.enter(then)

    @state(Phase.PASS_ON)
    def pass_answers(self, ctx: TransitionContext[RegistryState]):
        """Waits for: a forwarded answer (``upstream``, filled only while PASS_ON runs). Sends: each passed on to its
        requester, with the end from above; an end with no requester given back. C1 holds the reads and the replies;
        then K. Next: SERVE."""
        s = ctx.state
        for a in s.upstream:
            self.pass_on(ctx, a.job, a.out)
        s.upstream = []
        self.close_returned(ctx)            # a requester that gave its end back: its channel goes with its forward
        ctx.commit()                        # C1
        self.upkeep(ctx)
        ctx.enter(Phase.SERVE)

    @state(Phase.MEMBERS)
    def answer_members(self, ctx: TransitionContext[RegistryState]):
        """Waits for: a ``members`` read (``later``). Sends: each answered from the member record of a committed view:
        C0 commits what the handlers read first, C1 the answers; then K. Next: SERVE."""
        s = ctx.state
        s.members = {m for m in s.members if ctx.owns(m)}
        ctx.commit()                        # C0: the notices read are in the record the answer lists
        for job in [j for j in s.later if j.req["op"] == "members"]:
            s.later.remove(job)
            self.perform(ctx, job)
        ctx.commit()                        # C1
        self.upkeep(ctx)
        ctx.enter(Phase.SERVE)

    @state(Phase.RETURN)
    def give_back_unused(self, ctx: TransitionContext[RegistryState]):
        """Waits for: an end nothing needs (``returns_due``): a retired end no name, admin, migration, environment or
        request depends on (R7), or one in ``returning``. Sends: each over itself, in one commit. Next: SERVE."""
        s = ctx.state
        self.upkeep(ctx)
        for e in self.returns_due(ctx):
            ctx.transfer(e, via=e)
        s.retired = {e for e in s.retired if ctx.owns(e)}
        s.returning = []
        ctx.enter(Phase.SERVE)

    @state(Phase.OFFER)
    def offer(self, ctx: TransitionContext[RegistryState]):
        """Waits for: a ``migrateOut`` in ``later``. Sends: per job, ``offer {mu, ep}`` on a new channel to the other
        Registry (or the refusal), one job a commit. Next: SERVE."""
        s = ctx.state
        self.upkeep(ctx)
        for job in [j for j in s.later if j.req["op"] == "migrateOut"]:
            s.later.remove(job)
            self.perform(ctx, job)
            ctx.commit()
        ctx.enter(Phase.SERVE)

    @state(Phase.CONSENT)
    def consent(self, ctx: TransitionContext[RegistryState]):
        """Waits for: an ``offer`` read (a ``Consent`` not sent). Sends: ``consent {mu, ep}`` for each, together, in
        one commit. Next: SERVE."""
        self.upkeep(ctx)
        for k in self.consent_due(ctx):
            ctx.send(k.to, P.Consent(k.mu, P.ref(k.member)))
            k.sent = True
        ctx.enter(Phase.SERVE)

    @state(Phase.MOVE)
    def move(self, ctx: TransitionContext[RegistryState]):
        """Waits for: a matching ``consent`` (an ``agreed`` offer). Sends: per member, ``migrated`` to its forwards,
        its end with ``moved``, the ``migrateOut`` answer, one member a commit. Next: SERVE."""
        s = ctx.state
        self.upkeep(ctx)
        for o in [o for o in s.offers if o.agreed]:
            self.detach(ctx, o)
            ctx.commit()
        ctx.enter(Phase.SERVE)

    @state(Phase.ENDING)
    def ending(self, ctx: TransitionContext[RegistryState]):
        """Waits for: stopping, no member, forward or offer, nothing outstanding. Sends: every end, over itself.
        Next: ENDED; SERVE if something came in meanwhile."""
        s = ctx.state
        self.upkeep(ctx)
        if s.later or s.members or s.forwards or s.offers or not self.quiet(ctx) or self.unread(ctx):
            return ctx.enter(Phase.SERVE)       # a request left unread here is read by SERVE
        self.give_back(ctx)
        ctx.enter(Phase.ENDED)

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[RegistryState]):
        """Waits for: no end in view. Then terminates."""
        if not ctx.view.endpoints:
            ctx.terminate()

    def depended(self, s, e) -> bool:
        """Whether an unregistered end is still needed: by a name, as an admin, migration or environment end, or by
        a request in progress (registry.md II.7)."""
        jobs = [*s.now, *s.later, *s.forwards.values(), *(a.job for a in s.answers)]
        return e in {x.end for x in s.table.values()} or e in s.admins or e in s.migration or e == s.environment \
            or any(j.via == e for j in jobs) or e in mentioned([j.req for j in jobs])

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
        e = ctx.state.table.get(job.req["name"])
        if e is None:
            return P.refused("not_found")
        if not ctx.owns(e.end) or ctx.owns(e.end.dual) or not ctx.owns(job.via):
            return P.refused("unavailable")     # the service has given its end back, or the requester is gone
        new = ctx.duplicate(e.end)
        ctx.transfer(new, via=job.via)
        return P.ok({"ep": P.ref(new)})

    def do_resolve(self, ctx: TransitionContext[RegistryState], job):
        s, name, budget = ctx.state, job.req["name"], job.req["budget"]
        if name in s.table or budget == 0 or not ctx.owns(s.environment):
            return self.do_lookup(ctx, job)
        key = self.call(ctx, s.environment, {"op": "resolve", "name": name, "budget": budget - 1}, "forward")
        s.forwards[key] = job

    def pass_on(self, ctx: TransitionContext[RegistryState], job, out):
        """One forwarded answer to its requester: the end from above transferred down; ``not_found`` looked up here
        again (a name registered while the question was out). An end nobody can take (the requester gone, or the
        answer unusable) goes back to the service it came from."""
        end = P.ep(P.ok_end(out))
        if not self.there(ctx, job.via):    # the requester is gone: nobody reads an answer
            if self.unnamed(ctx, end):
                ctx.transfer(end, via=end)
            return
        if end is not None and ctx.owns(end):
            ctx.transfer(end, via=job.via)
            out = P.ok({"ep": P.ref(end)})
        elif out == P.refused("not_found"):
            out = self.do_lookup(ctx, job)
        elif P.outcome(out) == "ok":
            out = P.refused("unavailable")
        self.reply(ctx, job, out)

    def do_grantAdmin(self, ctx: TransitionContext[RegistryState], job):
        mine = ctx.duplicate(job.via)
        ctx.state.admins.add(mine)
        return P.ok({"ep": P.ref(mine.dual)})

    def do_list(self, ctx: TransitionContext[RegistryState], job):
        """One page of the entries whose description has every key of ``filter``, by name (R1, R8)."""
        s, want, after = ctx.state, job.req.get("filter", {}), ""
        if "cursor" in job.req:
            version, _, after = job.req["cursor"].partition(":")
            if not version.isdigit():
                return P.refused("bad_request")
            if int(version) != s.version:
                return P.refused("cursor_stale")
        found = [[n, e.desc] for n, e in sorted(s.table.items()) if n > after
                 and all(k in d and d[k] == v for d in [e.desc or {}] for k, v in want.items())]
        n = Q.page(found, job.req.get("limit", 256), bounds.result() - 2 * bounds.SMALL)
        cut = n < len(found)
        return P.ok({"entries": found[:n], **({"next": f"{s.version}:{found[n - 1][0]}"} if cut else {})})

    def do_approve(self, ctx: TransitionContext[RegistryState], job):
        """The whole approved list, as version ``at``; an older or equal version changes nothing (R14)."""
        s, at = ctx.state, job.req["at"]
        if at > s.approved_at:
            s.approved, s.approved_at = sorted(set(job.req["types"])), at
        return P.ok({"at": s.approved_at})

    def do_members(self, ctx: TransitionContext[RegistryState], job):
        return P.ok({"members": [P.ref(m) for m in sorted(ctx.state.members, key=Endpoint.sort_key)]})

    def do_register(self, ctx: TransitionContext[RegistryState], job):
        name, end = job.req["name"], P.ep(job.req["ep"])
        if name in ctx.state.table or end is None or not ctx.owns(end):
            return P.refused("bad_register")
        ctx.state.table[name] = Entry(end, job.req.get("desc"))
        ctx.state.version += 1
        return P.ok()

    def do_unregister(self, ctx: TransitionContext[RegistryState], job):
        s = ctx.state
        e = s.table.pop(job.req["name"], None)
        if e is None:
            return P.refused("not_found")
        s.version += 1
        if ctx.owns(e.end) and all(o.end != e.end for o in s.table.values()):
            s.retired.add(e.end)            # given back after the commit, once nothing depends on it (R7)
        return P.ok()

    def do_create(self, ctx: TransitionContext[RegistryState], job):
        """The child, its channel and the ends it is given: one commit (C11.1)."""
        s, req = ctx.state, job.req
        name, type_, init, move = req["name"], req["type"], req["init"], req.get("move", [])
        if name in s.table:
            return P.refused("bad_create")
        if type_ not in s.approved:         # judged from committed state: alike on every Worker (D2)
            return P.refused("not_approved")
        if not known(type_):                # approved, and this Worker has no descriptor: another serves it
            raise NotHere(f"no descriptor of {type_} here")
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
        s.version += 1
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
        kept = {n: e for n, e in s.table.items() if e.end != o.member}
        s.version += len(kept) != len(s.table)
        s.table = kept
        s.members.discard(o.member)
        s.admins.discard(o.member)
        ctx.transfer(o.member, via=o.to)
        ctx.send(o.to, P.Moved(o.mu, P.ref(o.member)))
        self.reply(ctx, o.job, P.ok())

    def closed(self, s, ends):
        super().closed(s, ends)
        s.record = [a for a in s.record if a.job.via not in ends]
        s.admins, s.members, s.migration, s.retired = (x - ends for x in (s.admins, s.members, s.migration, s.retired))
        s.returning = [e for e in s.returning if e not in ends]
