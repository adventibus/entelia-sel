"""Standard executors in one process, without a server (``entelia.testing.system``): the whole history is judged
by SEL's contract checkers, and a scenario runs again with the Worker dying after every one of its commits."""

from __future__ import annotations

import base64
from types import SimpleNamespace

from entelia import codec, packages
from entelia.budget import Budget
from entelia.testing.system import System
from entelia_conformance import checks
from entelia_conformance.contracts import checked
from entelia_core.wait import SLEEP, Wait
from entelia_std import bounds, timing
from entelia_std import protocol as P


def replies(player) -> dict:
    """What the executor the test plays was answered, by key."""
    return {m.key: m.out for m in player.read(P.Reply)}


def judged(s: System, played: tuple[str, ...] = ()) -> None:
    """No contract broken in any committed state, and nothing at rest still owes an answer. ``played``: what the
    test itself does as an executor, and is not judged."""
    h = [checks.Snapshot(x) for x in s.history]
    bad = checked(h, s.records, lambda principal, action: False)[0] + checks.member_records(h) + checks.acyclic(h) \
        + checks.declared_contracts(h)
    bad = [b for b in bad if not any(p in b for p in played)]
    assert bad == [], bad[:6]
    for name, e in s.executors.items():
        if e.declared is not None and codec.decode_typed(e.data) is not None:
            assert s.state(name).answers == []


class Timed(System):
    """``System``, whose ``run`` also ends where every executor left only waits for a time it asked for and its last
    wake by that time found nothing to do (README §8a: a rest with a timed duty pending wakes at least every tick). The
    test moves ``time`` (and the executors' clocks) on; ``run`` then wakes such an executor once its time has come, and
    at once for anything new, as before.

    A ``std.wait`` (timing.md) sleeping before its ``until_ms`` by ``timing.clock`` is not activated: it rests, as a
    Worker's sleeping activation commits nothing, until the test moves the clock past its time or its channel closes.
    An ``earlier`` sent to it is read at the start of its next slice: here at the latest, ``slice_ms`` of the system's
    time after it was first seen; from then on it sleeps until the earliest time it was told (a Worker's activation
    would read it each slice and sleep on). It is always among the programs."""

    def __init__(self, programs, *a, **kw) -> None:
        programs = list(programs)
        super().__init__([*programs, *([] if Wait in programs else [Wait])], *a, **kw)
        self.waited: dict[str, object] = {}     # an executor that rested with a hint: the context it saw then
        self.idle: dict[str, object] = {}       # one whose wake by its time changed nothing: that context
        self.rested_at: dict[str, int] = {}     # when it last rested with a hint
        self.at: list[int] = []                 # the time of each entry of ``journal``
        self.mail_at: dict[str, int] = {}       # a sleeping Wait with a message unread: when it was first seen

    def sleeping(self, name: str) -> bool:
        """A ``std.wait`` in ``SLEEP`` before its time, with its channel open: its activation would only sleep."""
        found = codec.decode_typed(self.executors[name].data)
        if found is None or found[0] != Wait.type:
            return False
        w, until = self.state(name), self.state(name).until_ms
        mail = [m for p in self.executors[name].endpoints for m, _ in self.incoming[p].items()]
        if not mail:
            self.mail_at.pop(name, None)
        elif self.time >= self.mail_at.setdefault(name, self.time) + w.slice_ms:     # its next slice has begun
            told = [x.until_ms for m in mail if isinstance(x := P.Earlier.from_bytes(m), P.Earlier) and P.is_earlier(x)]
            until = min([until, *told])
        return w.step == SLEEP and until > timing.clock() and not self.context(name).closed()

    def activate(self, name: str) -> None:
        e, seen, commits = self.executors[name], self.context(name), len(self.journal)
        woken = self.waited.get(name) == seen and not self.inputs.get(name)
        super().activate(name)
        self.at += [self.time] * (len(self.journal) - len(self.at))
        later = e.not_before > self.time and e.rested is None
        self.waited.pop(name, None)
        self.idle.pop(name, None)
        if later:
            self.waited[name], self.rested_at[name] = self.context(name), self.time
            if woken and len(self.journal) == commits:
                self.idle[name] = self.waited[name]

    def resting(self, name: str) -> bool:
        e = self.executors[name]
        return self.sleeping(name) or self.idle.get(name, self) == self.context(name) and not self.inputs.get(name) \
            and e.not_before > self.time

    def run(self, limit: int = 10_000) -> None:
        turn = 0
        for _ in range(limit):
            for n, e in self.executors.items():
                if e.rested is not None and (e.rested != self.context(n) or self.inputs.get(n)):
                    e.not_before, e.rested = 0, None
            names = [n for n in self.executable() if not self._waits_for_input(n) and not self.resting(n)]
            if not names:
                return
            now = [n for n in names if self.executors[n].not_before <= self.time]
            if not now:
                self.time = min(self.executors[n].not_before for n in names)
                continue
            turn += 1
            self.time += 1
            self.activate(now[turn % len(now)])
        raise AssertionError(f"still executable after {limit} activations: {self.executable()}")


def taken_within_a_tick(b: "Bench", who, call: tuple, tick: int) -> dict:
    """README §8a: a call that arrives while the service rests with a timed duty pending is taken at most one tick
    after that rest (its hint), never at the duty's own time. Its answer."""
    s = b.s
    assert "it" in s.waited, "it rests with a timed duty pending"
    rested, n = s.rested_at["it"], len(s.journal)
    key = call[0]
    out = b.ask(who, call)[key]
    first = next(i for i in range(n, len(s.journal)) if s.journal[i][0] == "it")
    assert s.at[first] - rested <= tick + 1, (rested, s.at[first])
    return out


class Bench:
    """One service and its callers, whom the test plays: caller ``a`` has ``b.out["a"]``, the service the other end."""

    def __init__(self, program, make, callers: str = "ab", others: tuple = ()) -> None:
        """``make``: the service's state, from its ends by name. ``others``: programs it calls, or spawns."""
        for p in (program, *others):
            p.budget = Budget(bytes=bounds.commit_bytes())  # as ``runtime.worker`` gives it: ``bounds`` counts on it
        self.s = Timed([program, *others])
        self.s.keep = True
        pairs = {n: self.s.channel() for n in callers}
        self.out = {n: p[0] for n, p in pairs.items()}
        self.own = {n: p[1] for n, p in pairs.items()}
        self.s.add("it", program, program.State(), self.own.values())
        self.s.executors["it"].data = codec.typed(program.type, make(SimpleNamespace(**self.own)).to_value())  # any state, not only an initial one
        self.me = self.s.outside("u", self.out.values())

    @property
    def state(self):
        return self.s.state("it")

    @property
    def commits(self) -> list:
        return [steps for name, _, steps in self.s.journal if name == "it" and steps]

    def send(self, who, *messages) -> None:
        for m in messages:
            self.me.send(self.out[who] if isinstance(who, str) else who, m if not isinstance(m, tuple) else P.Call(*m))

    def ask(self, who, *calls) -> dict:
        """Sends ``(key, request)``s together, lets the service rest, and reads the answers: by key."""
        self.send(who, *calls)
        self.s.run()
        return {m.key: m.out for m in self.me.read(P.Reply, self.out[who] if isinstance(who, str) else who)}

    def give_back(self, who) -> None:
        e = self.out[who] if isinstance(who, str) else who
        self.me.give(e, via=e)
        self.s.run()

    def kept(self) -> list[tuple]:
        return [(k.job.key, k.st.value) for k in self.state.record]


def data(program, **params) -> list[dict]:
    """An executor's initial data, as the Engine's initial configuration gives it."""
    b = packages.initial_payload(program.type, params)
    return [{"msg": base64.b64encode(m).decode(), "count": c} for m, c in b.items()]


def steps(s: System, name: str = "it", first: str = "SERVE") -> list[str]:
    """The control states an executor's committed states went through, a run of one state once (``first`` for a
    state that does not write its default)."""
    seen: list[str] = []
    for h in s.history:
        at = checks.Snapshot(h).states.get(name)
        step = at[1].get("step", first) if at else None
        if step and (not seen or seen[-1] != step):
            seen.append(step)
    return seen
