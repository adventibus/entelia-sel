"""Conversation (docs/spec/agent.md §5.2): messages, follow-ups, Stop, close and refresh; a turn
started and answered."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, Fragment, handle, transition
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.base import job_id
from entelia_std.fragments import Answers

from . import harness
from .context import freeing, overfull
from .harness import limits
from .shared import EV, append, call_of, job, ready, stop_started, stop_turn


class Conversation(Fragment):
    writes = ("inbox", "turn", "events", "next_seq", "invocations", "subagents", "closing", "closer", "once",
              "tools", "descs", "allow", "uncertain", "answers", "started", "next_inv")

    @handle(P.Call, when=call_of("message", "task"), moves={"inbox": [(ABSENT, "queued")]})
    def take_message(self, c: Any, m: P.Call) -> None:
        """Queued, served in arrival order one turn at a time; refused while closing. A ``task``
        makes the conversation one-shot; a parent's task also gives the ends it transferred with it."""
        s, j = c.state, job(c, m)
        ident = job_id(j)
        if not isinstance(m.req.get("text"), str) or any(e["id"] == ident for e in s.inbox):
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("bad_request"))
        if s.closing is not None:
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("closed"))
        lim = limits(s)
        if len(m.req["text"]) > lim["message_chars"]:
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("too_long"))
        if sum(e["st"] == "queued" for e in s.inbox) >= lim["inbox"] \
                or bounds.held(c.view) + bounds.size(m.req) > bounds.state() // 2:  # backpressure
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("busy"))
        if m.req["op"] == "task":
            s.once = True
            given = m.req.get("tools") if isinstance(m.req.get("tools"), dict) else {}
            for name, r in given.items():
                if isinstance(name, str) and c.owns(P.ep(r)):
                    s.tools[name] = P.ep(r)
            if isinstance(m.req.get("descs"), dict):
                s.descs = {**s.descs, **{k: v for k, v in m.req["descs"].items() if isinstance(v, dict)}}
            if isinstance(m.req.get("allow"), list):
                s.allow = [n for n in m.req["allow"] if isinstance(n, str)]
        s.inbox.append({**j, "id": ident, "st": "queued"})

    @handle(P.Call, when=call_of("stop"), moves={"invocations": [("approve", ABSENT), ("pending", ABSENT), ("cred", ABSENT),
                                                                  (ABSENT, "pending")], "events": EV})
    def take_stop(self, c: Any, m: P.Call) -> None:
        stopped = stop_turn(c.state, "stopped")
        Answers.queue(c, P.ref(c.via), m.key, m.req, P.ok({"stopped": stopped}))

    @handle(P.Call, when=call_of("close"), moves={"invocations": [("approve", ABSENT), ("pending", ABSENT), ("cred", ABSENT),
                                                                   (ABSENT, "pending")], "events": EV})
    def take_close(self, c: Any, m: P.Call) -> None:
        """Answered when the Agent has returned everything it holds (Ending)."""
        s = c.state
        if s.closing is not None:
            return Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused("closing"))
        s.closing, s.closer = "stopping", job(c, m)
        stop_turn(s, "closed")
        stop_started(s, None)  # the conversation ends: whatever is still started, of any turn

    @handle(P.Call, when=call_of("refresh"), moves={"inbox": [(ABSENT, "queued")]})
    def take_refresh(self, c: Any, m: P.Call) -> None:
        """Rediscovery (agent.md §5.3), queued like a message and served between turns."""
        s, j = c.state, job(c, m)
        ident = job_id(j)
        if any(e["id"] == ident for e in s.inbox) or s.closing is not None:
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("closed" if s.closing else "bad_request"))
        if sum(e["st"] == "queued" for e in s.inbox) >= limits(s)["inbox"]:
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("busy"))
        s.inbox.append({**j, "id": ident, "st": "queued"})

    @transition(moves={"inbox": [("queued", "active"), ("queued", ABSENT)], "events": [*EV, ("failed", "new")]},
                when=lambda g: g.state.closing is None and g.state.turn is None and ready(g)
                and (n := next((e for e in g.state.inbox if e["st"] == "queued"), None)) is not None
                and (n["req"]["op"] != "refresh" or g.state.failed is not None)
                and not (overfull(g.state) and freeing(g.state)))
    def start_turn(self, tx: Any) -> None:
        s = tx.state
        e = next(e for e in s.inbox if e["st"] == "queued")
        if s.failed is not None:
            s.inbox.remove(e)
            return Answers.reply(tx, e, P.refused(f"init_failed: {s.failed}"))
        for x in s.events:  # an archive the Workspace refused is tried again
            if x["arch"] == "failed":
                x["arch"] = "new"
        if overfull(s):
            # nothing more can be held until archiving recovers and compaction frees the window
            s.inbox.remove(e)
            return Answers.reply(tx, e, P.refused("context_full"))
        e["st"] = "active"
        s.turn = {"msg": e["id"], "seq": s.next_seq, "calls": 0, "stopped": False, "end": None}
        append(s, "user", text=e["req"]["text"])

    @transition(moves={"inbox": [("active", ABSENT)], "events": EV},
                when=lambda g: g.state.turn is not None and g.state.turn["end"] is not None)
    def answer_turn(self, tx: Any) -> None:
        """The turn's answer: its final text or the reason it ended, and every effect answered
        ``uncertain`` not yet reported (production.md decision 1)."""
        s = tx.state
        t, s.turn = s.turn, None
        e = next(e for e in s.inbox if e["id"] == t["msg"])
        s.inbox.remove(e)
        unsure = [u for u in s.uncertain if not u["reported"]]
        for u in unsure:
            u["reported"] = True
        append(s, "answer", text=t["end"])
        out = {"text": t["end"]}
        if bounds.size(t["end"]) > bounds.answer() // 2:  # its reader commits it too: the whole is in the transcript
            kept = bounds.cut(t["end"], bounds.answer() // 2)
            out = {"text": kept, "truncated": {"chars": len(t["end"]), "kept": len(kept)}}
        if unsure:
            out["uncertain"] = [{"tool": u["service"], "req": u["req"]} for u in unsure]
        Answers.reply(tx, e, P.ok(out))
        if s.once and s.closing is None:
            s.closing = "stopping"
