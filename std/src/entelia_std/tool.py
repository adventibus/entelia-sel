"""The Tool record (SEL4, T0–T3) and its invocation rules (docs/spec/programs.md §6).

A ``ToolService`` keeps one record entry per call ``(c̄, κ)``: ``intent(q)``, then ``done(q, out)``.
Each operation has an effect class (H_F_T):

- ``read`` / ``idempotent``: invoked in the commit that reads the call, recorded ``done`` with the
  reply in that commit (a recomputed commit may invoke again: harmless for these classes);
- ``deduplicated``: invoked in the reading commit with an idempotency key fixed by the call
  (``idempotency_key``: the service type, the reading end, κ), so a repeated invocation — a commit
  computed again, a Worker that failed before committing — is recognized by the external service
  (H_F_T: that it honours the key is its hypothesis, not checked here);
- ``nonrepeatable``: the intent is recorded, by a transition (never at intake, which shares the
  transition's commit), with the identity ``x`` of the right it is committed under; the invocation
  happens only in a later commit under the same ``x`` (H_NR) — a later transition, since a commit
  has one — at most once per Worker process for that right (``runtime.once``). An intent found
  under another right is answered ``uncertain`` and stays so: the effect may or may not have
  happened, and is never repeated.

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


class ToolService(Std):
    """Subclasses set ``EFFECTS`` (op → class) and implement ``invoke(state, job)`` → ``out``."""

    State = ToolState
    EFFECTS: dict[str, str] = {}
    uses_env = False

    def accept(self, c: Any, req: dict) -> str | None:
        return None if req["op"] in self.EFFECTS else "unknown_op"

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
        elif self.EFFECTS[job["req"]["op"]] in ("read", "idempotent", "deduplicated"):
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
        if right is None or e["x"] != right:
            e["st"] = "uncertain"
            self.answer(tx, job, P.UNCERTAIN)
            return
        out = runtime.once(right, [e["via"], e["key"]], lambda: self.invoke(tx.state, dict(e)))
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
