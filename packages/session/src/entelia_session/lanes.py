"""Request identity by lanes (docs/spec/proposals/request-identity.md, revision 5): the rules of
``U``'s intake that do not depend on what a request asks — reserve (R2), the placement of a numbered
request (R3), release (R4), finished lanes (R5), lane close (R10) and the limits (R9).

A request is ``(session, seq)``. ``seq`` comes from a lane: ``[from, to)`` granted to one owner by a
``reserve``; the client numbers its requests in its lane and releases what it has read. The record
is keyed by the decimal form of ``seq``.

**One commit, several inputs (R0).** ``U`` applies a commit's inputs in their order, each against
the state the earlier ones left, except that authorization, a release's ``done`` check and a lane's
use read the commit's view. A handler sees the state after the earlier inputs, not the view, so
what intake makes in a commit is marked in ``fresh`` (a lane granted, a delegation added, an entry
settled) and the marks are cleared by ``U``'s first transition (``settle_intake``). Until then, a
fresh lane takes nothing, a fresh delegation authorizes nothing, and a fresh ``done`` releases
nothing. If another transition comes first, the marks last one commit longer: that refuses a
correct client's input one commit later than R0 would, and never admits one sooner.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from entelia_std import bounds, runtime

LANE_SIZE = 1024
LANE_ID = re.compile(r"[0-9a-f]{32}")
KINDS = ("work", "control")
CONTROL = ("respond", "stop", "close", "end", "resolve")  # numbered requests that go through a control lane (R9)

DEFAULTS = {
    "open_work_lanes": 16,  # per owner
    "work_lanes": 64,  # per session, open or closed and not yet dropped
    "open_control_lanes": 1,  # per owner
    "closed_control_lanes": 4,  # per owner, not yet dropped
    "entries": 4096,  # per session, work and control
    "control_headroom": 256,  # entries below ``entries`` that work may not use
}


def limits(cfg: dict | None = None) -> dict[str, int]:
    """R9's limits: the deployment's ``session_limits`` (``cfg``: the gateway's configuration; by
    default the Worker's), each defaulting to the provisional value. ``bytes``, what ``U``'s state may
    hold with the room reserved for answers, follows from the Engine's commit limit
    (``entelia_std.bounds``): a deployment can lower it, never raise it. Work stops
    ``bytes_headroom`` below it."""
    cfg = runtime.config() if cfg is None else cfg
    given, most = cfg.get("session_limits") or {}, bounds.state(cfg)
    size = min(int(given.get("bytes", most)), most)
    return {**{k: int(given.get(k, v)) for k, v in DEFAULTS.items()},
            "bytes": size, "bytes_headroom": int(given.get("bytes_headroom", size // 8))}


def kind_of(op: Any) -> str:
    return "control" if op in CONTROL else "work"


ENTRY = 512  # bytes of an entry beside what its request carries, with its calls' bookkeeping
OPENING = 8 << 10  # a conversation being made: its ends, its settings, its record


def reserved(r: dict, cfg: dict | None = None) -> int:
    """The bytes an admitted request may still add to the state: its answer, until it is there. A
    read's is reserved when it is dispatched (``U`` dispatches one only when there is room)."""
    op = r["op"]
    if r["status"] == "done":
        return 0
    if op == "file":
        reading = r["status"] == "dispatched" and r["file"]["op"] in ("read", "list")
        return bounds.content(cfg) if reading else bounds.SMALL
    if op == "respond":  # kept with the response, its result and the question
        return 2 * bounds.size(r["answer"]) + bounds.SMALL
    return {"task": OPENING + bounds.answer(cfg), "message": bounds.answer(cfg), "refresh": bounds.answer(cfg),
            "open": OPENING, "resolve": bounds.RESOLUTION + bounds.SMALL}.get(op, bounds.SMALL)


def outstanding(requests: dict, cfg: dict | None = None) -> int:
    """The room reserved for every answer not there yet."""
    return sum(reserved(r, cfg) for r in requests.values())


def needed(value: dict, cfg: dict | None = None) -> int:
    """The bytes a request needs when it is admitted: what it carries, its entry and its answer."""
    op = value.get("op")
    entry = {"op": op, "status": "accepted", "answer": value.get("answer"), "file": {"op": value.get("action")}}
    return bounds.size({k: v for k, v in value.items() if k != "assertion"}) + ENTRY + reserved(entry, cfg)


def mark(lane: dict, seq: int, full: bool) -> None:
    """R9: the numbers of the lane refused for want of room, as a bit set (hexadecimal) of constant
    size, so that the refusal can always be told. A number admitted later is cleared."""
    bits = int(lane.get("full", "0"), 16)
    bit = 1 << (seq - lane["from"])
    bits = bits | bit if full else bits & ~bit
    lane.pop("full", None)
    if bits:
        lane["full"] = format(bits, "x")


def marked(lane: dict, seq: int) -> bool:
    return bool(int(lane.get("full", "0"), 16) >> (seq - lane["from"]) & 1)


def is_fresh(s: Any, mark: str) -> bool:
    return mark in s.fresh


def lane_mark(lane: str) -> str:
    return f"lane:{lane}"


def seq_mark(seq: int) -> str:
    return f"seq:{seq}"


def delegation_mark(index: int) -> str:
    return f"delegation:{index}"


def viewed_lane(s: Any, lane: Any) -> dict | None:
    """The lane ``lane`` as the commit's view has it: one granted in this commit is not there yet."""
    if not isinstance(lane, str) or lane not in s.lanes or is_fresh(s, lane_mark(lane)):
        return None
    return s.lanes[lane]


def viewed_delegations(s: Any) -> list:
    """The delegations of the commit's view (I0): one added in this commit authorizes nothing yet."""
    return [d for i, d in enumerate(s.delegations) if not is_fresh(s, delegation_mark(i))]


def lanes_of(s: Any, owner: str, kind: str) -> list[dict]:
    return [ln for ln in s.lanes.values() if ln["owner"] == owner and ln["kind"] == kind]


def reserve(s: Any, u: str, lane: Any, at: Any, kind: Any) -> bool:
    """R2: grants ``[next_seq, next_seq + 1024)`` to ``u`` if no lane has the id and ``at`` is
    ``next_seq``; a repeated reserve of a live lane changes nothing. Returns whether it was taken
    (granted or repeated); otherwise nothing changed and it counts as refused."""
    if not isinstance(lane, str) or not LANE_ID.fullmatch(lane) or kind not in KINDS \
            or not isinstance(at, int) or isinstance(at, bool):
        return False
    held = s.lanes.get(lane)
    if held is not None:
        return held["owner"] == u and held["from"] == at and held["kind"] == kind
    if at != s.next_seq:
        return False  # stale or delayed: next_seq has moved past it
    if s.ending and kind == "work":
        return False
    lim = limits()
    if kind == "work":
        mine = lanes_of(s, u, "work")
        work = [ln for ln in s.lanes.values() if ln["kind"] == "work"]
        if sum(ln["open"] for ln in mine) >= lim["open_work_lanes"] or len(work) >= lim["work_lanes"]:
            return False
    else:
        mine = lanes_of(s, u, "control")
        if sum(ln["open"] for ln in mine) >= lim["open_control_lanes"] \
                or sum(not ln["open"] for ln in mine) >= lim["closed_control_lanes"]:
            return False
    s.lanes[lane] = {"owner": u, "kind": kind, "from": s.next_seq, "low": s.next_seq,
                     "to": s.next_seq + LANE_SIZE, "by": None, "open": True, "over": False}
    s.next_seq += LANE_SIZE
    s.fresh.append(lane_mark(lane))
    return True


def may_manage(s: Any, u: str, lane: dict) -> bool:
    """R7: the owner, or the session's principal (who may release or close any lane)."""
    return u == lane["owner"] or u == s.principal


def lane_close(s: Any, u: str, lane_id: Any) -> bool:
    """R10: a lane of the view, closed by its owner or the principal, takes no request from then on.
    Its entries settle as usual, and it can still be released."""
    lane = viewed_lane(s, lane_id)
    if lane is None or not may_manage(s, u, lane):
        return False
    lane["open"] = False
    return True


def release(s: Any, u: str, lane_id: Any, below: Any, busy: set, settled: Callable[[dict], bool]) -> bool:
    """R4: ``low := below``, ``by := u``; the lane's entries and conflict marks under ``below`` go.
    Only if every entry of the lane under ``below`` was ``settled`` in the commit's view (I0 lets an
    acknowledgement retire any entry; ``U`` takes one only for entries nothing more will happen to)
    and no outstanding call of ``U`` names one of them (``busy``: the seqs calls name)."""
    lane = viewed_lane(s, lane_id)
    if lane is None or not may_manage(s, u, lane):
        return False
    if not isinstance(below, int) or isinstance(below, bool) or not lane["low"] < below <= lane["to"]:
        return False
    covered = [k for k, r in s.requests.items() if r.get("lane") == lane_id and r["seq"] < below]
    if any(not settled(s.requests[k]) or is_fresh(s, seq_mark(s.requests[k]["seq"])) or k in busy
           for k in covered):
        return False
    lane.update(low=below, by=u)
    for k in covered:
        del s.requests[k]
    s.conflicts = [k for k in s.conflicts if k not in covered]
    return True


def placed(s: Any, u: str, lane_id: Any, seq: Any, op: Any) -> bool:
    """R3: the request's lane is in the view, open, ``u``'s, of the request's kind, and holds
    ``seq`` in ``[low, to)``."""
    lane = viewed_lane(s, lane_id)
    return lane is not None and lane["open"] and lane["owner"] == u and lane["kind"] == kind_of(op) \
        and isinstance(seq, int) and not isinstance(seq, bool) and lane["low"] <= seq < lane["to"]


def room(requests: dict, held: int, value: dict, cfg: dict | None = None) -> bool:
    """R9: whether the request fits beside what the session holds (``held`` bytes of state) and waits
    for. Work stops ``control_headroom`` entries and ``bytes_headroom`` bytes below the session's
    limits; control requests may use the rest. (The session's first ``end`` is never asked.)"""
    lim = limits(cfg)
    entries, size = len(requests) + 1, held + outstanding(requests, cfg) + needed(value, cfg)
    if kind_of(value.get("op")) == "work":
        return entries <= lim["entries"] - lim["control_headroom"] and size <= lim["bytes"] - lim["bytes_headroom"]
    return entries <= lim["entries"] and size <= lim["bytes"]


def finished(lane: dict) -> bool:
    """R5: a lane released to its end holds no number."""
    return lane["low"] == lane["to"]
