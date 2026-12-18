"""SEL4: the Tool contract T0–T3 (``Tool.Contract``), with T0's clauses for closed ends, from the
Lean statements (``SEL/Tool.lean``), on every executor that keeps a Tool record.

**The record read as Formal's.** ``rec(c̄, κ)`` is ``done(q, r)`` for an entry ``done`` whose outcome
is a result or a refusal, and ``intent(q)`` for every other: an open intent, an entry answered
``uncertain``, and an entry whose recorded outcome is ``uncertain`` whatever its status says — its
effect is unknown, so it is not a result. ``released(c̄, κ)`` is ``κ < low(c̄)``.

Rules: ``entry-removed``, ``intent-removed``, ``entry-changed`` (T0, kept entries), ``new-entry``
(T0, a new entry), ``released-fell``, ``released-unread`` (T0, the released keys), ``reply`` (T1),
``result`` (T2), ``uncertain`` (T3), ``decode`` (one entry per call; an empty record at creation)."""

from __future__ import annotations

import json
from typing import Any

from .commits import Commit, Contract, end, outcome

# The effect class of each standard Tool, as docs/spec/programs.md fixes it; a Tool whose class is
# configured holds it in its state (``effect``). The Interaction service's is SEL10's.
CLASS = {"std.model": "read", "std.workspace": "idempotent", "std.auth": "idempotent",
         "std.sandbox": "nonrepeatable", "std.ui": "nonrepeatable"}


def is_tool(type_: str | None, x: Any) -> bool:
    return isinstance(x, dict) and (type_ in CLASS or type_ == "std.mcp" or any(
        isinstance(e, dict) and {"via", "key", "st"} <= set(e) for e in x.get("record") or []))


def effect_class(type_: str | None, x: dict) -> str | None:
    """The Tool's one class; ``None`` for another package's Tool that has it only in its code. T2
    claims nothing of that one's results, and ``met`` counts them apart (``undeclared``)."""
    return x.get("effect") or (CLASS.get(type_) if type_ is not None else None)


def record(x: dict) -> dict[tuple, tuple]:
    """``(c̄, κ) → ("intent", q) | ("done", q, r)``."""
    out = {}
    for e in x.get("record") or []:
        settled = e["st"] == "done" and outcome(e.get("out")) in ("ok", "refused")
        out[end(e["via"]), e["key"]] = ("done", e["req"], e["out"]) if settled else ("intent", e["req"])
    return out


def bounds(x: dict) -> dict[str | None, int]:
    return {end(v): b for v, b in x.get("low") or []}


def is_released(low: dict[str | None, int], e: str, k: Any) -> bool:
    return isinstance(k, int) and not isinstance(k, bool) and k < low.get(e, 0)


def introduced(c: Commit) -> list[tuple[str, Any, dict, dict]]:
    """``Introduces``: the results ``(c̄, κ, q, r)`` the commit has at its end and its view had not."""
    if c.final is None or c.view is None:
        return []
    r0 = record(c.view)
    return [(e, k, v[1], v[2]) for (e, k), v in record(c.final).items()
            if v[0] == "done" and r0.get((e, k), ("none",))[0] != "done"]


class ToolContract(Contract):
    name = "tool-contract"

    def step(self, c: Commit) -> None:
        for _, child in c.spawns:
            t, x = c.after.states.get(child, (None, None))
            if isinstance(x, dict) and is_tool(t, x) and (x.get("record") or x.get("low")):
                self.fail("decode", c, f"{child} created with a record that is not empty")
        if not is_tool(c.type, c.view) and not is_tool(c.type, c.final):  # another package's Tool shows itself by its record
            return
        if c.final is not None and not c.ended:
            self.kept(c)
        self.replies(c)

    def kept(self, c: Commit) -> None:
        assert c.final is not None  # ``step`` keeps only a commit with a final state
        r0, r1 = record(c.view), record(c.final)
        low0, low1 = bounds(c.view), bounds(c.final)
        if len(r1) != len(c.final.get("record") or []):
            self.fail("decode", c, "two entries for one call")
        for e in {*low0, *low1}:
            b0, b1 = low0.get(e, 0), low1.get(e, 0)
            if b1 < b0:
                assert e is not None  # a bound's end, as the state holds it; ``closed_by`` fails on None
                if c.closed_by(e):
                    self.met["bound dropped, end closed"] += 1
                else:
                    self.fail("released-fell", c, f"the released keys of {e} fell from {b0} to {b1}, its channel open")
            elif b1 > b0:
                self.met["keys released"] += 1
                if max([m["below"] for p, m in c.reads if p == e and m["p"] == "release"], default=0) < b1:
                    self.fail("released-unread", c, f"keys of {e} below {b1} released with no such release read")
        for (e, k), v in r0.items():
            n = r1.get((e, k))
            if n == v:
                continue
            if v[0] == "intent":
                if n is None:
                    self.fail("intent-removed", c, f"the intent of {e} {k} removed")
                elif n[1] != v[1]:
                    self.fail("entry-changed", c, f"the intent of {e} {k} changed its request")
                else:
                    self.met["intent completed"] += 1
            elif n is None:
                if is_released(low1, e, k):
                    self.met["result removed, key released"] += 1
                elif c.closed_by(e):
                    self.met["result removed, end closed"] += 1
                else:
                    self.fail("entry-removed", c, f"the result of {e} {k} removed, its key not released and its channel open")
            else:
                self.fail("entry-changed", c, f"the result of {e} {k} changed")
        for (e, k), v in r1.items():
            if (e, k) in r0:
                continue
            self.met["entry introduced"] += 1
            if c.closed_before(e):
                self.fail("new-entry", c, f"an entry for {e} {k}, whose channel an earlier commit closed")
            if is_released(low0, e, k) or is_released(low1, e, k):
                self.fail("new-entry", c, f"an entry for the released key {k} of {e}")
            if not c.call_read(e, k, lambda q: q == v[1]):
                self.fail("new-entry", c, f"an entry for {e} {k} with no such call read")
        cls = effect_class(c.type, c.view)
        for e, k, q, _ in introduced(c):
            self.met[f"result introduced ({cls or 'undeclared'})"] += 1
            if cls == "nonrepeatable" and r0.get((e, k)) != ("intent", q):
                self.fail("result", c, f"a non-repeatable {q.get('op')!r} of {e} {k} done with no intent in the view")
        for (e, _), v in r1.items():
            if v[0] == "intent" and c.closed_by(e):
                self.met["intent kept, end closed"] += 1

    def replies(self, c: Commit) -> None:
        r0 = record(c.view)
        r1 = record(c.final) if c.final is not None else {}
        for e, m in c.writes:
            if m["p"] != "reply":
                continue
            k, out = m["key"], m["out"]
            kind = outcome(out)
            if kind == "ok":
                v = r1.get((e, k))
                self.met["ok reply" if r0.get((e, k), ("",))[0] != "done" else "ok reply repeated"] += 1
                if v is None or v[0] != "done" or v[2] != out or v[1] != m["req"]:
                    self.fail("reply", c, f"reply({k}, ok) through {e} is not the recorded result {json.dumps(v, default=str)[:200]}")
                elif not c.call_read(e, k, lambda q: q == v[1]):
                    self.fail("reply", c, f"reply({k}, ok) through {e} with no such call read")
            elif kind == "uncertain":
                self.met["uncertain reply"] += 1
                w = r0.get((e, k))
                if w is None or w[0] != "intent" or w[1] != m["req"]:
                    self.fail("uncertain", c, f"reply({k}, uncertain) through {e} with no intent in the view")
            elif (e, k) in r1 and r1[e, k][0] == "done" and r1[e, k][1] == m["req"] and r1[e, k][2] != out:
                self.fail("reply", c, f"reply({k}) through {e} refuses a call recorded with another outcome")
