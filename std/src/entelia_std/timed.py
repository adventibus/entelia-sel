"""Timed duties (docs/spec/executors/README.md §8a): the wake of a state that rests with one pending.

With the Engine's ``fair`` scheduler a release with a retry hint keeps the executor from being offered until the hint
has passed, whatever arrives meanwhile, and a release without a hint never wakes an executor that is not exposed and
has no message. So a state with a pending timed duty (a deadline, a retry, a sweep, a lookup of the ledger) rests with
``RetryLater(min(time until the earliest due, tick))``: the duty is done in time, and new input waits at most one
``tick``, a committed policy default of each executor. With no timed duty pending it rests without a hint."""

from __future__ import annotations

from collections.abc import Iterable

TICK_MS = 5_000                             # the policy default of every executor's ``tick`` (README §8a)


def wake_ms(dues: Iterable[int | None], now: int, tick: int) -> int | None:
    """The hint of a rest: ``min(earliest due − now, tick)``, at least 1; ``tick`` for a due already past (the state
    that acts on it is not this one: it is looked at again a tick later, never in a loop); None with no due pending."""
    times = [d for d in dues if d is not None]
    if not times:
        return None
    left = min(times) - now
    return tick if left <= 0 else max(1, min(left, tick))
