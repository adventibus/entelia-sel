"""The configured provider (SEL6; Core C4.1 with the E3 environment clause;
docs/plans/sel-target.md §6.1, §8.2).

``prov(type, def)`` through any end, admitted by ``Ok``: ``type`` has a policy here and is
installed, and ``def`` sets only fields the policy's ``overrides`` allow **and** the program declares
public (``PARAMS``), each valid under both schemas, with no end token and nothing shaped like an end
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
"""

from __future__ import annotations

from typing import Any

from entelia import Endpoint
from entelia.packages import installed_type
from entelia_std import protocol as P
from entelia_std.base import Std, StdState, keep, repeated

from entelia_core import policy

PROBE = {"chan": {"init": 0}, "sign": "+"}  # any reference: only the shape of the state is checked


class ProviderState(StdState):
    grants: dict[str, Endpoint] = {}
    policies: dict = {}  # type → {"init": template, "overrides": {field: schema}}: Ok and the policy
    record: list[list] = []  # [end, key, request, answer] (§8.2 (4))
    made: int = 0


class ConfiguredProvider(Std):
    type = "std.provider"
    State = ProviderState
    uses_env = False

    def accept(self, c: Any, req: dict) -> str | None:
        if req["op"] != "prov":
            return "unknown_op"
        pol = c.state.policies.get(req.get("type")) if isinstance(req.get("type"), str) else None
        program = installed_type(req["type"]) if pol is not None else None
        if program is None:
            return "not_allowed"  # Ok
        return policy.refusal(req.get("def"), pol, getattr(program, "PARAMS", {}))

    def serve(self, tx: Any, job: dict) -> None:
        s = tx.state
        if repeated(tx, job, s.record):
            return
        req = job["req"]
        pol, program = s.policies[req["type"]], installed_type(req["type"])
        template = pol.get("init") or {}
        wanted = policy.tokens(template)
        grants = sorted(t[len("grant:"):] for t in wanted if t.startswith("grant:"))
        if not wanted <= {"self", "handover", *(f"grant:{n}" for n in grants)} or \
                not all(n in s.grants and tx.owns(s.grants[n]) for n in grants):
            return self.settle(tx, job, P.refused("not_granted"))  # the provider's own configuration
        fields = {**template, **req["def"]}
        try:  # the child's initial state must be one of its program's (checked again in the commit)
            child = program()
            child.initial_state(child.initial(**policy.fill(fields, {t: PROBE for t in wanted})))
        except Exception:  # noqa: BLE001
            return self.settle(tx, job, P.refused("bad_init"))
        via = P.ep(job["via"])
        if not tx.owns(via):
            return
        given = {f"grant:{n}": P.ref(tx.dup(s.grants[n])) for n in grants}

        def child_state(ends: Any) -> Any:
            h = P.ref(ends.links[0])
            init = policy.fill(fields, {**given, "self": P.ref(ends.spawn), "handover": h})
            if program.uses_env:
                init = {**init, "env": P.pending_env(h)}
            return program().initial(**init)

        q, (g,) = tx.spawn(program, child_state, links=1)
        for f in given.values():
            tx.xfer(P.ep(f), q)
        tx.xfer(g, via)
        s.made += 1
        self.settle(tx, job, P.ok({"ep": P.ref(g)}))

    def settle(self, tx: Any, job: dict, out: dict) -> None:
        keep(tx.state.record, job, out)
        self.answer(tx, job, out)
