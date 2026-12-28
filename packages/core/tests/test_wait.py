"""``std.wait`` against timing.md Part I and Part II, in one process without a server: never early, one ``woke``, a
cancel noticed at the next slice, a lost or stopped Worker mid-sleep, and a Worker lost after each of its commits."""

from __future__ import annotations

import pytest
from entelia.errors import ActivationOver
from entelia.standard import RetryLater, state
from entelia.testing.system import Crash, System, crash_everywhere
from entelia_core.wait import ANSWER, ENDED, SLEEP, Wait, WaitState
from entelia_std import protocol as P
from entelia_std import timing

START = 1_000_000
HINTS: list = []            # each slice's release: the hint of its ``RetryLater``


class Hinted(Wait):
    """The Wait, with each ``RetryLater`` of ``SLEEP`` noted."""

    @state(SLEEP)
    def sleep(self, ctx):
        try:
            super().sleep(ctx)
        except RetryLater as r:
            HINTS.append(r.after_ms)
            raise


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The Worker's clock, moved by each nap instead of sleeping."""
    at = {"now": START, "naps": [], "act": None}

    def nap(seconds: float) -> None:
        at["naps"].append(round(seconds * 1000))
        at["now"] += round(seconds * 1000)
    monkeypatch.setattr(timing, "clock", lambda: at["now"])
    monkeypatch.setattr(timing, "nap", nap)
    monkeypatch.setattr(timing, "current", lambda: at["act"])
    HINTS.clear()
    return at


def made(until: int, slice_ms: int = timing.SLICE_MS, id_=7, program=Hinted):
    s = System([program])
    s.keep = True
    mine, its = s.channel()
    s.add("w", program, WaitState(until_ms=until, id=id_, slice_ms=slice_ms), [its])
    return s, s.outside("u", [mine]), mine


def commits(s: System) -> list:
    return [steps for name, _, steps in s.journal if name == "w" and steps]


def last(s: System) -> dict:
    """The Wait's last committed state, from the retained history (it may have terminated since)."""
    return [P.state_of(h["executors"]["w"]["data"])[1] for h in s.history if "w" in h["executors"]][-1]


def woke(u, mine) -> list:
    return [m.id for m in u.read(P.Woke, mine)]


def test_a_sleep_shorter_than_a_slice_wakes_once_at_its_time(clock):
    s, u, mine = made(START + 20_000)
    s.run()
    assert woke(u, mine) == [7] and clock["now"] == START + 20_000 and HINTS == []
    assert "w" not in s.executors and len(commits(s)) == 3          # enter(ANSWER); woke and the end back; terminate
    assert mine.dual in u.endpoints                                  # its end came back with the notice


def test_a_sleep_longer_than_a_slice_releases_with_hint_0_and_commits_nothing_between_slices(clock):
    s, u, mine = made(START + 2_500, slice_ms=1_000)
    s.run()
    assert HINTS == [0, 0] and woke(u, mine) == [7] and clock["now"] == START + 2_500
    assert len(commits(s)) == 3


def test_it_is_never_early(clock):
    seen = []
    s, u, mine = made(START + 3_000, slice_ms=1_000)
    s.before_commit = lambda name, steps: seen.append(clock["now"])
    s.run()
    assert seen and min(seen) >= START + 3_000 and woke(u, mine) == [7]


def test_a_due_already_past_wakes_at_once(clock):
    s, u, mine = made(START - 5)
    s.run()
    assert woke(u, mine) == [7] and clock["naps"] == []


def test_a_text_id_comes_back_as_it_was_given(clock):
    s, u, mine = made(START + 10, id_="adopt:3")
    s.run()
    assert woke(u, mine) == ["adopt:3"]


class Act:
    def __init__(self, left_ms: float | None, lives: int = 10**9, why: str = "the right has ended") -> None:
        self.deadline_left_ms, self.lives, self.why, self.checks = left_ms, lives, why, 0

    def check_live(self) -> None:
        self.checks += 1
        if self.checks > self.lives:
            raise ActivationOver(self.why)


def test_a_lowered_stall_bound_shortens_the_nap_and_is_never_reached(clock):
    clock["act"] = Act(left_ms=25_000)       # a Worker whose stall_ms leaves 25 s: each nap ends 10 s before it
    s, u, mine = made(START + 40_000)
    s.run()
    assert HINTS == [0, 0] and woke(u, mine) == [7] and sum(clock["naps"]) == 40_000
    assert max(clock["naps"]) <= timing.STEP_MS


@pytest.mark.parametrize("why", ["the right has ended", "the Worker is stopping"])
def test_a_worker_lost_or_stopped_mid_sleep_leaves_it_to_another_which_wakes_once(clock, why):
    clock["act"] = Act(left_ms=None, lives=3, why=why)
    s, u, mine = made(START + 20_000)
    s.activate("w")                         # the first Worker: three naps, then its right is gone
    assert clock["now"] == START + 4_000 and commits(s) == [] and "w" in s.executors
    clock["act"] = None                     # another Worker takes it: the time left
    s.run()
    assert woke(u, mine) == [7] and clock["now"] == START + 20_000 and len(commits(s)) == 3


def test_cancelled_while_sleeping_it_closes_the_channel_and_ends_with_no_woke(clock):
    s, u, mine = made(START + 5_000, slice_ms=1_000)
    s.activate("w")                         # one slice slept
    u.give(mine, via=mine)                  # the cancel: the parent end back
    s.run()
    assert s.sent(P.Woke) == [] and "w" not in s.executors and mine not in s.incoming    # closed, terminated
    assert clock["now"] == START + 1_000    # noticed at the next slice, before any nap


def test_cancelled_between_entering_answer_and_answer_it_sends_nothing(clock):
    s, u, mine = made(START + 10)
    s.activate("w")
    assert s.state("w").step == ANSWER
    u.give(mine, via=mine)
    s.run()
    assert s.sent(P.Woke) == [] and "w" not in s.executors and mine not in s.incoming


def test_what_it_receives_is_read_and_dropped(clock):
    s, u, mine = made(START + 10)
    u.send(mine, P.Call(1, {"op": "describe"}))
    u.send(mine, P.Stop())
    s.run()
    assert woke(u, mine) == [7] and u.read(P.Reply, mine) == [] and "w" not in s.executors


def test_earlier_moves_its_time_at_its_next_slice_and_is_never_early(clock):
    """timing.md Part I: ``earlier {until_ms}`` is read at the start of the next slice and moves ``until_ms`` earlier:
    the 1 h Wait told at 1 s to wake at 15 s sends ``woke`` at 15 s, not after an hour."""
    seen = []
    s, u, mine = made(START + 3_600_000, slice_ms=1_000)
    s.activate("w")                         # one slice slept: the time is START + 1 s
    u.send(mine, P.Earlier(START + 15_000))
    s.before_commit = lambda name, steps: seen.append(clock["now"])
    s.run()
    assert woke(u, mine) == [7] and clock["now"] == START + 15_000 and min(seen) >= START + 15_000
    assert last(s)["until_ms"] == START + 15_000 and last(s).get("strays", 0) == 0


def test_earlier_then_later_keeps_the_earlier_and_a_later_one_is_dropped(clock):
    s, u, mine = made(START + 3_600_000, slice_ms=1_000)
    u.send(mine, P.Earlier(START + 20_000))
    s.activate("w")                         # read at once: the first slice
    u.send(mine, P.Earlier(START + 10_000))
    u.send(mine, P.Earlier(START + 30_000))  # later than its time now: dropped
    u.send(mine, P.Earlier(-1))              # malformed: dropped
    s.run()
    assert woke(u, mine) == [7] and clock["now"] == START + 10_000
    assert last(s)["until_ms"] == START + 10_000
    assert last(s)["strays"] >= 2           # the later and the malformed; 20 s too if read after 10 s


def test_earlier_after_its_time_has_come_changes_nothing(clock):
    """A retarget racing its own ``woke``: in ``ANSWER`` it sends ``woke`` once all the same; the parent re-checks its
    due (rule B4)."""
    s, u, mine = made(START + 10)
    s.activate("w")
    assert s.state("w").step == ANSWER
    u.send(mine, P.Earlier(START + 5))
    s.run()
    assert woke(u, mine) == [7] and "w" not in s.executors and len(commits(s)) == 3


def test_a_worker_lost_after_each_commit_still_wakes_once(clock):
    def build():
        clock["now"] = START
        return made(START + 2_500, slice_ms=1_000, program=Wait)[0]

    def drive(s):
        s.run()

    def holds(s):
        got = [P.Woke.from_bytes(m).id for e in s.executors["u"].endpoints for m, c in s.incoming[e].items()
               for _ in range(c) if isinstance(P.Woke.from_bytes(m), P.Woke)]
        assert got == [7] and "w" not in s.executors
    assert crash_everywhere(build, drive, holds) == 3


def test_its_state_is_checked():
    w = Wait()
    assert w.check(None, WaitState(until_ms=5, id="x" * 128, slice_ms=1))
    assert not w.check(None, WaitState(until_ms=-1)) and not w.check(None, WaitState(id="x" * 129))
    assert not w.check(None, WaitState(slice_ms=0)) and not w.check(None, WaitState(slice_ms=timing.SLICE_MS + 1))
    assert not w.check(None, WaitState(step=ANSWER)) and not w.check(None, WaitState(id=True))
    assert not w.check(WaitState(until_ms=5), WaitState(until_ms=6))                 # never later
    assert w.check(WaitState(until_ms=5), WaitState(until_ms=4)) and not w.check(WaitState(until_ms=5), WaitState(until_ms=-1))
    assert not w.check(WaitState(step=ENDED), WaitState(step=SLEEP)) and not w.check(WaitState(strays=2), WaitState(strays=1))
    assert Wait.budget.stall_ms > timing.SLICE_MS
