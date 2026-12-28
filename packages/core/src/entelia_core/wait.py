"""``std.wait``: one notice to the executor that made it, after a time (docs/spec/executors/timing.md Part I, Part II).

The caller spawns it with ``{until_ms, id}`` and keeps the parent end. It **never** sends ``woke {id}`` before
``until_ms`` by its Worker's clock; it sends it **once** after that, when it is given a chance to run; it never sends
after it has seen its cancel (the caller giving the parent end back). It accepts one message, ``earlier {until_ms}``,
read at the start of its next slice: it moves ``until_ms`` earlier, never later (a later one is dropped). Anything
else it receives is read and dropped. After
``woke`` it gives its end back and terminates; cancelled, it closes the channel and terminates. It has no outside
effect, and holds one Worker activation slot while it sleeps.

Control states (``step``; timing.md §II.2), one responsibility each: ``SLEEP`` holds the slot until the time, a slice
per activation, with no commit between slices (``RetryLater(0)``); ``ANSWER`` sends ``woke`` once and gives the end
back, in one commit; ``ENDED`` closes and terminates. **Cancelled** = its view holds both ends of its channel (or none
at all): ``SLEEP`` and ``ANSWER`` look at the start of each activation, so a cancel is noticed at the next slice at the
latest."""

from __future__ import annotations

from typing import Any, ClassVar

from entelia import initialization
from entelia.budget import Budget
from entelia.standard import HandlerContext, RetryLater, StandardExecutor, State, TransitionContext, handle, state
from entelia_std import timing
from entelia_std import protocol as P

SLEEP, ANSWER, ENDED = "SLEEP", "ANSWER", "ENDED"
ID_LONGEST = 128


class WaitState(State):
    format: int = 2
    step: str = SLEEP                       # the control state
    until_ms: int = 0                       # from creation; only ever moved earlier (``earlier``): ms since the epoch
    id: int | str = 0                       # from creation, never changes: what ``woke`` carries
    slice_ms: int = timing.SLICE_MS         # the longest nap of one activation: 0 < slice_ms ≤ 60 000
    strays: int = 0                         # messages read and dropped: all but a valid ``earlier``


class Wait(StandardExecutor[WaitState]):
    type = "std.wait"
    control_field = "step"
    budget = Budget(stall_ms=90_000)        # above one slice: a nap is never reclaimed for want of a commit
    INIT: ClassVar[tuple[str, ...]] = ("until_ms", "id", "slice_ms")

    @classmethod
    def descriptor(cls) -> dict:
        """The type's initialization descriptor, for its package (scripts/descriptors.py)."""
        own = cls.State.field_schemas()
        return {**initialization.describe(cls, {n: own[n] for n in cls.INIT}), "public": {}}

    def check(self, before: Any, after: Any) -> bool:
        fixed = ("id", "slice_ms")
        if before is None:
            return after.step == SLEEP and after.strays == 0 and type(after.until_ms) is int and after.until_ms >= 0 \
                and (type(after.id) is int or isinstance(after.id, str) and len(after.id) <= ID_LONGEST) \
                and type(after.slice_ms) is int and 0 < after.slice_ms <= timing.SLICE_MS
        return all(getattr(before, f) == getattr(after, f) for f in fixed) and after.strays >= before.strays \
            and type(after.until_ms) is int and 0 <= after.until_ms <= before.until_ms \
            and (before.step != ENDED or after.step == ENDED)

    # ---- what arrives ---------------------------------------------------------------------------------

    @handle(P.Earlier)
    def on_earlier(self, ctx: HandlerContext[WaitState], m):
        """``earlier {until_ms}``: ``until_ms`` moved to it if earlier; one not earlier (or malformed) is read and
        dropped as a stray (timing.md Part I). Read at the start of an activation, so at the next slice at the latest."""
        s = ctx.state
        if P.is_earlier(m) and m.until_ms < s.until_ms:
            s.until_ms = m.until_ms
        else:
            s.strays += 1

    @handle()
    def on_any(self, ctx: HandlerContext[WaitState], m):
        """Any other message: read and dropped (timing.md Part I)."""
        ctx.state.strays += 1

    # ---- its states ------------------------------------------------------------------------------------

    def cancelled(self, ctx: TransitionContext[WaitState]) -> bool:
        """Its view holds both ends of its channel, or no end at all: nobody waits for its ``woke``."""
        return ctx.view.closed

    @state(SLEEP)
    def sleep(self, ctx: TransitionContext[WaitState]):
        """Hold the slot until ``until_ms`` (``timing.wait_until``). Waits for: the time. Sends: nothing.
        Next: ``ANSWER`` at the time; ``ENDED`` if cancelled; else ``RetryLater(0)`` after one slice, no commit."""
        s = ctx.state
        if self.cancelled(ctx):
            return ctx.enter(ENDED)
        if timing.wait_until(timing.Deadline(s.until_ms), s.slice_ms):
            return ctx.enter(ANSWER)
        raise RetryLater(0, "a Wait sleeps: its next slice")

    @state(ANSWER)
    def answer(self, ctx: TransitionContext[WaitState]):
        """Send ``woke {id}`` once and give the end back, in one commit with ``ENDED``. Waits for: nothing.
        Sends: ``woke``; its end over itself. Next: ``ENDED`` (cancelled: at once, nothing sent)."""
        if self.cancelled(ctx):
            return ctx.enter(ENDED)
        for e in ctx.view.endpoints:        # one: its end of the channel to its parent
            ctx.send(e, P.Woke(ctx.state.id))
            ctx.transfer(e, via=e)
        ctx.enter(ENDED)

    @state(ENDED)
    def ended(self, ctx: TransitionContext[WaitState]):
        """Close the channel if it holds both ends, and terminate, in the first commit of an activation.
        Waits for: nothing unread on the channel. Sends: nothing. Next: none."""
        for e in ctx.view.endpoints:
            if e.sign == "+" and ctx.owns(e.dual) and not ctx.view.unread(e) and not ctx.view.unread(e.dual):
                ctx.close(e)
        if not ctx.view.endpoints:
            ctx.terminate()
