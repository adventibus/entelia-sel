"""The configured provider (SEL6; Core C4.1 with the E3 environment clause;
docs/plans/sel-target.md §6.1, §8.2).

``prov(type, def)`` through any end, admitted by ``Ok``: ``type`` has a policy here and is
known here (its descriptor, or its code), and ``def`` sets only fields the policy's ``overrides`` allow **and** the program declares
public (its descriptor's ``public``, from ``PARAMS``), each valid under both schemas, with no end token and nothing shaped like an end
(``entelia_core.policy``). One commit spawns the child in the policy's template with
those fields, and hands the requester a new end ``g`` toward it. The template names the child's
initial ends ``N = (ē, f⃗, h)`` by object tokens, never the caller:

- ``{"$ref": "self"}``: ``ē``, the child's end of the spawn channel;
- ``{"$ref": "grant:<name>"}``: ``f``, the child's end of a new channel to the provider's grant
  ``name`` (``dup`` across the grant, transferred to the child in the same commit);
- ``{"$ref": "handover"}``: ``h``, the child's end of the handover channel (the dual of ``g``).

A child that uses an environment starts ``Pending(h)`` (E3) and accepts the registry its requester
delivers through ``g`` (C6.1). ``InitLinked``: ``Transaction.spawn(links=1)`` makes the handover
channel right after the spawn and gives the child's state its ends by the names the commit
allocates.

**Keyed record** (§8.2 (4)): every answered ``prov`` is recorded by ``(end, key)``. A repeated call
with the same request gets the recorded answer — no second spawn, and the end it names is not
transferred again: the requester that read the first answer owns it. The same key with another
request is refused ``conflict``.

**Construction** (construction-review.md R3): a ``prov`` that ``Ok`` admits is a keyed request,
``work[(end, key)]``: ``ABSENT → accepted`` at intake (refused at once otherwise, with no record;
a second call with the same end and key stays unread while the first is in progress), then
``accepted → ABSENT`` by ``repeat`` (a recorded call) or ``provision`` (one commit: the spawn,
the grants, ``g`` to the requester, the record and the answer).
"""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, OWN, Endpoint, Keyed, handle, transition
from entelia import packages
from entelia.initialization import InitError
from entelia_std.base import init_info
from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std.base import Standard, StdState, job_id, keep, recorded
from entelia_std.fragments import Answers, Caller, Invalid, Returned, Server, Stoppable

from entelia_core import policy

def info_of(type_: str) -> dict | None:
    """``init_info`` of a type known here, or ``None``."""
    try:
        return init_info(type_)
    except (InitError, packages.PackageError):
        return None


PROBE = {"chan": {"init": 0}, "sign": "+"}  # any reference: only the shape of the state is checked


class ProviderState(StdState):
    grants: dict[str, Endpoint] = {}
    policies: dict = {}  # type → {"init": template, "overrides": {field: schema}}: Ok and the policy
    parent: Endpoint | None = None  # made for one session (kind ``session``): its end toward that User executor
    record: list[list] = []  # [end, key, request, answer] (§8.2 (4))
    made: int = 0
    closing: str | None = None  # a session's own provider, stopped at the session's end: stopping, ended


def oldest(g: Any, again: bool) -> dict | None:
    """The oldest accepted request, recorded before (``again``) or not."""
    return next((j for j in g.state.work if (recorded(g.state.record, j) is not None) == again), None)


class ConfiguredProvider(Standard):
    type = "std.provider"
    State = ProviderState
    uses_env = False
    keyed = (Keyed("work", status="status", key=job_id),)
    # Stoppable: a session's own provider (``parent`` set) is stopped by its User executor at the
    # session's end; a shared one has no parent and is never stopped this way
    fragments = (Server({"prov"}), OWN, Caller, Returned(("record",)), Stoppable("parent"), Invalid)

    @staticmethod
    def refusal(c: Any, req: dict) -> str | None:
        """``Ok`` at intake: ``None`` admits."""
        pol = c.state.policies.get(req.get("type")) if isinstance(req.get("type"), str) else None
        info = info_of(req["type"]) if pol is not None else None
        if info is None:
            return "not_allowed"  # Ok: a policy for a type known here
        if runtime.withdrawn(req["type"]):  # F.2 #8: provisioning withdrawn in the system's lock
            return "withdrawn"
        return policy.refusal(req.get("def"), pol, info["public"])

    @handle(P.Call, moves={"work": [(ABSENT, "accepted")]},
            when=lambda c, m: P.is_call(m) and m.req["op"] == "prov"
            and all(job_id(j) != job_id({"via": P.ref(c.via), "key": m.key}) for j in c.state.work))
    def take_prov(self, c: Any, m: P.Call) -> None:
        why = self.refusal(c, m.req)
        if why is not None:
            Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused(why))
        else:
            c.state.work.append({"via": P.ref(c.via), "key": m.key, "req": m.req, "status": "accepted"})

    @transition(moves={"work": [("accepted", ABSENT)]}, when=lambda g: oldest(g, True) is not None)
    def repeat(self, tx: Any) -> None:
        """The recorded answer for the same request, ``conflict`` for another; no second spawn."""
        job = oldest(tx, True)
        tx.state.work.remove(job)
        r = recorded(tx.state.record, job)
        Answers.reply(tx, job, r[3] if r[2] == job["req"] else P.refused("conflict"))

    @transition(moves={"work": [("accepted", ABSENT)]}, when=lambda g: oldest(g, False) is not None)
    def provision(self, tx: Any) -> None:
        job = oldest(tx, False)
        tx.state.work.remove(job)
        self.serve(tx, job)

    def serve(self, tx: Any, job: dict) -> None:
        s = tx.state
        req = job["req"]
        type_ = req["type"]
        pol, info = s.policies[type_], info_of(type_)
        if info is None:  # a type not known here
            return self.settle(tx, job, P.refused("bad_init"))
        template = pol.get("init") or {}
        wanted = policy.tokens(template)
        grants = sorted(t[len("grant:"):] for t in wanted if t.startswith("grant:"))
        if not wanted <= {"self", "handover", *(f"grant:{n}" for n in grants)} or \
                not all(n in s.grants and tx.owns(s.grants[n]) for n in grants):
            return self.settle(tx, job, P.refused("not_granted"))  # the provider's own configuration
        fields = {**template, **req["def"]}
        try:  # the child's initial state, from its descriptor or its code (worker-package.md §5)
            packages.initial_payload(type_, policy.fill(fields, {t: PROBE for t in wanted}))
        except (InitError, packages.PackageError):
            return self.settle(tx, job, P.refused("bad_init"))
        via = P.ep(job["via"])
        if not tx.owns(via):
            return
        given = {f"grant:{n}": P.ref(tx.dup(s.grants[n])) for n in grants}

        def child_state(ends: Any) -> Any:
            h = P.ref(ends.links[0])
            init = policy.fill(fields, {**given, "self": P.ref(ends.spawn), "handover": h})
            if info["env"]:  # it takes an environment: Pending(h) (E3)
                init = {**init, "env": P.pending_env(h)}
            return init

        q, (g,) = tx.spawn(type_, child_state, links=1)
        for f in given.values():
            tx.xfer(P.ep(f), q)
        tx.xfer(g, via)
        s.made += 1
        self.settle(tx, job, P.ok({"ep": P.ref(g)}))

    def settle(self, tx: Any, job: dict, out: dict) -> None:
        keep(tx.state.record, job, out)
        Answers.reply(tx, job, out)
