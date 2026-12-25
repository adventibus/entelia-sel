"""The transcript (docs/spec/agent.md §5.4): archived before anything of it is discarded, and its oldest whole rounds
summarized by the Model when the window is over its limit."""

from __future__ import annotations

from typing import Any

from entelia.standard import TransitionContext
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Service

from . import harness
from .harness import limits
from .state import AgentState, For, outstanding, turn_seq


def tell(s: AgentState, kind: str, **fields: Any) -> None:
    """A new event. With a home and a workspace it is archived; else it is held as it is (a result clipped) and never
    discarded."""
    kept = bool(s.home) and "workspace" in s.tools
    if kind == "result":
        fields["content"] = harness.clip(fields["content"], bounds.answer())
        if not kept:
            fields["content"] = harness.clip(fields["content"], limits(s)["result_chars"])
    s.events.append({"seq": s.next_seq, "kind": kind, **fields, "arch": "new" if kept else "none"})
    s.next_seq += 1


def archiving(s: AgentState) -> bool:
    return any(e["arch"] in ("new", "sent") for e in s.events)


def crowded(s: AgentState) -> bool:
    """The window above its limit, or the complete request beyond the Model's budget."""
    return harness.window(s) > limits(s)["context_chars"] or not harness.fits(s)


def compactable(s: AgentState) -> bool:
    return s.compact_failed != turn_seq(s) and crowded(s) and harness.cut(s) > 0


def overfull(s: AgentState) -> bool:
    """The window twice over its limit: nothing more is held until archiving and compaction free it."""
    return harness.window(s) > 2 * limits(s)["context_chars"]


def freeing(s: AgentState) -> bool:
    """What frees the window is on its way, or about to be."""
    return archiving(s) or outstanding(s, For.SUMMARY) or compactable(s)


class Context(Service[AgentState]):
    def archive(self, ctx: TransitionContext[AgentState]) -> None:
        """Each new event, whole, as an immutable file (``harness.archived``): its name is its sequence and the digest of
        its content, which includes the digest before it; the state keeps the head of this execution's chain. A retry
        writes the same bytes to the same path; after a restore, another event of the same sequence has another name. So
        nothing archived is ever overwritten. The window keeps the event clipped."""
        s, files = ctx.state, ctx.state.tools.get("workspace")
        if files is None or not ctx.owns(files):
            return
        for e in self.paced(ctx, [e for e in s.events if e["arch"] == "new"], lambda e: 2 * bounds.size(e)):
            path, text, s.archive_head = harness.archived(s.home, e, s.archive_head)
            self.call(ctx, files, {"op": "write", "path": path, "text": text, "exclusive": True}, For.ARCHIVE, str(e["seq"]))
            e["arch"] = "sent"
            if e["kind"] == "result":
                e["content"] = harness.clip(e["content"], limits(s)["result_chars"])

    @staticmethod
    def archived(s: AgentState, seq: int, out: dict) -> None:
        for e in s.events:
            if e["seq"] == seq:
                e["arch"] = "acked" if P.outcome(out) == "ok" else "failed"
            if e["seq"] == s.archived_through + 1 and e["arch"] == "acked":
                s.archived_through = e["seq"]

    def compact(self, ctx: TransitionContext[AgentState]) -> None:
        """The oldest whole rounds, archived, go to the Model; they are removed when their summary comes."""
        s = ctx.state
        if not outstanding(s, For.SUMMARY) and ctx.owns(s.tools.get("model")) and compactable(s):
            gone = s.events[:harness.cut(s)]
            self.call(ctx, s.tools["model"], harness.summarize_request(s.summary, gone, limits(s)["summary_chars"] * 3 // 4),
                      For.SUMMARY, str(gone[-1]["seq"]))

    @staticmethod
    def summarized(s: AgentState, through: int, out: dict) -> None:
        text, most = harness.summary_of(out), limits(s)["summary_chars"]
        if text is None:
            s.compact_failed = turn_seq(s)  # nothing is removed; tried again at the next turn
            return
        s.summary = text if len(text) <= most else text[:most] + " …(summary truncated)"
        s.events = [e for e in s.events if e["seq"] > through]
        s.summary_through = through
