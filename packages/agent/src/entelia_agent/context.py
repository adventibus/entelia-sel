"""Context (docs/spec/agent.md §5.4): the transcript archived before anything is discarded, and
compaction."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, Fragment, handle, transition
from entelia_std import protocol as P
from entelia_std.fragments import Caller

from . import harness
from .harness import limits
from .shared import CALLS, held, outstanding, turn_seq


def crowded(s: Any) -> bool:
    """The window above its limit, or the complete request beyond the Model's budget."""
    return harness.window(s) > limits(s)["context_chars"] or not harness.fits(s)


def compactable(s: Any) -> bool:
    return crowded(s) and harness.cut(s) > 0 and s.compact_failed != turn_seq(s)


def overfull(s: Any) -> bool:
    """The window twice over its limit: nothing more is held until archiving and compaction free it."""
    return harness.window(s) > 2 * limits(s)["context_chars"]


def freeing(s: Any) -> bool:
    """What frees the window is on its way: an archive or a summary asked for, or about to be."""
    return any(e["arch"] in ("new", "sent") for e in s.events) or bool(outstanding(s, "ctx.summarize")) or compactable(s)


class Context(Fragment):
    writes = ("events", "summary", "summary_through", "archived_through", "compact_failed", "archive_head", *CALLS)

    @transition(moves={"events": [("new", "sent")]},
                when=lambda g: held(g, "workspace") is not None and any(e["arch"] == "new" for e in g.state.events))
    def archive(self, tx: Any) -> None:
        """The event, whole, as an immutable file (``harness.archived``): its name is its sequence
        and the digest of its content, which includes the digest before it; the committed state
        keeps the head of this execution's chain. Writing it again (a retry) writes the same bytes
        to the same path; after a restore, a different event of the same sequence has another name,
        so nothing archived is ever overwritten. The window keeps the event clipped."""
        s = tx.state
        e = next(e for e in s.events if e["arch"] == "new")
        path, text, s.archive_head = harness.archived(s.home, e, s.archive_head)
        Caller.send(tx, held(tx, "workspace"), {"op": "write", "path": path, "text": text, "exclusive": True}, "ctx.archive",
                    seq=e["seq"])
        e["arch"] = "sent"
        if e["kind"] == "result":
            e["content"] = harness.clip(e["content"], limits(s)["result_chars"])

    @handle(P.Reply, when=Caller.replies("ctx.archive"), moves={"events": [("sent", "acked"), ("sent", "failed")]})
    def archived(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        e = next(e for e in s.events if e["seq"] == call["seq"])
        e["arch"] = "acked" if P.outcome(m.out) == "ok" else "failed"
        for e in s.events:
            if e["seq"] == s.archived_through + 1 and e["arch"] == "acked":
                s.archived_through = e["seq"]

    @transition(when=lambda g: not outstanding(g.state, "ctx.summarize") and held(g, "model") is not None
                and compactable(g.state))
    def compact(self, tx: Any) -> None:
        """The oldest whole rounds, archived, summarized by the Model; removed when it answers."""
        s = tx.state
        gone = s.events[:harness.cut(s)]
        Caller.send(tx, held(tx, "model"), harness.summarize_request(s.summary, gone), "ctx.summarize",
                    through=gone[-1]["seq"])

    @handle(P.Reply, when=Caller.replies("ctx.summarize"), moves={"events": [("acked", ABSENT)]})
    def summarized(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        a = harness.answer(m.out)
        if "end" not in a or not a["end"] or P.outcome(m.out) != "ok":
            s.compact_failed = turn_seq(s)  # tried again at the next turn
            return
        lim = limits(s)["summary_chars"]
        s.summary = a["end"] if len(a["end"]) <= lim else a["end"][:lim] + " …(summary truncated)"
        s.events = [e for e in s.events if e["seq"] > call["through"]]
        s.summary_through = call["through"]
