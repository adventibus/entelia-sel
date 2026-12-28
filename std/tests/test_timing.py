"""The helpers of ``entelia_std.timing`` on their edges (timing.md §III.1, §II.4 change 2): pure functions and records;
none spawns, sends, commits or changes a control state."""

from __future__ import annotations

import pytest
from entelia.errors import ActivationOver
from entelia.wire import Endpoint, Init
from entelia_std import timing
from entelia_std.timing import NOTHING, SLICE_MS, Deadline, WaitRec, expired, remaining, retimed, wait_plan


@pytest.fixture
def clock(monkeypatch):
    """The Worker's clock, moved by each nap instead of sleeping: what ``wait_until`` slept, nap by nap."""
    at = {"now": 1_000_000, "naps": []}

    def nap(seconds: float) -> None:
        at["naps"].append(round(seconds * 1000))
        at["now"] += round(seconds * 1000)
    monkeypatch.setattr(timing, "clock", lambda: at["now"])
    monkeypatch.setattr(timing, "nap", nap)
    monkeypatch.setattr(timing, "current", lambda: None)
    return at


def rec(id_, until: int) -> WaitRec:
    return WaitRec(id_, Endpoint(Init(id_ if isinstance(id_, int) else 0), "+"), until)


def test_expired_at_the_due_and_not_before():
    d = Deadline(100)
    assert not expired(d, 99) and expired(d, 100) and expired(d, 101)


def test_remaining_is_never_negative():
    d = Deadline(100)
    assert remaining(d, 40) == 60 and remaining(d, 100) == 0 and remaining(d, 500) == 0


def test_clock_is_ms_since_the_epoch():
    assert 1_700_000_000_000 < timing.clock() < 10_000_000_000_000


def test_wait_until_is_false_at_a_slice_end_and_true_at_the_due(clock):
    start = clock["now"]
    assert timing.wait_until(Deadline(start + 2 * SLICE_MS + 500)) is False
    assert clock["now"] == start + SLICE_MS and max(clock["naps"]) <= timing.STEP_MS     # one slice, in naps of 1 s at most
    assert timing.wait_until(Deadline(start + 2 * SLICE_MS + 500)) is False
    assert timing.wait_until(Deadline(start + 2 * SLICE_MS + 500)) is True
    assert clock["now"] == start + 2 * SLICE_MS + 500                                      # never past the due


def test_wait_until_a_due_already_past_is_true_at_once(clock):
    assert timing.wait_until(Deadline(clock["now"])) is True and clock["naps"] == []


def test_wait_until_takes_a_shorter_slice(clock):
    start = clock["now"]
    assert timing.wait_until(Deadline(start + 5_000), slice_ms=2_000) is False and clock["now"] == start + 2_000


class Act:
    """The activation as ``entelia.worker.current()`` gives it: what is left before it would be reclaimed, and whether it
    still holds its right (lost after ``lives`` checks)."""

    def __init__(self, left_ms: float | None, lives: int = 10**9) -> None:
        self.deadline_left_ms, self.lives, self.checks = left_ms, lives, 0

    def check_live(self) -> None:
        self.checks += 1
        if self.checks > self.lives:
            raise ActivationOver("the right has ended")


def test_wait_until_naps_no_closer_than_its_margin_to_being_reclaimed(clock, monkeypatch):
    act = Act(left_ms=25_000)
    monkeypatch.setattr(timing, "current", lambda: act)
    start = clock["now"]
    assert timing.wait_until(Deadline(start + SLICE_MS)) is False
    assert clock["now"] == start + 25_000 - timing.MARGIN_MS and act.checks == len(clock["naps"])   # checked after each nap


def test_wait_until_raises_once_the_right_is_lost(clock, monkeypatch):
    monkeypatch.setattr(timing, "current", lambda: Act(left_ms=None, lives=2))
    with pytest.raises(ActivationOver):
        timing.wait_until(Deadline(clock["now"] + SLICE_MS))
    assert len(clock["naps"]) == 3


def test_wait_until_never_commits_nor_raises_retry_later():
    import inspect
    source = inspect.getsource(timing)
    assert "raise RetryLater" not in source and ".commit(" not in source and ".spawn(" not in source and ".send(" not in source


# ---- wait_plan: rules B3 and B5 --------------------------------------------------------------------------------------


def test_wait_plan_with_no_due_and_no_wait_does_nothing():
    assert wait_plan([], [], 2, 0, 10**9) == NOTHING and wait_plan([None], [], 2, 0, 10**9) == NOTHING


def test_wait_plan_a_due_with_no_wait_tracked_always_gets_one_whatever_the_last_spawn():
    now = 5_000_000
    assert wait_plan([now + 30_000], [], 2, last_spawn_ms=now - 1, now=now) == (now + 30_000, [], None)
    assert wait_plan([now + 90_000, now + 30_000, None], [], 2, now, now) == (now + 30_000, [], None)     # the earliest


def test_wait_plan_a_due_already_covered_spawns_nothing():
    now, w = 5_000_000, rec(1, 5_020_000)
    assert wait_plan([5_030_000], [w], 2, 0, now) == NOTHING
    assert wait_plan([5_020_000], [w], 2, 0, now) == NOTHING         # at the very time of the Wait


def test_wait_plan_a_second_spawn_within_one_slice_is_refused_and_moves_the_tracked_wait_instead():
    now, w = 5_000_000, rec(1, 5_100_000)
    assert wait_plan([5_050_000], [w], 2, last_spawn_ms=now - SLICE_MS + 1, now=now) == (None, [], (w, 5_050_000))
    assert wait_plan([5_050_000], [w], 2, last_spawn_ms=now - SLICE_MS, now=now) == (5_050_000, [], None)


def test_wait_plan_an_earlier_due_at_the_bound_gives_back_the_latest_first():
    now = 5_000_000
    early, late = rec(1, 5_200_000), rec(2, 5_300_000)
    assert wait_plan([5_100_000], [late, early], 2, 0, now) == (5_100_000, [late], None)
    assert wait_plan([5_100_000], [late, early], 1, 0, now) == (5_100_000, [late, early], None)
    assert wait_plan([5_100_000], [early], 2, 0, now) == (5_100_000, [], None)           # below the bound: kept


def test_wait_plan_no_due_left_gives_back_its_waits_only_once_the_slice_has_passed():
    now, w = 5_000_000, rec("adopt:1", 5_200_000)
    assert wait_plan([], [w], 2, last_spawn_ms=now - SLICE_MS + 1, now=now) == NOTHING
    assert wait_plan([None], [w], 2, last_spawn_ms=now - SLICE_MS, now=now) == (None, [w], None)


def test_wait_plan_the_owners_scenario_moves_the_long_wait_and_spawns_none():
    """10:00 a Wait for 11:00; 10:00:05 a due at 10:00:15: no second Wait within the slice, and the tracked one is moved
    to 10:00:15 (it reads ``earlier`` at its next slice: the notice comes by 10:01:05 at the latest, not 11:00)."""
    ten = 36_000_000
    w = rec(1, ten + 3_600_000)
    until, back, earlier = wait_plan([ten + 3_600_000, ten + 15_000], [w], 2, last_spawn_ms=ten, now=ten + 5_000)
    assert until is None and back == [] and earlier == (w, ten + 15_000)
    moved = retimed([w], w, ten + 15_000)
    assert moved == [WaitRec(1, w.ep, ten + 15_000)]
    assert wait_plan([ten + 3_600_000, ten + 15_000], moved, 2, ten, ten + 6_000) == NOTHING      # covered now


def test_wait_plan_moves_the_newest_tracked_wait_earlier_and_never_later():
    now = 5_000_000
    old, new = rec(1, 5_400_000), rec(2, 5_300_000)
    assert wait_plan([5_200_000], [old, new], 2, now - 1, now) == (None, [], (new, 5_200_000))     # the newest
    moved = retimed([old, new], new, 5_200_000)
    assert wait_plan([5_100_000], moved, 2, now - 1, now) == (None, [], (moved[1], 5_100_000))    # earlier again
    assert wait_plan([5_250_000], moved, 2, now - 1, now) == NOTHING                               # later: covered, kept
    assert retimed(moved, old, 5_000_000)[0].until_ms == 5_000_000 and retimed(moved, old, 5_000_000)[1] == moved[1]


# ---- the slice, a Worker setting (timing.md §III.3) ----------------------------------------------------------------


@pytest.fixture
def setting():
    """The Worker's configuration with ``timing.slice_ms`` set by the test; restored after."""
    from entelia_std import runtime
    kept = dict(runtime.config())

    def put(value):
        runtime.configure({**kept, "timing": {"slice_ms": value}})
    yield put
    runtime.configure(kept)


def test_the_slice_is_the_workers_setting_or_the_default(setting):
    assert timing.slice_ms() == SLICE_MS and timing.wait_init(5, "x:1") == {"until_ms": 5, "id": "x:1", "slice_ms": SLICE_MS}
    setting(2_000)
    assert timing.slice_ms() == 2_000 and timing.wait_init(5, 1)["slice_ms"] == 2_000
    for bad in (0, -1, SLICE_MS + 1, "2000", 2.5, True, None):
        setting(bad)
        with pytest.raises(ValueError, match="timing.slice_ms"):
            timing.slice_ms()


def test_wait_plan_gates_spawns_and_give_backs_by_the_slice_it_is_given():
    now, w = 5_000_000, rec(1, 5_100_000)
    assert wait_plan([5_050_000], [w], 2, now - 2_000 + 1, now, 2_000) == (None, [], (w, 5_050_000))
    assert wait_plan([5_050_000], [w], 2, now - 2_000, now, 2_000) == (5_050_000, [], None)        # a short slice passed
    assert wait_plan([], [w], 2, now - 2_000 + 1, now, 2_000) == NOTHING
    assert wait_plan([], [w], 2, now - 2_000, now, 2_000) == (None, [w], None)
    assert wait_plan([5_050_000], [w], 2, now - 2_000, now) == (None, [], (w, 5_050_000))           # the default: 60 s
