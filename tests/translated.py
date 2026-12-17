"""One commit of a program on a given view: what a Worker that dies right after it leaves. Also for programs that are
still written on the declarative SDK (``translate``)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from entelia import codec, errors, program
from entelia.budget import Budget, effective
from entelia.execution import check
from entelia.standard import StandardExecutor
from entelia.wire import Endpoint, Input, Payload, Right, View
from entelia_std import bounds
from entelia_std import protocol as P


class _Once:
    """What ``raw.Activation`` wraps: a right that ends with its first commit."""

    def __init__(self, view: View, x: int, n: int, budget: Any, inputs: Any) -> None:
        self.right, self.budget = Right("it", "test", x, n, view, 0), effective(budget, None, None)
        self.ended = self.spent = False
        self.deadline_left_ms, self.steps, self.after = None, None, None
        self.pending, self.taken = list(inputs), ()

    @property
    def view(self) -> View:
        return self.right.view

    def inputs(self) -> list:
        return self.pending

    def commit(self, execution: Any, inputs: Any = (), refusal: bool = False) -> None:
        self.steps, self.taken, self.ended = list(execution.steps), tuple(inputs), True
        self.after = check(self.view, self.right.n, self.steps) if self.steps else self.view
        raise errors.ActivationOver("the Worker dies here")


def translate(p: Any, view: View, *, x: int = 7, n: int = 1, inputs: Any = (), trace: bool = True) -> Any:
    """``kind`` (``step``, or another word at rest), ``steps`` and ``states[-1]``."""
    if not isinstance(p, StandardExecutor):
        return program.translate(p, view, x=x, n=n, inputs=inputs, trace=trace)
    # the budget as ``runtime.worker`` gives it: ``bounds`` counts on it
    act = _Once(view, x, n, Budget(bytes=bounds.commit_bytes()), [i if isinstance(i, Input) else Input(*i, submitted_ms=0) for i in inputs])
    try:
        p.run(act)
    except errors.ActivationOver:
        if not act.ended:
            raise
    if not act.steps and not act.taken:
        return SimpleNamespace(kind="done", steps=[], states=[], inputs=())
    found = codec.decode_typed(act.after.data) if act.after is not None else None
    return SimpleNamespace(kind="step", steps=act.steps, inputs=act.taken, states=[p.State.from_value(found[1])] if found else [None])


def typed(p: Any, s: Any) -> Payload:
    """``s`` as an executor of ``p`` has it."""
    return codec.typed(p.type, s.to_value()) if isinstance(p, StandardExecutor) else p.typed_state(s)


def settle_user(program: Any, s: Any, inputs: Any = ()) -> tuple[Any, list]:
    """A program with no channels, run on ``inputs`` until it rests: its state and its commits."""
    commits, inputs = [], list(enumerate(inputs))
    while True:
        c = translate(program, View(typed(program, s), {}), inputs=inputs)
        inputs = []
        if c.kind != "step":
            return s, commits
        commits.append(c)
        s = c.states[-1]


def written(commits, to: Endpoint | None = None, cls=P.Reply) -> list:
    out = []
    for c in commits:
        for st in c.steps:
            if type(st).__name__ == "Write" and (to is None or st.ep == to):
                for m, _ in st.value.items():
                    v = cls.from_bytes(m)
                    if type(v) is cls:
                        out.append(v)
    return out


def calls(*items: tuple[int, dict]) -> Payload:
    return Payload([m for k, req in items for m, n in P.Call(k, req).payload().items() for _ in range(n)])
