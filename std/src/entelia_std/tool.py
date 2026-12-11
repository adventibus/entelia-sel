"""The Tool record (SEL4, T0–T3) and its invocation rules (docs/spec/programs.md §6).

A ``ToolService`` keeps one record entry per call ``(c̄, κ)``: ``intent(q)``, then ``done(q, out)``.
A Tool has **one** effect class, ``EFFECT`` (SEL4 ``Tool.effectClass``): a service whose
operations differ takes the most demanding, and every invocation runs under it. ``OPS`` names each
operation either ``invoke`` (an invocation of its external function ``F_T``) or ``local`` (a change
of the service's own state that invokes nothing: narrowing, binding, asking a person; the subclass
serves those).

- ``read`` / ``idempotent``: invoked in the commit that reads the call, recorded ``done`` with the
  reply in that commit (a recomputed commit may invoke again: harmless for these classes);
- ``deduplicated``: invoked in the reading commit with an idempotency key fixed by the call
  (``idempotency_key``: the service type, the reading end, κ); that the external service honours it
  is its hypothesis ``H_F_T``, not checked here;
- ``nonrepeatable``: the intent is recorded by a transition (never at intake, which shares the
  transition's commit), with the identity ``x`` of the right it is committed under. H_NR, on this
  Worker:
  1. the invocation happens only in a later commit's computation under the same ``x`` — the
     activation whose commit introduced the intent (rights are never shared by two activations);
  2. at most once: ``runtime.once`` marks the invocation started before it runs, and a
     recomputation finds the mark, with the result, or with the failure;
  3. never once the activation has ended (``runtime.activation_live``): the computation stops;
  4. an intent found under another right is answered ``uncertain`` and stays so (T3), and so is
     an invocation that failed: the effect may or may not have happened, and is never repeated.

A repeated call with the same key gets the recorded answer (or ``uncertain`` while an intent of an
earlier right is open); a different request under a used key is refused ``conflict``.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from entelia import transition

from . import protocol as P
from . import runtime
from .base import Std, StdState, free


class ToolState(StdState):
    record: list[dict] = []  # {via, key, req, st: intent|done|uncertain, out, x, …}


def entry(job: dict, st: str, out: Any, x: int | None = None) -> dict:
    return {"via": job["via"], "key": job["key"], "req": job["req"], "st": st, "out": out, "x": x}


CLASSES = ("read", "idempotent", "deduplicated", "nonrepeatable")  # least to most demanding


class ToolService(Std):
    """Subclasses set ``EFFECT`` (the Tool's class), ``OPS`` (op → ``invoke`` | ``local``) and
    implement ``invoke(state, job)`` → ``out``; a ``local`` op is served by the subclass."""

    State = ToolState
    EFFECT: str = "read"
    OPS: dict[str, str] = {}
    uses_env = False

    def __init_subclass__(cls, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if cls.EFFECT not in CLASSES or not set(cls.OPS.values()) <= {"invoke", "local"}:
            raise TypeError(f"{cls.__name__}: EFFECT one of {CLASSES}; OPS values invoke or local")

    def accept(self, c: Any, req: dict) -> str | None:
        return None if req["op"] in self.OPS else "unknown_op"

    @staticmethod
    def recorded(s: ToolState, job: dict) -> dict | None:
        """The record entry of ``job``'s call ``(via, key)``, if any."""
        return next((e for e in s.record if e["via"] == job["via"] and e["key"] == job["key"]), None)

    def serve(self, tx: Any, job: dict) -> None:
        e = self.recorded(tx.state, job)
        if e is not None:  # a repeated call
            if e["req"] != job["req"]:
                self.answer(tx, job, P.refused("conflict"))
            else:
                self.answer(tx, job, e["out"] if e["st"] == "done" else P.UNCERTAIN)
        elif self.EFFECT != "nonrepeatable":
            self.done(tx, job, self.invoke(tx.state, job))
        else:
            self.intend(tx, job)

    def done(self, tx: Any, job: dict, out: dict) -> None:
        tx.state.record.append(entry(job, "done", out))
        self.answer(tx, job, out)

    @staticmethod
    def intend(tx: Any, job: dict, **extra: Any) -> None:
        tx.state.record.append({**entry(job, "intent", None, runtime.current_right()), **extra})

    @transition(when=lambda g: free(g) and any(e["st"] == "intent" for e in g.state.record))
    def invoke_intent(self, tx: Any) -> None:
        """The oldest open intent: invoked under the right that recorded it, else ``uncertain``."""
        e = next(e for e in tx.state.record if e["st"] == "intent")
        job = {"via": e["via"], "key": e["key"], "req": e["req"]}
        right = runtime.current_right()
        if right is None or e["x"] != right:  # H_NR 4: not the introducing activation
            e["st"] = "uncertain"
            self.answer(tx, job, P.UNCERTAIN)
            return
        runtime.activation_live()  # H_NR 3: no invocation once the activation has ended
        try:
            out = runtime.once(right, [e["via"], e["key"]], lambda: self.invoke(tx.state, dict(e)))
        except runtime.InvocationFailed:  # it started: its effect is unknown, never repeated
            e["st"] = "uncertain"
            self.answer(tx, job, P.UNCERTAIN)
            return
        e["st"], e["out"] = "done", out
        self.answer(tx, job, out)

    def issue_end(self, tx: Any, job: dict, table: list, value: list) -> None:
        """A new end made by the service across the reading end (``dup``: the requester gets the
        far end), recorded in ``table`` as ``[end, *value]`` before any message can arrive on it,
        and the keyed reply naming it, in one commit."""
        f = tx.dup(P.ep(job["via"]))
        out = P.ok({"ep": P.ref(f.dual)})
        table.append([P.ref(f), *value])
        self.done(tx, job, out)

    def idempotency_key(self, job: dict) -> str:
        return hashlib.sha256(json.dumps([self.type, job["via"], job["key"]], sort_keys=True).encode()).hexdigest()

    def invoke(self, s: Any, job: dict) -> dict:
        raise NotImplementedError
