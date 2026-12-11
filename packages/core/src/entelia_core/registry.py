"""The registry (Core C5, C6; SEL5): a table of names to endpoints.

``lookup(name)`` gives the requester a new endpoint to the named service:

- ``dup`` entries: a ``dup`` across the entry (the service gets one end), the other end transferred
  to the requester with the reply, in one commit;
- ``derive`` entries (scoped or principal-bound services: Workspace, Auth): a ``derive`` call to the
  service through the entry, whose reply carries a new end **the service** made and recorded with
  the entry's scope (SEL11 fail-closed: a duplicated end would have no scope); that end is then
  transferred to the requester with the reply.

``resolve(name, budget)`` is ``lookup`` that, for a name not in the table, forwards upstream to the
environment registry with ``budget − 1`` (SEL5.3): never with budget 0, never without an
environment (``Fwd = ⊥``), and never after a local refusal. Each forward is a keyed call of its own,
so outstanding forwards are answered in any order. ``list`` gives the names; ``register(name, ep)``
through an admin end adds an entry for an endpoint transferred in the same commit (C3.3);
``grantAdmin`` through an admin end gives the requester a new admin end (Mgmt grows only so).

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
recorded consent and owning ``ē``, attaches it. Offers through other ends are ignored.
"""

from __future__ import annotations

from typing import Any

from entelia import Endpoint, handle, transition
from entelia_sel import protocol as P
from entelia_sel.base import Std, StdState, keep, repeated
from entelia.packages import installed_type

SELF_PLACEHOLDER = {"chan": {"init": 0}, "sign": "+"}  # any reference: only the shape is checked
RECORDED = ("register", "unregister", "grantAdmin", "create")  # effectful: kept in the keyed record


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
    D: list[list] = []  # [name, end, "dup" | "derive"]
    admins: list[Endpoint] = []
    desc: dict = {}  # Δ: name → description
    members: list[Endpoint] = []  # M (SEL5.4)
    mig: list[Endpoint] = []  # migration ends (MigAllow)
    offers: list[list] = []  # [μ, member end, migration end, job]: offers made, awaiting consent
    consents: list[list] = []  # [μ, member end, migration end]: consents given, awaiting moved
    retired: list[Endpoint] = []  # ends of unregistered names: still owned (not Stop, not revocation)
    record: list[list] = []  # [end, key, request, answer] of the RECORDED requests


class Registry(Std):
    type = "std.registry"
    State = RegistryState
    uses_env = False  # the environment is given at creation (E1/E2), never delivered later

    @staticmethod
    def entry(s: RegistryState, name: Any) -> list | None:
        return next((e for e in s.D if e[0] == name), None) if isinstance(name, str) else None

    def accept(self, c: Any, req: dict) -> str | None:
        op = req["op"]
        if op in ("lookup", "list"):
            return None
        if op == "resolve":
            b = req.get("budget")
            return None if isinstance(b, int) and not isinstance(b, bool) and b >= 0 else "bad_request"
        if op in ("register", "unregister", "grantAdmin", "create", "migrateOut", "members"):
            return None if c.via in c.state.admins else "not_admin"
        return "unknown_op"

    def serve(self, tx: Any, job: dict) -> None:
        op = job["req"]["op"]
        if op in RECORDED and repeated(tx, job, tx.state.record):
            return
        if op == "list":
            self.listing(tx, job)
        elif op == "members":
            self.answer(tx, job, P.ok({"members": [P.ref(m) for m in tx.state.members]}))
        elif op == "unregister":
            self.unregister(tx, job)
        elif op == "register":
            self.register(tx, job)
        elif op == "grantAdmin":
            self.grant_admin(tx, job)
        elif op == "create":
            self.create(tx, job)
        elif op == "migrateOut":
            self.migrate_out(tx, job)
        else:
            self.lookup(tx, job)

    # ---- the table (SEL5, SEL8) -----------------------------------------------------------------

    def listing(self, tx: Any, job: dict) -> None:
        f, s = job["req"].get("filter", {}), tx.state
        if not isinstance(f, dict):
            return self.answer(tx, job, P.refused("bad_request"))

        def matches(d: Any) -> bool:
            return all(isinstance(d, dict) and d.get(k) == v for k, v in f.items())

        listing = [[e[0], s.desc.get(e[0])] for e in sorted(s.D) if matches(s.desc.get(e[0]))]
        self.answer(tx, job, P.ok({"entries": listing}))

    def settle(self, tx: Any, job: dict, out: dict) -> None:
        """Answers ``job``; a RECORDED request's answer is kept in the keyed record."""
        if job["req"]["op"] in RECORDED:
            keep(tx.state.record, job, out)
        self.answer(tx, job, out)

    def register(self, tx: Any, job: dict) -> None:
        req, s = job["req"], tx.state
        name, e = req.get("name"), req.get("ep")
        if not isinstance(name, str) or not tx.owns(P.ep(e)) or self.entry(s, name) is not None:
            return self.settle(tx, job, P.refused("bad_register"))
        s.D.append([name, e, req.get("mode", "dup")])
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

    def grant_admin(self, tx: Any, job: dict) -> None:
        via = P.ep(job["via"])
        if tx.owns(via):
            f = tx.dup(via)
            tx.state.admins.append(f)
            self.settle(tx, job, P.ok({"ep": P.ref(f.dual)}))

    def lookup(self, tx: Any, job: dict) -> None:
        """``lookup`` and ``resolve``: a new end to the named service, or a forward upstream."""
        req, s = job["req"], tx.state
        e = self.entry(s, req.get("name"))
        if e is None and req["op"] == "resolve":
            up = P.ep(P.env_ref(s.env))
            if req["budget"] == 0 or not tx.owns(up):
                return self.answer(tx, job, P.refused("not_found"))
            return self.send_call(tx, up, {"op": "resolve", "name": req.get("name"), "budget": req["budget"] - 1},
                                  job=job)
        if e is None or not tx.owns(P.ep(e[1])):
            return self.answer(tx, job, P.refused("not_found"))
        via = P.ep(job["via"])
        if not tx.owns(via):
            return
        if e[2] == "derive":
            return self.send_call(tx, e[1], {"op": "derive"}, job=job)
        f = tx.dup(P.ep(e[1]))
        tx.xfer(f, via)
        self.answer(tx, job, P.ok({"ep": P.ref(f)}))

    def on_reply(self, c: Any, call: dict, m: P.Reply) -> None:
        """The answer to a forward or a ``derive``: queued, to be given or refused by a transition."""
        job = call.get("job")
        if job is None:
            return
        end = P.ok_end(m.out)
        if P.outcome(m.out) != "ok" or not c.owns(P.ep(end)):
            why = m.out.get("refused", "uncertain") if call["req"]["op"] == "resolve" else "derive_failed"
            c.state.work.append({**job, "out": P.refused(why)})
        else:
            c.state.work.append({**job, "give": end})

    def create(self, tx: Any, job: dict) -> None:
        req, s = job["req"], tx.state
        name, program, init = req.get("name"), installed_type(req.get("type")), req.get("init", {})
        move = req.get("move", [])
        if not isinstance(name, str) or self.entry(s, name) is not None or program is None \
                or not isinstance(init, dict) or not isinstance(move, list):
            return self.settle(tx, job, P.refused("bad_create"))
        wanted = sorted(_placeholders(init))
        entries = {n: self.entry(s, n) for n in wanted}
        if any(e is None or not tx.owns(P.ep(e[1])) for e in entries.values()) or not set(move) <= set(wanted):
            return self.settle(tx, job, P.refused("bad_grant"))
        try:  # the child's initial state must be one of its program's (checked again in the commit)
            child = program()
            child.initial_state(child.initial(**_subst(init, {n: SELF_PLACEHOLDER for n in wanted}, SELF_PLACEHOLDER)))
        except Exception:  # noqa: BLE001
            return self.settle(tx, job, P.refused("bad_init"))
        via = P.ep(job["via"])
        if not tx.owns(via):
            return
        given = {n: entries[n][1] if n in move else P.ref(tx.dup(P.ep(entries[n][1]))) for n in wanted}
        q = tx.spawn(program, lambda ends: program().initial(**_subst(init, given, P.ref(ends.spawn))))
        for g in given.values():
            tx.xfer(P.ep(g), q)
        self.settle(tx, job, P.ok())
        s.D = [d for d in s.D if d[0] not in move] + [[name, P.ref(q), req.get("mode", "dup")]]
        s.desc = {k: v for k, v in s.desc.items() if k not in move}
        if "desc" in req:
            s.desc[name] = req["desc"]
        if req.get("mig"):
            s.mig.append(q)

    # ---- member record and migration (SEL5.4, SEL5.5) ---------------------------------------------

    @handle(P.Member)
    def take_member(self, c: Any, m: P.Member) -> None:
        if c.via not in c.state.members:
            c.state.members.append(c.via)

    @handle(P.Leave)
    def take_leave(self, c: Any, m: P.Leave) -> None:
        c.state.members = [e for e in c.state.members if e != c.via]

    @handle(P.Offer, when=lambda c, m: c.via in c.state.mig and P.ep(m.ep) is not None and isinstance(m.mu, dict))
    def take_offer(self, c: Any, m: P.Offer) -> None:
        s = c.state
        if not any(k[0] == m.mu for k in s.consents):
            s.consents.append([m.mu, m.ep, P.ref(c.via)])
            s.work.append({"consent": [m.mu, m.ep, P.ref(c.via)]})

    @handle(P.Consent)
    def take_consent(self, c: Any, m: P.Consent) -> None:
        for o in c.state.offers:
            if o[0] == m.mu and o[1] == m.ep and o[2] == P.ref(c.via):
                c.state.work.append({"detach": o})

    @handle(P.Moved)
    def take_moved(self, c: Any, m: P.Moved) -> None:
        s = c.state
        for k in s.consents:
            if k[0] == m.mu and k[1] == m.ep and k[2] == P.ref(c.via) and c.owns(P.ep(k[1])):
                s.consents.remove(k)
                s.members.append(P.ep(k[1]))
                return

    def migrate_out(self, tx: Any, job: dict) -> None:
        req, s = job["req"], tx.state
        e, to = req.get("ep"), self.entry(s, req.get("to"))
        member = P.ep(e)
        if member not in s.members or not tx.owns(member) or to is None or P.ep(to[1]) not in s.mig \
                or not tx.owns(P.ep(to[1])):
            return self.answer(tx, job, P.refused("bad_migration"))
        q = P.ep(to[1])
        mu = tx.dup(q).chan.to_json()  # a fresh migration id: the channel allocated here
        tx.send(q, P.Offer(mu=mu, ep=e))
        s.offers.append([mu, e, to[1], job])

    @transition(when=lambda g: bool(g.state.work) and "consent" in g.state.work[0])
    def send_consent(self, tx: Any) -> None:
        mu, e, via = tx.state.work.pop(0)["consent"]
        if tx.owns(P.ep(via)):
            tx.send(P.ep(via), P.Consent(mu=mu, ep=e))

    @transition(when=lambda g: bool(g.state.work) and "detach" in g.state.work[0])
    def detach(self, tx: Any) -> None:
        """On the consent: every accepted request of the member and every forward it asked for
        answered, ``ē`` removed from every alias, description, member record and admin end,
        transferred over ``q``, and ``moved`` written."""
        s = tx.state
        mu, e, q, job = s.work.pop(0)["detach"]
        s.offers = [o for o in s.offers if o[0] != mu]
        member, q = P.ep(e), P.ep(q)
        if not tx.owns(member) or not tx.owns(q):
            return
        forwards = [k for k in s.calls if k.get("job", {}).get("via") == e]
        unanswered = [w for w in s.work if w.get("via") == e and "key" in w]
        s.calls = [k for k in s.calls if k not in forwards]
        s.desc = {n: v for n, v in s.desc.items() if all(d[0] != n or d[1] != e for d in s.D)}
        s.D = [d for d in s.D if d[1] != e]
        s.members = [m for m in s.members if m != member]
        s.admins = [a for a in s.admins if a != member]
        s.work = [w for w in s.work if w.get("via") != e]
        for w in unanswered:  # accepted requests of the member: refused now, before it goes
            self.answer(tx, w, P.refused("migrated"))
        for k in forwards:
            self.answer(tx, k["job"], P.refused("not_found"))
        tx.xfer(member, q)
        tx.send(q, P.Moved(mu=mu, ep=e))
        self.answer(tx, job, P.ok())

    @transition(when=lambda g: any(not g.owns(m) for m in g.state.members))
    def forget_lost_members(self, tx: Any) -> None:
        tx.state.members = [m for m in tx.state.members if tx.owns(m)]

    @transition(when=lambda g: bool(g.state.work) and "give" in g.state.work[0])
    def give(self, tx: Any) -> None:
        """A forwarded or derived end, given to the requester with the reply."""
        job = tx.state.work.pop(0)
        d, via = P.ep(job["give"]), P.ep(job["via"])
        if tx.owns(via) and tx.owns(d):
            tx.xfer(d, via)
            self.answer(tx, job, P.ok({"ep": job["give"]}))
