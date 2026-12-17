"""The registry (Core C5, C6; SEL5): a table of names to endpoints.

``lookup(name)`` gives the requester a new endpoint to the named service: a ``dup`` across the
entry (the service gets one end), the other end transferred to the requester with the reply, in one
commit (R-5). A lookup is never more than that: a registry knows nothing of the services it lists.
Scoped access (a Workspace scope, an Auth binding) is made only by the service itself and passed on
by whoever holds it (SEL11, SEL18 item 9), never through a registry.

``resolve(name, budget)`` is ``lookup`` that, for a name not in the table, forwards upstream to the
environment registry with ``budget − 1`` (SEL5.3): never with budget 0, never without an
environment (``Fwd = ⊥``), and never after a local refusal. Each forward is a keyed call of its own,
so outstanding forwards are answered in any order. ``list`` gives the names; ``register(name, ep)``
through an admin end adds an entry for an endpoint transferred in the same commit (C3.3);
``grantAdmin`` through an admin end gives the requester a new admin end (Mgmt grows only so).

**In the commit that reads it** (``Relay``, the first rule in order). A forward is written in the
commit that reads its ``resolve``, an upstream answer is passed on in the commit that reads it, and
``grantAdmin`` is served in the commit that reads it (SEL5.3 ``ForwardRuleIn``, ``ReadsUpstreamBinding``;
SEL5.2 ``GrantsAdmin``). One transition does all of these that a commit's intake gave, so none is
left for a later commit. An upstream ``not_found`` for a name registered here meanwhile is answered
from the table, never passed on (``ResolveResult``: ``notFound`` only for a name with no entry).

``create(name, type, init, move?)`` through an admin end (Core C11.1 Create, the E1 environment):
one commit spawns the child in ``init`` and records the parent's end as ``D(name)``. In ``init``,
the text ``"$self"`` stands for the child's end of the new channel, and ``"$grant:<entry>"`` for an
end of an entry given to the child in the same commit: a new end by ``dup``, or, for the entries
named in ``move``, the entry's own end, removed from the table (a scoped or admin end is moved,
never duplicated: a duplicate would carry no scope). ``desc`` gives the entry a description; ``mig``
marks the parent's end as a migration end (MigAllow).

**Descriptions and listing (SEL8, D1).** ``Δ`` (``desc``) maps names to descriptions;
``list(filter)`` answers every ``(n, Δ⊥(n))`` of the table whose description has every key/value of
the filter (``{}``: all), sound and complete over the table committed with the reply.

``unregister(name)`` through an admin end removes ``D(name)`` and ``Δ(name)``; the endpoint stays
owned (kept in ``retired``): unregister is not Stop and not revocation. ``members`` through an
admin end answers the member record ``M``.

**Keyed record** (docs/plans/sel-target.md §8.2 (4)): ``create``, ``register``, ``unregister`` and
``grantAdmin`` are recorded by ``(end, key)`` with their answers. A repeated call with the same
request gets the recorded answer and has no second effect (no second child, entry or admin end;
an end the answer names is not transferred again); the same key with another request is refused
``conflict``.

**Member record (SEL5.4).** ``M`` (``members``): an end is added only in a commit that reads a
``member`` notice through it, or by an Attach of a migration; removed on ``leave``, by Detach, or
when the registry no longer owns it.

**Member migration (SEL5.5).** ``migrateOut(ep, to)`` through an admin end, for a member end ``ē``
and a migration end ``q`` (the entry ``to``): Offer ``offer(μ, ē)`` on ``q`` (μ: a channel allocated
in the offer's commit); the target, reading through a migration end, records and writes
``consent(μ, ē)``; on the consent, one commit answers every accepted request of the member and
every forward it asked for, removes ``ē`` from every alias, description, member record and admin
end, transfers ``ē`` over ``q`` and writes ``moved(μ, ē)``; the target, reading ``moved`` for a
recorded consent and owning ``ē``, attaches it. Offers through other ends are ignored. A registry is
never a member (it writes no ``member`` notice: ``uses_env`` is false), so no registry is offered
(registry migration is deferred, SEL5.5). Only ``detach`` transfers a member end: ``create`` refuses
to ``move`` one, and a stopping registry gives its ends back in a commit after the last member left.

**Construction** (construction-review.md R3). The requests are a keyed machine over
``work[(end, key)].status``: a call of a known operation is admitted ``ABSENT → accepted`` (a
refusal at intake — ``not_admin``, ``bad_request``, ``unknown_op`` — is answered without a
record; a second call with the same end and key stays unread while the first is in progress).
The oldest accepted request is served next, by the transition of its operation: ``repeat`` (a
recorded request), ``query`` (``lookup``, ``resolve`` found or refused, ``list``, ``members``),
``change`` (``register``, ``unregister``, ``create``), ``offer`` (``accepted → offered``). What
``Relay`` serves has statuses of its own, which no commit leaves behind: ``asked`` (a ``resolve``
to forward: ``→ forwarded``), ``answered`` (its upstream answer read) and ``granting`` (a
``grantAdmin``). A consent moves an offer ``offered → consented`` and ``detach`` completes it.
Consents this registry gives are ``due → sent``.
"""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, OWN, Endpoint, Fragment, Keyed, handle, invariant, transition
from entelia import packages
from entelia.initialization import InitError
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.base import Standard, StdState, job_id, keep, recorded
from entelia_std.fragments import Answers, Caller, Invalid, Returned, Server

def known(type_: Any) -> bool:
    """A program type some package known here has (its code need not be installed here)."""
    try:
        return isinstance(type_, str) and packages.spec(type_) is not None
    except packages.PackageError:
        return False


SELF_PLACEHOLDER = {"chan": {"init": 0}, "sign": "+"}  # any reference: only the shape is checked
RECORDED = ("register", "unregister", "grantAdmin", "create")  # effectful: kept in the keyed record
ADMIN_OPS = ("register", "unregister", "grantAdmin", "create", "migrateOut", "members")
OPS = {"lookup", "list", "resolve", *ADMIN_OPS}


def forwarded_are_outstanding(s: Any) -> bool:
    """Every forwarded request has exactly one outstanding forward."""
    return {job_id(j) for j in s.work if j["status"] == "forwarded"} == \
        {k["job"] for k in s.calls if k["purpose"] == "forward"}


def idle_for_return(g: Any) -> bool:
    """No member, no work, no returned channel still open."""
    s = g.state
    return not s.members and not s.work and not s.calls and not s.answers \
        and not any(e.dual in g.view.endpoints for e in g.view.endpoints)


def head(g: Any) -> dict | None:
    """The oldest accepted request."""
    return next((j for j in g.state.work if j["status"] == "accepted"), None)


def head_is(*ops: str, also: Any = None) -> Any:
    def guard(g: Any) -> bool:
        j = head(g)
        return j is not None and j["req"]["op"] in ops and (also is None or also(g, j))
    return guard


def forwards(c: Any, req: dict) -> bool:
    """A ``resolve`` of a name not in the table, with budget left and an environment owned
    (``Fwd``), decided when it is read."""
    return req["op"] == "resolve" and isinstance(req.get("name"), str) and entry(c.state, req["name"]) is None \
        and req["budget"] > 0 and c.owns(P.ep(P.env_ref(c.state.env)))


def entry(s: Any, name: Any) -> list | None:
    return next((e for e in s.D if e[0] == name), None) if isinstance(name, str) else None


def _placeholders(v: Any) -> set[str]:
    if isinstance(v, str) and v.startswith("$grant:"):
        return {v[len("$grant:"):]}
    if isinstance(v, dict):
        return set().union(*(_placeholders(w) for w in v.values())) if v else set()
    if isinstance(v, list):
        return set().union(*(_placeholders(w) for w in v)) if v else set()
    return set()


def _subst(v: Any, given: dict, me: Any) -> Any:
    if v == "$self":
        return me
    if isinstance(v, str) and v.startswith("$grant:"):
        return given[v[len("$grant:"):]]
    if isinstance(v, dict):
        return {k: _subst(w, given, me) for k, w in v.items()}
    if isinstance(v, list):
        return [_subst(w, given, me) for w in v]
    return v


class RegistryState(StdState):
    format: int = 2
    D: list[list] = []  # [name, end, "dup"]
    admins: list[Endpoint] = []
    desc: dict = {}  # Δ: name → description
    members: list[Endpoint] = []  # M (SEL5.4)
    mig: list[Endpoint] = []  # migration ends (MigAllow)
    offers: list[list] = []  # [μ, member end, migration end, request id]: offers made, awaiting consent
    consents: list[list] = []  # [μ, member end, migration end, "due" | "sent"]: consents given, awaiting moved
    retired: list[Endpoint] = []  # ends of unregistered names: still owned (not Stop, not revocation)
    record: list[list] = []  # [end, key, request, answer] of the RECORDED requests
    changed: bool = False  # M changed by what a commit read: what needs M in the view waits for the next one
    closing: str | None = None  # None, "stopping" (asked through an admin end), "ended" (ends returned)
    omit_defaults = (*StdState.omit_defaults, "closing", "changed")


NOW = ("asked", "answered", "granting")  # served by ``Relay`` in the commit that gave them


class Relay(Fragment):
    """What SEL5.2 and SEL5.3 tie to the commit of a read, all of it in one transition, before any
    other rule of the registry."""

    writes = ("work", "admins", "record", "ctr", "calls", "released", "owed")

    @transition(moves={"work": [("asked", "forwarded"), ("answered", ABSENT), ("granting", ABSENT)]},
                when=lambda g: any(j["status"] in NOW for j in g.state.work))
    def relay(self, tx: Any) -> None:
        for job in [j for j in tx.state.work if j["status"] in NOW]:
            if job["status"] == "asked":
                send_forward(tx, job)
                continue
            tx.state.work.remove(job)
            if job["status"] == "answered":
                pass_on(tx, job)
            else:
                grant_admin(tx, job)


def send_forward(tx: Any, job: dict) -> None:
    """Upstream to the environment registry with ``budget − 1``: a keyed call of its own."""
    job["status"] = "forwarded"
    req = job["req"]
    Caller.send(tx, P.env_ref(tx.state.env), {"op": "resolve", "name": req["name"], "budget": req["budget"] - 1},
                "forward", job=job_id(job))


def pass_on(tx: Any, job: dict) -> None:
    """The upstream answer passed on: its end transferred to the requester with the reply, or
    its refusal."""
    out, via = job["out"], P.ep(job["via"])
    d = P.ep(P.ok_end(out))
    if P.outcome(out) == "ok" and tx.owns(d):
        if tx.owns(via):
            tx.xfer(d, via)
            Answers.reply(tx, job, P.ok({"ep": P.ref(d)}))
    elif out == P.refused("not_found") and entry(tx.state, job["req"]["name"]) is not None:
        bind_entry(tx, job)  # registered here since it was asked
    else:
        Answers.reply(tx, job, P.refused(out["refused"] if P.outcome(out) == "refused" else
                                         "unavailable" if P.outcome(out) == "ok" else "uncertain"))


def grant_admin(tx: Any, job: dict) -> None:
    via = P.ep(job["via"])
    if tx.owns(via):
        f = tx.dup(via)
        tx.state.admins.append(f)
        settle(tx, job, P.ok({"ep": P.ref(f.dual)}))


def bind_entry(tx: Any, job: dict) -> None:
    """A new end to the service the table names: a ``dup`` across the entry, transferred to the
    requester with the reply, in one commit (R-5)."""
    e, via = entry(tx.state, job["req"].get("name")), P.ep(job["via"])
    if e is None:
        return Answers.reply(tx, job, P.refused("not_found"))
    if not tx.owns(P.ep(e[1])):  # an entry whose end is gone: the name is not free, so not "not_found"
        return Answers.reply(tx, job, P.refused("unavailable"))
    if tx.owns(via):
        f = tx.dup(P.ep(e[1]))
        tx.xfer(f, via)
        Answers.reply(tx, job, P.ok({"ep": P.ref(f)}))


def settle(tx: Any, job: dict, out: dict) -> None:
    """Answers ``job``; a RECORDED request's answer is kept in the keyed record."""
    if job["req"]["op"] in RECORDED:
        keep(tx.state.record, job, {**out})
    Answers.reply(tx, job, out)


class Registry(Standard):
    type = "std.registry"
    State = RegistryState
    uses_env = False  # the environment is given at creation (E1/E2), never delivered later
    keyed = (Keyed("work", status="status", key=job_id),)
    fragments = (Relay, Server(OPS), OWN, Caller, Returned(("record",)), Invalid)

    def answer_bytes(self, req: dict) -> int:
        """An end, or ok; a listing takes more."""
        return bounds.result() if req.get("op") in ("list", "members") else bounds.SMALL

    entry = staticmethod(entry)
    settle = staticmethod(settle)

    @invariant(reads=("work", "calls"))
    def forwards_outstanding(self, s: RegistryState) -> bool:
        return forwarded_are_outstanding(s)

    @staticmethod
    def refusal(c: Any, req: dict) -> str | None:
        """``Acc`` at intake: ``None`` admits."""
        if req["op"] == "resolve":
            b = req.get("budget")
            return None if isinstance(b, int) and not isinstance(b, bool) and b >= 0 else "bad_request"
        if req["op"] in ADMIN_OPS:
            return None if c.via in c.state.admins else "not_admin"
        return None


    # ---- intake -----------------------------------------------------------------------------------

    @handle(P.Call, moves={"work": [(ABSENT, "accepted"), (ABSENT, "asked"), (ABSENT, "granting")]},
            when=lambda c, m: P.is_call(m) and m.req["op"] in OPS
            and all(job_id(j) != job_id({"via": P.ref(c.via), "key": m.key}) for j in c.state.work))
    def take_call(self, c: Any, m: P.Call) -> None:
        why = self.refusal(c, m.req)
        if why is not None:
            Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused(why))
            return
        job = {"via": P.ref(c.via), "key": m.key, "req": m.req}
        status = "asked" if forwards(c, m.req) else "accepted"
        if m.req["op"] == "grantAdmin" and recorded(c.state.record, job) is None:
            status = "granting"
        c.state.work.append({**job, "status": status})

    # ---- serving the oldest accepted request ------------------------------------------------------

    @transition(moves={"work": [("accepted", ABSENT)]},
                when=head_is(*RECORDED, also=lambda g, j: recorded(g.state.record, j) is not None))
    def repeat(self, tx: Any) -> None:
        """A recorded request again: the recorded answer for the same request, ``conflict`` for
        another; no second effect, and an end the answer names is not transferred again."""
        job = self.done(tx)
        r = recorded(tx.state.record, job)
        Answers.reply(tx, job, r[3] if r[2] == job["req"] else P.refused("conflict"))

    @transition(moves={"work": [("accepted", ABSENT)]},
                when=head_is("lookup", "resolve", "list", "members",
                             also=lambda g, j: j["req"]["op"] != "members" or not g.state.changed))
    def query(self, tx: Any) -> None:
        job = self.done(tx)
        op = job["req"]["op"]
        if op == "list":
            self.listing(tx, job)
        elif op == "members":
            Answers.reply(tx, job, P.ok({"members": [P.ref(m) for m in tx.state.members]}))
        else:
            bind_entry(tx, job)

    @transition(when=lambda g: g.state.changed and (head_is("members")(g) or g.state.closing == "stopping" and idle_for_return(g)))
    def members_committed(self, tx: Any) -> None:
        """The member record this commit leaves is in the view of the next one: there ``members``
        answers it (``MembersResult``), and a stopping registry whose last member left gives its
        ends back (``DetachTransfer``: none of them a member's in that view)."""
        tx.state.changed = False

    @transition(moves={"work": [("accepted", ABSENT)]},
                when=head_is(*RECORDED, also=lambda g, j: recorded(g.state.record, j) is None))
    def change(self, tx: Any) -> None:
        job = self.done(tx)
        {"register": self.register, "unregister": self.unregister, "create": self.create}[job["req"]["op"]](tx, job)

    @transition(moves={"work": [("accepted", "offered"), ("accepted", ABSENT)]}, when=head_is("migrateOut"))
    def offer(self, tx: Any) -> None:
        self.migrate_out(tx, head(tx))

    @staticmethod
    def done(tx: Any) -> dict:
        job = head(tx)
        tx.state.work.remove(job)
        return job

    # ---- forwards ---------------------------------------------------------------------------------

    @handle(P.Reply, moves={"work": [("forwarded", "answered")]}, when=Caller.replies("forward"))
    def forward_answered(self, c: Any, m: P.Reply) -> None:
        """Passed on by ``Relay`` in this commit."""
        call = Caller.take(c, m)
        job = next(j for j in c.state.work if job_id(j) == call["job"])
        job.update(status="answered", out=m.out)

    # ---- the table (SEL5, SEL8) -----------------------------------------------------------------

    def listing(self, tx: Any, job: dict) -> None:
        f, s = job["req"].get("filter", {}), tx.state
        if not isinstance(f, dict):
            return Answers.reply(tx, job, P.refused("bad_request"))

        def matches(d: Any) -> bool:
            return all(isinstance(d, dict) and d.get(k) == v for k, v in f.items())

        listing = [[e[0], s.desc.get(e[0])] for e in sorted(s.D) if matches(s.desc.get(e[0]))]
        Answers.reply(tx, job, P.ok({"entries": listing}))

    def register(self, tx: Any, job: dict) -> None:
        req, s = job["req"], tx.state
        name, e = req.get("name"), req.get("ep")
        if not isinstance(name, str) or not tx.owns(P.ep(e)) or self.entry(s, name) is not None:
            return self.settle(tx, job, P.refused("bad_register"))
        s.D.append([name, e, "dup"])
        if "desc" in req:
            s.desc[name] = req["desc"]
        self.settle(tx, job, P.ok())

    def unregister(self, tx: Any, job: dict) -> None:
        s = tx.state
        e = self.entry(s, job["req"].get("name"))
        if e is None:
            return self.settle(tx, job, P.refused("not_found"))
        s.D.remove(e)
        s.desc.pop(e[0], None)
        end = P.ep(e[1])
        if tx.owns(end) and all(d[1] != e[1] for d in s.D):  # an alias may still name it
            s.retired.append(end)
        self.settle(tx, job, P.ok())

    def create(self, tx: Any, job: dict) -> None:
        req, s = job["req"], tx.state
        name, type_, init = req.get("name"), req.get("type"), req.get("init", {})
        move = req.get("move", [])
        if not isinstance(name, str) or self.entry(s, name) is not None or not known(type_) \
                or not isinstance(init, dict) or not isinstance(move, list):
            return self.settle(tx, job, P.refused("bad_create"))
        wanted = sorted(_placeholders(init))
        entries = {n: self.entry(s, n) for n in wanted}
        if any(e is None or not tx.owns(P.ep(e[1])) for e in entries.values()) or not set(move) <= set(wanted):
            return self.settle(tx, job, P.refused("bad_grant"))
        if any(P.ep(entries[n][1]) in s.members for n in move):  # only ``detach`` transfers a member end (SEL5.5)
            return self.settle(tx, job, P.refused("bad_grant"))
        try:  # the child's initial state, from its descriptor or its code (worker-package.md §5)
            packages.initial_payload(type_, _subst(init, {n: SELF_PLACEHOLDER for n in wanted}, SELF_PLACEHOLDER))
        except (InitError, packages.PackageError):
            return self.settle(tx, job, P.refused("bad_init"))
        via = P.ep(job["via"])
        if not tx.owns(via):
            return
        given = {n: entries[n][1] if n in move else P.ref(tx.dup(P.ep(entries[n][1]))) for n in wanted}
        q = tx.spawn(type_, lambda ends: _subst(init, given, P.ref(ends.spawn)))  # InitLinked: its own ends
        for g in given.values():
            tx.xfer(P.ep(g), q)
        self.settle(tx, job, P.ok())
        s.D = [d for d in s.D if d[0] not in move] + [[name, P.ref(q), "dup"]]
        s.desc = {k: v for k, v in s.desc.items() if k not in move}
        if "desc" in req:
            s.desc[name] = req["desc"]
        if req.get("mig"):
            s.mig.append(q)

    # ---- Ending (agent.md §5.7: a subagent's own registry) ------------------------------------------

    @handle(P.Stop, when=lambda c, m: c.via in c.state.admins and c.state.closing is None)
    def take_stop(self, c: Any, m: P.Stop) -> None:
        """``stop`` through an admin end (C3.5 X2): the registry ends once nothing is left to do."""
        c.state.closing = "stopping"

    @transition(when=lambda g: g.state.closing == "stopping" and idle_for_return(g) and not g.state.changed)
    def give_back(self, tx: Any) -> None:
        """No member, no work, no returned channel still open: every end goes back to the owner of
        its dual (``xfer e e``, as an Agent's Ending): each service closes its returned channel,
        and the admin gets its spawn end back."""
        for e in list(tx.view.endpoints):
            tx.xfer(e, e)
        tx.state.closing = "ended"

    @transition(when=lambda g: g.state.closing == "ended" and not g.view.endpoints)
    def end(self, tx: Any) -> None:
        tx.terminate()

    # ---- member record and migration (SEL5.4, SEL5.5) ---------------------------------------------

    @handle(P.Member)
    def take_member(self, c: Any, m: P.Member) -> None:
        if c.via not in c.state.members:
            c.state.members.append(c.via)
            c.state.changed = True

    @handle(P.Leave)
    def take_leave(self, c: Any, m: P.Leave) -> None:
        if c.via in c.state.members:
            c.state.members.remove(c.via)
            c.state.changed = True

    @handle(P.Offer, when=lambda c, m: c.via in c.state.mig and P.ep(m.ep) is not None and isinstance(m.mu, dict))
    def take_offer(self, c: Any, m: P.Offer) -> None:
        s = c.state
        if not any(k[0] == m.mu for k in s.consents):
            s.consents.append([m.mu, m.ep, P.ref(c.via), "due"])

    @handle(P.Consent, moves={"work": [("offered", "consented")]})
    def take_consent(self, c: Any, m: P.Consent) -> None:
        for o in c.state.offers:
            if o[0] == m.mu and o[1] == m.ep and o[2] == P.ref(c.via):
                for j in c.state.work:
                    if job_id(j) == o[3] and j["status"] == "offered":
                        j["status"] = "consented"

    @handle(P.Moved)
    def take_moved(self, c: Any, m: P.Moved) -> None:
        s = c.state
        for k in s.consents:
            if k[0] == m.mu and k[1] == m.ep and k[2] == P.ref(c.via) and c.owns(P.ep(k[1])):
                s.consents.remove(k)
                s.members.append(P.ep(k[1]))
                s.changed = True
                return

    def migrate_out(self, tx: Any, job: dict) -> None:
        req, s = job["req"], tx.state
        e, to = req.get("ep"), self.entry(s, req.get("to"))
        member = P.ep(e)
        if member not in s.members or not tx.owns(member) or to is None or P.ep(to[1]) not in s.mig \
                or not tx.owns(P.ep(to[1])):
            s.work.remove(job)
            return Answers.reply(tx, job, P.refused("bad_migration"))
        q = P.ep(to[1])
        mu = tx.dup(q).chan.to_json()  # a fresh migration id: the channel allocated here
        tx.send(q, P.Offer(mu=mu, ep=e))
        job["status"] = "offered"
        s.offers.append([mu, e, to[1], job_id(job)])

    @transition(when=lambda g: any(k[3] == "due" for k in g.state.consents))
    def send_consent(self, tx: Any) -> None:
        k = next(k for k in tx.state.consents if k[3] == "due")
        k[3] = "sent"
        if tx.owns(P.ep(k[2])):
            tx.send(P.ep(k[2]), P.Consent(mu=k[0], ep=k[1]))

    @transition(moves={"work": [(st, ABSENT) for st in ("consented", "accepted", "forwarded", "offered")]},
                when=lambda g: any(j["status"] == "consented" for j in g.state.work))
    def detach(self, tx: Any) -> None:
        """On the consent: every accepted request of the member and every forward it asked for
        answered, ``ē`` removed from every alias, description, member record and admin end,
        transferred over ``q``, and ``moved`` written."""
        s = tx.state
        job = next(j for j in s.work if j["status"] == "consented")
        s.work.remove(job)
        mu, e, q, _ = next(o for o in s.offers if o[3] == job_id(job))
        s.offers = [o for o in s.offers if o[0] != mu]
        member, q = P.ep(e), P.ep(q)
        if not tx.owns(member) or not tx.owns(q):
            return
        theirs = [w for w in s.work if w["via"] == e]
        s.calls = [k for k in s.calls if not (k["purpose"] == "forward" and any(job_id(w) == k["job"] for w in theirs))]
        s.desc = {n: v for n, v in s.desc.items() if all(d[0] != n or d[1] != e for d in s.D)}
        s.D = [d for d in s.D if d[1] != e]
        s.members = [m for m in s.members if m != member]
        s.admins = [a for a in s.admins if a != member]
        s.work = [w for w in s.work if w["via"] != e]
        for w in theirs:  # its requests are answered now, before it goes
            Answers.reply(tx, w, P.refused("migrated"))
        for a in [a for a in s.answers if a["via"] == e]:  # refusals decided at intake, written before it goes
            Answers.reply(tx, a, a["out"])
        s.answers = [a for a in s.answers if a["via"] != e]
        tx.xfer(member, q)
        tx.send(q, P.Moved(mu=mu, ep=e))
        Answers.reply(tx, job, P.ok())

    @transition(when=lambda g: any(not g.owns(m) for m in g.state.members))
    def forget_lost_members(self, tx: Any) -> None:
        tx.state.members = [m for m in tx.state.members if tx.owns(m)]
