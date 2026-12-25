"""The retained history read commit by commit, as the Lean statements read it: each commit's view
(the committed state before it), its final state, and its realized steps from the journal. The
contract checkers of this package (``contracts``) are written on it.

Formal's ``CommittedExecution`` (``cm.view``, ``cm.steps``, ``commitFinalView cm``) is ``Commit``:
``view`` and ``final`` are the actor's decoded states before and after, ``final`` ``None`` when the
commit ends it. An endpoint is written as text, ``<channel><sign>``, so that a reference in a state,
in a message and in a step compare. Occurrences keep their multiplicity.

Nothing here reads a program: messages are decoded as maps with a text field ``p``."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from entelia import codec
from entelia.wire import unb64

from .checks import Snapshot, key


def end(ref: Any) -> str | None:
    """The text of an endpoint reference, or ``None`` if it is none."""
    if not isinstance(ref, dict) or set(ref) != {"chan", "sign"}:
        return None
    try:
        return key(ref["chan"]) + ref["sign"]
    except (KeyError, TypeError, ValueError):
        return None


def dual(e: str) -> str:
    return e[:-1] + ("-" if e[-1] == "+" else "+")


def chan(e: str) -> str:
    return e[:-1]


def messages(payload: list) -> Iterator[dict]:
    """Each occurrence of a standard message in a payload; other bytes are skipped."""
    for m in payload:
        try:
            v = codec.decode(unb64(m["msg"]))
        except Exception:  # noqa: BLE001 — not the codec's data model: no standard message
            continue
        if isinstance(v, dict) and isinstance(v.get("p"), str):
            for _ in range(m["count"]):
                yield v


class Past:
    """What the earlier commits of each executor's retained history showed."""

    def __init__(self) -> None:
        self.closed: dict[str, dict[str, int]] = defaultdict(dict)  # executor → channel → the commit that closed it
        self.calls: dict[tuple, list] = defaultdict(list)  # (executor, end, κ) → [(i, q)], each call read


class Commit:
    """``h[i-1] → h[i]``, taken by ``actor``."""

    def __init__(self, i: int, before: Snapshot, after: Snapshot, record: dict, past: Past) -> None:
        self.i, self.before, self.after, self.past = i, before, after, past
        self.actor: str = record["actor"]
        self.steps: list[dict] = record["steps"]
        # the decoded state is recorded JSON; both None when the actor has no standard state, and
        # the contracts read ``view`` after checking ``type``
        self.type: str | None
        self.view: Any
        self.type, self.view = before.states.get(self.actor, (None, None))
        final = after.states.get(self.actor)
        self.final = final[1] if final is not None else None
        self.ended = any(s["op"] == "term" for s in self.steps)
        self.reads: list[tuple[str, dict]] = []
        self.writes: list[tuple[str | None, dict]] = []
        self.dups: list[tuple[str | None, str]] = []  # (across, the actor's new end)
        self.spawns: list[tuple[str, str]] = []  # (the actor's new end, the child)
        self.transfers: list[tuple[str | None, str | None, str]] = []  # (end, over, to whom)
        self.closes: set[str] = set()
        for s in self.steps:
            op = s["op"]
            if op == "read":  # the step names the end the message was written through
                e = end(s["ep"])
                for m in messages(s["value"]):
                    assert e is not None  # ``dual`` fails on None: a read step names an end
                    self.reads.append((dual(e), m))
            elif op == "write":
                self.writes += [(end(s["ep"]), m) for m in messages(s["value"])]
            elif op == "dup":
                self.dups.append((end(s["via"]), key(s["chan"]) + s["sign"]))
            elif op == "spawn":
                self.spawns.append((key(s["chan"]) + s["sign"], s["child"]))
            elif op == "xfer":
                self.transfers.append((end(s["ep"]), end(s["via"]), s["target"]))
            elif op == "close":
                self.closes.add(key(s["chan"]))

    def allocated(self) -> set[str]:
        """The channels this commit allocates (``CommittedExecution.Allocates``)."""
        return {chan(e) for _, e in self.dups} | {chan(e) for e, _ in self.spawns}

    def closed_before(self, e: str) -> bool:
        """An earlier commit of the actor's history closed ``e``'s channel."""
        return chan(e) in self.past.closed[self.actor]

    def closed_by(self, e: str) -> bool:
        """``ClosedBy``: this commit or an earlier one of the actor's history closed it."""
        return chan(e) in self.closes or self.closed_before(e)

    def call_read(self, e: str | None, k: Any, accept: Callable[[dict], bool] = lambda q: True) -> list[tuple[int, dict]]:
        """The reads of a ``call(k, q)`` through ``e`` in this commit or an earlier one."""
        return [(i, q) for i, q in self.past.calls[self.actor, e, k] if accept(q)]

    def owns(self, e: str | None, after: bool = True) -> bool:
        if not e:
            return False
        s = self.after if after else self.before
        c = s.channels.get(chan(e))
        return c is not None and c[e[-1]]["owner"] == self.actor


class Contract:
    """One contract, checked commit by commit. ``bad`` are the violations, each tagged
    ``[<name>/<rule>]``; ``met`` counts the situations the rules are about, as evidence that a
    history exercises them."""

    name = ""

    def __init__(self) -> None:
        self.bad: list[str] = []
        self.met: Counter[str] = Counter()

    def fail(self, rule: str, c: Commit, text: str) -> None:
        self.bad.append(f"[{self.name}/{rule}] J≤{c.i} {c.actor}: {text}")

    def step(self, c: Commit) -> None:
        raise NotImplementedError


def commits(h: Sequence[Snapshot], records: Sequence[dict]) -> Iterator[Commit]:
    past = Past()
    for i in range(1, min(len(h), len(records) + 1)):
        c = Commit(i, h[i - 1], h[i], records[i - 1], past)
        for e, m in c.reads:
            if m["p"] == "call" and isinstance(m.get("req"), dict):
                past.calls[c.actor, e, m.get("key")].append((i, m["req"]))
        yield c
        for ch in c.closes:
            past.closed[c.actor][ch] = i


def outcome(out: Any) -> str | None:
    """``ok``, ``refused`` or ``uncertain`` (SEL3 ``Outcome``; a refusal claims nothing)."""
    return next(iter(out)) if isinstance(out, dict) and len(out) == 1 else None


def ok(out: Any) -> Any:
    return out["ok"] if outcome(out) == "ok" else None
