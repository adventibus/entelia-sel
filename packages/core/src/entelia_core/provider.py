"""The configured provider (SEL6; Core C4.1 with the E3 environment clause).

``prov(type, def)`` through any end, admitted by ``Ok`` (the provider's allowed ``types``): one commit
spawns the child in ``init_τ(def, N)`` and hands the requester a new end ``g`` toward it, with
``N = (ē, f⃗, h)`` the child's own initial ends:

- ``"$self"`` in ``def`` stands for ``ē``, the child's end of the spawn channel;
- ``"$grant:<name>"`` for ``f``, the child's end of a new channel to the provider's grant ``name``
  (``dup`` across the grant, transferred to the child in the same commit);
- ``"$handover"`` for ``h``, the child's end of the handover channel (the dual of ``g``).

A child that uses an environment starts ``Pending(h)`` (E3) and accepts the registry its requester
delivers through ``g`` (C6.1). ``InitLinked``: the child's initial data names exactly the ends it
holds after the commit: ``Transaction.spawn(links=1)`` makes the handover channel right after the
spawn and gives the child's state its ends by the names the commit allocates.
"""

from __future__ import annotations

from typing import Any

from entelia import Endpoint
from entelia_sel import protocol as P
from entelia_sel.base import Std, StdState
from entelia.packages import installed_type

from .registry import _placeholders, _subst


def _subst_all(v: Any, given: dict, me: Any, h: Any) -> Any:
    if v == "$handover":
        return h
    if isinstance(v, dict):
        return {k: _subst_all(w, given, me, h) for k, w in v.items()}
    if isinstance(v, list):
        return [_subst_all(w, given, me, h) for w in v]
    return _subst(v, given, me)


class ProviderState(StdState):
    grants: dict[str, Endpoint] = {}
    types: list = []  # Ok: the types it may create
    made: int = 0


class ConfiguredProvider(Std):
    type = "std.provider"
    State = ProviderState
    uses_env = False

    def accept(self, c: Any, req: dict) -> str | None:
        if req["op"] != "prov":
            return "unknown_op"
        if req.get("type") not in c.state.types or installed_type(req.get("type")) is None or not isinstance(req.get("def"), dict):
            return "not_allowed"  # Ok
        if not _placeholders(req["def"]) <= set(c.state.grants):
            return "not_granted"
        return None

    def serve(self, tx: Any, job: dict) -> None:
        req, s = job["req"], tx.state
        program = installed_type(req["type"])
        names = sorted(_placeholders(req["def"]))
        via = P.ep(job["via"])
        if not tx.owns(via) or not all(tx.owns(s.grants[n]) for n in names):
            return
        given = {n: P.ref(tx.dup(s.grants[n])) for n in names}

        def child_state(ends: Any) -> Any:
            h = P.ref(ends.links[0])
            init = _subst_all(req["def"], given, P.ref(ends.spawn), h)
            if program.uses_env:
                init = {**init, "env": P.pending_env(h)}
            return program().initial(**init)

        q, (g,) = tx.spawn(program, child_state, links=1)
        for f in given.values():
            tx.xfer(P.ep(f), q)
        tx.xfer(g, via)
        self.answer(tx, job, P.ok({"ep": P.ref(g)}))
        s.made += 1
