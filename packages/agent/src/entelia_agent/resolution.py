"""Resolution (docs/spec/agent.md §5.6a; proposals/external-effects.md X4): an ``uncertain`` effect
settled by the principal, once.

The Agent's commit is the decision (C-c). ``resolutions`` is keyed by ``call_id``:

``ABSENT → asked → checking``   the Tool is asked whether the resolution may be made, and on what evidence
``checking → ABSENT``           it may not: the request is refused, the effect stays uncertain
``checking → decided``          **the decision**, with its ``resolution_id``, and its answer
``decided → recording → acked`` the outbox: the Tool's ledger is told, until it acknowledges
``acked → ABSENT``              the oldest, once more than ``ACKED_KEPT`` are kept

Until ``acked`` the effect stays in ``uncertain``, so the same call is not made again
(``invocation.plan``). Nothing is ever repeated by a resolution: after it, the Model may make a new
call, with a new key and a new ``call_id``."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, Fragment, handle, transition
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.fragments import Answers, Caller
from entelia_std.jcs import sha256

from . import harness
from .shared import CALLS, EV, append, call_of, held, job

TEXT_MAX = 1024  # characters of evidence and of a note
# what may follow each disposition: never a repetition, only a new call of the Model's own
RETRY = {"happened": "none", "not_happened": "new_call_allowed"}
ACKED_KEPT = 64  # settled resolutions kept, to answer ``already_resolved``; asked after that: ``unknown_effect``
UNSETTLED = ("asked", "checking", "decided", "recording")  # the Agent does not end before these do


def uncertain_of(s: Any, call_id: Any) -> dict | None:
    return next((u for u in s.uncertain if u.get("call_id") == call_id and call_id), None)


def resolution_of(s: Any, call_id: Any) -> dict | None:
    return next((r for r in s.resolutions if r["call_id"] == call_id), None)


def in_state(s: Any, st: str) -> dict | None:
    return next((r for r in s.resolutions if r["st"] == st), None)


def told(x: Any) -> bool:
    return x is None or isinstance(x, str) and len(x) <= TEXT_MAX


def refusal(s: Any, req: dict) -> str | None:
    """Why a ``resolve`` cannot be taken up, or None."""
    if req.get("disposition") not in RETRY or not told(req.get("evidence")) or not told(req.get("note")) \
            or not isinstance(req.get("by"), str) or bounds.size(req) > bounds.RESOLUTION - bounds.SMALL:
        return "bad_request"
    if resolution_of(s, req.get("call_id")) is not None:
        return "already_resolved"
    if uncertain_of(s, req.get("call_id")) is None:
        return "unknown_effect"
    return "closed" if s.closing is not None else None


def settle(s: Any, r: dict, st: str) -> None:
    """The outbox is done with ``r``. Its texts go: the transcript and the ledger have them."""
    r["st"] = st
    r["resolution"] = {k: v for k, v in r["resolution"].items() if k not in ("evidence", "note")}
    if st == "acked":
        s.uncertain = [u for u in s.uncertain if u.get("call_id") != r["call_id"]]
        old = [x["call_id"] for x in s.resolutions if x["st"] == "acked" and x is not r][:-(ACKED_KEPT - 1)]
        s.resolutions = [x for x in s.resolutions if x["call_id"] not in old]


def owing(s: Any, room: Any) -> int:
    """What the resolutions being decided may still add to the state (``Standard.owing``)."""
    return sum(room(r["job"]["req"]) for r in s.resolutions if "job" in r)


def being_decided(s: Any, call_id: Any) -> bool:
    r = resolution_of(s, call_id)
    return r is not None and r["st"] in ("asked", "checking")


class Resolution(Fragment):
    writes = ("resolutions", "uncertain", "events", "next_seq", "answers", *CALLS)

    @handle(P.Call, moves={"resolutions": [(ABSENT, "asked")]},
            when=lambda c, m: call_of("resolve")(c, m) and not being_decided(c.state, m.req.get("call_id")))
    def take_resolve(self, c: Any, m: P.Call) -> None:
        """Another one for an effect still being decided waits for that decision."""
        s, j = c.state, job(c, m)
        why = refusal(s, m.req)
        if why is not None:
            return Answers.queue(c, j["via"], m.key, m.req, P.refused(why))
        s.resolutions.append({"call_id": m.req["call_id"], "st": "asked", "job": j,
                              "service": uncertain_of(s, m.req["call_id"])["service"]})

    @transition(moves={"resolutions": [("asked", "checking"), ("asked", ABSENT)]},
                when=lambda g: in_state(g.state, "asked") is not None)
    def check_resolution(self, tx: Any) -> None:
        s = tx.state
        r = in_state(s, "asked")
        end, req = held(tx, r["service"]), r["job"]["req"]
        if end is None:
            s.resolutions.remove(r)
            return Answers.reply(tx, r["job"], P.refused("no_service"))
        r["st"] = "checking"
        Caller.send(tx, end, {"op": "check_effect", "call_id": r["call_id"], "disposition": req["disposition"],
                              "evidence": req.get("evidence")}, "effect.check", call_id=r["call_id"])

    @handle(P.Reply, when=Caller.replies("effect.check"),
            moves={"resolutions": [("checking", "decided"), ("checking", "acked"), ("checking", ABSENT), ("acked", ABSENT)], "events": EV})
    def decide_resolution(self, c: Any, m: P.Reply) -> None:
        """The decision, committed with its answer and its place in the transcript."""
        s, call = c.state, Caller.take(c, m)
        r = resolution_of(s, call["call_id"])
        j, req = r["job"], r["job"]["req"]
        got = m.out["ok"] if P.outcome(m.out) == "ok" else {"allowed": False, "why": m.out.get("refused", "unknown_call")}
        if got.get("why") == "already_resolved" and isinstance(got.get("resolution"), dict):
            # decided in a history a restore removed: that decision stands, and this one is refused
            r.pop("job")
            r["resolution"] = got["resolution"]
            settle(s, r, "acked")
            return Answers.queue(c, j["via"], j["key"], req, P.refused("already_resolved"))
        if not got.get("allowed"):
            s.resolutions.remove(r)
            return Answers.queue(c, j["via"], j["key"], req, P.refused(got.get("why", "unknown_call")))
        r.pop("job")
        r.update(st="decided", resolution={
            "resolution_id": sha256([r["call_id"], j["via"], j["key"]]), "call_id": r["call_id"],
            "disposition": req["disposition"], "by": req["by"], "under": req.get("under"), "at": got["at"],
            "evidence": req.get("evidence"), "note": req.get("note"), "basis": got["basis"],
            "retry": RETRY[req["disposition"]]})
        append(s, "user", resolves=r["call_id"],
               text=harness.resolution_note(uncertain_of(s, r["call_id"]), r["resolution"], got.get("result")))
        Answers.queue(c, j["via"], j["key"], req, P.ok({"resolution": r["resolution"]}))

    @transition(moves={"resolutions": [("decided", "recording")]},
                when=lambda g: (r := in_state(g.state, "decided")) is not None and held(g, r["service"]) is not None)
    def deliver_resolution(self, tx: Any) -> None:
        r = in_state(tx.state, "decided")
        r["st"] = "recording"
        Caller.send(tx, held(tx, r["service"]), {"op": "record_resolution", "call_id": r["call_id"],
                                                 "resolution": r["resolution"]}, "effect.record", call_id=r["call_id"])

    @handle(P.Reply, when=Caller.replies("effect.record"),
            moves={"resolutions": [("recording", "acked"), ("recording", "refused"), ("acked", ABSENT)]})
    def resolution_recorded(self, c: Any, m: P.Reply) -> None:
        """The ledger has it: the effect is settled. Refused, the call stays blocked."""
        s, call = c.state, Caller.take(c, m)
        r = resolution_of(s, call["call_id"])
        if P.outcome(m.out) != "ok":
            r["why"] = m.out.get("refused")
            return settle(s, r, "refused")
        settle(s, r, "acked")
