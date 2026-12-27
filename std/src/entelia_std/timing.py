"""Timed duties (docs/spec/executors/timing.md §III.1, README §8b): pure helpers and committed records.

SEL has no shared Timer. An executor with a timed duty keeps its due time in committed state (``Deadline``) and meets
it in one of two patterns (timing.md §III.2): **A**, a waiting state sleeps in its own activation until the time
(``wait_until``, then ``RetryLater(0)`` between slices, no commit); **B**, a named state spawns a ``std.wait`` that
sends ``woke {id}`` once after the time, tracked as a ``WaitRec`` and planned by ``wait_plan``.

**A helper never spawns, sends, commits or changes the control state**: the calling state does, where it is visible."""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence

from entelia.raw import Endpoint
from entelia.standard import State
from entelia.worker import current

SLICE_MS = 60_000                           # one slice: the longest nap of a sleep, and rule B3's spawn gate
MARGIN_MS = 10_000                          # a nap ends this long before the activation would be reclaimed
STEP_MS = 1_000                             # the longest nap between two checks that the activation still lives


class Deadline(State):                      # a committed record: when a duty is due, ms since the epoch
    due_ms: int


class WaitRec(State):                       # a committed record of one tracked Wait
    id: int | str                           # what its ``woke`` carries: names the duty
    ep: Endpoint                            # the parent end: given back to cancel it
    until_ms: int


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


def wait_plan(dues: Iterable[int | None], waits: Sequence[WaitRec], max_waits: int, last_spawn_ms: int,
              now: int) -> tuple[int | None, list[WaitRec]]:
    """Which Wait to spawn (its ``until_ms``, or None) and which tracked Waits to give back, for one duty's dues and
    the Waits tracked for it (timing.md §III.2):

    - B3: a Wait is kept for the **earliest** due; a new one only for a due earlier than every tracked Wait, at most
      one per slice after ``last_spawn_ms`` while another is tracked; with none tracked, a due always gets one at once;
    - B5: at most ``max_waits``: a new earlier due at the bound gives back the tracked Wait with the latest
      ``until_ms`` first; with no due left, the tracked Waits are given back only once the slice since
      ``last_spawn_ms`` has passed (a due coming in meanwhile keeps them)."""
    times = [t for t in dues if t is not None]
    sliced = now >= last_spawn_ms + SLICE_MS
    if not times:
        return None, list(waits) if sliced else []
    due = min(times)
    if any(w.until_ms <= due for w in waits):
        return None, []                     # covered: that Wait wakes the executor by the due
    if waits and not sliced:
        return None, []                     # one new Wait per slice: the tracked one wakes it, and every due is checked then
    latest = sorted(waits, key=lambda w: w.until_ms, reverse=True)
    return due, latest[:max(0, len(waits) - max_waits + 1)]
