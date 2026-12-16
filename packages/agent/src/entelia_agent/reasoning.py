"""Reasoning (docs/spec/agent.md §5.5): the complete request within budget, and the Model's answer
read into calls or the turn's end."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, Fragment, handle, transition
from entelia_std import protocol as P
from entelia_std.fragments import Caller

from . import harness
from .context import compactable, crowded
from .harness import limits
from .invocation import plan
from .shared import CALLS, EV, append, busy, held, ready


def thinking(g: Any) -> bool:
    s = g.state
    return s.turn is not None and s.turn["end"] is None and not busy(s) and ready(g) and s.failed is None


def archiving(s: Any) -> bool:
    return any(e["arch"] == "sent" for e in s.events)


class Reasoning(Fragment):
    writes = ("turn", "events", "next_seq", "invocations", "subagents", "next_inv", *CALLS)

    @transition(when=lambda g: thinking(g) and not compactable(g.state)
                and not archiving(g.state) and not (harness.fits(g.state) and harness.roomy(g)))
    def overflow(self, tx: Any) -> None:
        """The complete request cannot be brought within the Model's budget: the turn ends."""
        tx.state.turn["end"] = "the context is full"

    @transition(when=lambda g: thinking(g) and g.state.turn.get("infers", 0) >= limits(g.state)["turn_inferences"])
    def inference_limit(self, tx: Any) -> None:
        tx.state.turn["end"] = f"stopped after {limits(tx.state)['turn_inferences']} inference steps"

    @transition(when=lambda g: thinking(g) and held(g, "model") is not None and not compactable(g.state)
                and not (crowded(g.state) and archiving(g.state)) and harness.fits(g.state)
                and g.state.turn.get("infers", 0) < limits(g.state)["turn_inferences"] and harness.roomy(g))
    def infer(self, tx: Any) -> None:
        """The complete request (system, skills, tool schemas, summary, window), within budget."""
        s = tx.state
        s.turn["infers"] = s.turn.get("infers", 0) + 1
        req = harness.request(s)
        if s.stream:  # its deltas may be shown as they come (never committed; the answer is)
            req["stream"] = {"ref": s.stream, "turn": s.turn["seq"]}
        Caller.send(tx, held(tx, "model"), req, "reasoning.infer", turn=s.turn["seq"])

    @handle(P.Reply, when=Caller.replies("reasoning.infer"),
            moves={"invocations": [(ABSENT, "pending"), (ABSENT, "approve"), (ABSENT, "delegated")], "subagents": [(ABSENT, "due")],
                   "events": EV})
    def inferred(self, c: Any, m: P.Reply) -> None:
        """The Model's answer: calls to make (each an invocation), or the turn's end. An answer to
        a turn that has ended (stopped) is dropped."""
        s, call = c.state, Caller.take(c, m)
        t = s.turn
        if t is None or t["seq"] != call["turn"] or t["end"] is not None:
            return
        a = harness.answer(m.out)
        if "end" in a:
            t["end"] = a["end"]
            return
        calls = [{"id": f"c{s.next_seq}_{i}", "name": k["name"], "input": k["input"]} for i, k in enumerate(a["calls"])]
        append(s, "assistant", text=a["text"], calls=calls)
        lim = limits(s)
        if t["calls"] + len(calls) > lim["turn_tool_calls"]:
            t["end"] = f"stopped after {lim['turn_tool_calls']} tool calls"
            return
        t["calls"] += len(calls)
        tools = harness.catalog(s)
        for k in calls:
            plan(s, k, tools.get(k["name"]), t["seq"])
