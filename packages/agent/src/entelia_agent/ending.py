"""Ending (docs/spec/agent.md §5.8): every end returned, then the Agent terminates."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, Fragment, transition
from entelia_std import protocol as P
from entelia_std.fragments import Answers

from .resolution import UNSETTLED
from .shared import env_end, held


def drained(g: Any) -> bool:
    s = g.state
    return s.closing == "draining" and s.turn is None and not s.calls and not s.answers and not s.inbox \
        and not s.invocations and not s.subagents and not any(r["st"] in UNSETTLED for r in s.resolutions) \
        and not (held(g, "workspace") is not None and any(e["arch"] in ("new", "sent") for e in s.events))


class Ending(Fragment):
    writes = ("inbox", "closing", "closer")

    @transition(moves={"inbox": [("queued", ABSENT)]},
                when=lambda g: g.state.closing == "stopping" and g.state.turn is None)
    def stop_all(self, tx: Any) -> None:
        """Every queued message refused ``closed``; then the Agent drains."""
        s = tx.state
        for e in [e for e in s.inbox if e["st"] == "queued"]:
            s.inbox.remove(e)
            Answers.reply(tx, e, P.refused("closed"))
        s.closing = "draining"

    @transition(when=drained)
    def give_back(self, tx: Any) -> None:
        """One commit: the close answered, the leave notice (SEL5.4), and every end returned to the
        owner of its dual (``xfer e e``, C6.5): the Agent owns nothing afterwards."""
        s = tx.state
        if s.closer is not None:
            Answers.reply(tx, s.closer, P.ok())
        env = env_end(s)
        if tx.owns(env) and s.member == "sent":
            tx.send(env, P.Leave())
        for e in list(tx.view.endpoints):
            tx.xfer(e, e)
        s.closing, s.closer = "ended", None

    @transition(when=lambda g: g.state.closing == "ended" and not g.view.endpoints)
    def end(self, tx: Any) -> None:
        """``term``, from a fresh activation (an activation's first commit, closed view)."""
        tx.terminate()
