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
from entelia_std import bounds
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


class Bench:
    """One service and its callers, whom the test plays: caller ``a`` has ``b.out["a"]``, the service the other end."""

    def __init__(self, program, make, callers: str = "ab", others: tuple = ()) -> None:
        """``make``: the service's state, from its ends by name. ``others``: programs it calls, or spawns."""
        for p in (program, *others):
            p.budget = Budget(bytes=bounds.commit_bytes())  # as ``runtime.worker`` gives it: ``bounds`` counts on it
        self.s = System([program, *others])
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
