"""Timed duties (docs/spec/executors/timing.md §III.1, README §8b): pure helpers and committed records.

SEL has no shared Timer. An executor with a timed duty keeps its due time in committed state (``Deadline``) and meets
it in one of two patterns (timing.md §III.2): **A**, a waiting state sleeps in its own activation until the time
(``wait_until``, then ``RetryLater(0)`` between slices, no commit); **B**, a named state spawns a ``std.wait`` that
sends ``woke {id}`` once after the time, tracked as a ``WaitRec`` and planned by ``wait_plan`` (spawn, give back, or move
a tracked one earlier with ``earlier {until_ms}``).

**A helper never spawns, sends, commits or changes the control state**: the calling state does, where it is visible."""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence

from entelia.raw import Endpoint
from entelia.standard import State
from entelia.worker import current

SLICE_MS = 60_000                           # the default and longest slice: a sleep's nap, and rule B3's spawn gate
MARGIN_MS = 10_000                          # a nap ends this long before the activation would be reclaimed
STEP_MS = 1_000                             # the longest nap between two checks that the activation still lives


class Deadline(State):                      # a committed record: when a duty is due, ms since the epoch
    due_ms: int


class WaitRec(State):                       # a committed record of one tracked Wait
    id: int | str                           # what its ``woke`` carries: names the duty
    ep: Endpoint                            # the parent end: given back to cancel it
    until_ms: int


def slice_ms() -> int:
    """The slice in force: the Worker's setting ``timing: {slice_ms}`` (``0 < slice_ms ≤ SLICE_MS``), else ``SLICE_MS``
    (timing.md §III.3). Every Worker of a system has the same; a Wait commits it at its spawn (``wait_init``), and an
    executor whose check reads it commits it with its spawn."""
    from entelia_std import runtime
    v = (runtime.config().get("timing") or {}).get("slice_ms", SLICE_MS)
    if type(v) is not int or not 0 < v <= SLICE_MS:
        raise ValueError(f"the Worker's timing.slice_ms must be an integer in 1..{SLICE_MS}, not {v!r}")
    return v


def wait_init(until_ms: int, id_: int | str) -> dict:
    """The initial fields of a ``std.wait`` spawned now: its time, its id and the slice in force."""
    return {"until_ms": until_ms, "id": id_, "slice_ms": slice_ms()}


def clock() -> int:
    """The Worker's clock, ms since the epoch."""
    return int(time.time() * 1000)


def nap(seconds: float) -> None:
    """Sleeps in the current activation (a test moves a clock of its own instead)."""
    time.sleep(seconds)


def expired(d: Deadline, now: int) -> bool:
    return now >= d.due_ms


def remaining(d: Deadline, now: int) -> int:
    return max(0, d.due_ms - now)


def wait_until(d: Deadline, slice_ms: int = SLICE_MS) -> bool:
    """Sleeps in the current activation until ``d.due_ms`` or until one slice ends; true at the time. The nap is
    ``min(due − now, slice_ms, deadline_left_ms − MARGIN_MS)``, in steps of at most ``STEP_MS``, each followed by
    ``check_live`` (``ActivationOver`` once the right is lost or the Worker stops): the Worker's heartbeats renew the
    right meanwhile. Never commits, and never raises ``RetryLater``: the caller does (timing.md §II.2)."""
    act, start = current(), clock()
    if expired(d, start):
        return True
    span = min(remaining(d, start), slice_ms)
    left = act.deadline_left_ms if act is not None else None
    if left is not None:
        span = max(0, min(span, int(left) - MARGIN_MS))
    end = start + span
    while (now := clock()) < end:
        nap(min(STEP_MS, end - now) / 1000)
        if act is not None:
            act.check_live()
    return expired(d, clock())


Plan = tuple[int | None, list[WaitRec], tuple[WaitRec, int] | None]
NOTHING: Plan = (None, [], None)            # a plan with nothing to do


def wait_plan(dues: Iterable[int | None], waits: Sequence[WaitRec], max_waits: int, last_spawn_ms: int,
              now: int, slice_ms: int = SLICE_MS) -> Plan:
    """For one duty's dues and the Waits tracked for it, ``slice_ms`` the slice in force (timing.md §III.2): which Wait to spawn (its ``until_ms``, or
    None), which tracked Waits to give back, and which tracked Wait to move earlier (``(wait, until_ms)``, or None):

    - B3: a Wait is kept for the **earliest** due; a new one only for a due earlier than every tracked Wait, at most
      one per slice after ``last_spawn_ms`` while another is tracked; with none tracked, a due always gets one at once.
      An earlier due refused a spawn by the slice moves the **newest** tracked Wait to it (``earlier {until_ms}``,
      which the Wait reads at its next slice): late by at most one slice, and no new Wait;
    - B5: at most ``max_waits``: a new earlier due at the bound gives back the tracked Wait with the latest
      ``until_ms`` first; with no due left, the tracked Waits are given back only once the slice since
      ``last_spawn_ms`` has passed (a due coming in meanwhile keeps them)."""
    times = [t for t in dues if t is not None]
    sliced = now >= last_spawn_ms + slice_ms
    if not times:
        return None, list(waits) if sliced else [], None
    due = min(times)
    if any(w.until_ms <= due for w in waits):
        return NOTHING                      # covered: that Wait wakes the executor by the due
    if waits and not sliced:
        return None, [], (waits[-1], due)   # one new Wait per slice: the newest tracked one is moved to the due
    latest = sorted(waits, key=lambda w: w.until_ms, reverse=True)
    return due, latest[:max(0, len(waits) - max_waits + 1)], None


def retimed(waits: Sequence[WaitRec], w: WaitRec, until_ms: int) -> list[WaitRec]:
    """The tracked Waits with ``w`` moved to ``until_ms`` (in the commit that sends it ``earlier``). Pure."""
    return [WaitRec(x.id, x.ep, until_ms) if x == w else x for x in waits]
