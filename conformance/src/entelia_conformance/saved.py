"""Real histories kept as evidence: a retained history as ``M0`` and its journal, and the states
after every prefix rebuilt from them by ``replay`` (DEM D3: the realized steps of api.md §2.4, each
applied to the executors' data and the channels).

A saved history is what the mutation tests start from. A mutation changes the journal (or the
states) of a history a real deployment committed, so what it shows is that a checker refuses *that*
change to a history it otherwise accepts. ``replay`` is checked against the Engine's own snapshots
whenever a history is saved (``save``), so it is no second source of truth."""

from __future__ import annotations

import copy
import gzip
import json
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, overload

from .checks import Snapshot, key


def _payload(value: list) -> dict[str, int]:
    out: dict[str, int] = {}
    for m in value:
        out[m["msg"]] = out.get(m["msg"], 0) + m["count"]
    return out


def _json(p: dict[str, int]) -> list:
    import base64
    return [{"msg": m, "count": n} for m, n in sorted(p.items(), key=lambda kv: base64.b64decode(kv[0])) if n]


def _plus(a: list, b: list) -> list:
    p = _payload(a)
    for m, n in _payload(b).items():
        p[m] = p.get(m, 0) + n
    return _json(p)


def apply(state: dict, record: dict) -> None:
    """The realized steps of one record applied to ``state`` (a snapshot's executors and channels)."""
    ex, ch = state["executors"], state["channels"]
    reader = record["actor"]
    for st in record["steps"]:
        op = st["op"]
        if op == "comp":
            ex[st["actor"]]["data"] = st["data"]
        elif op == "write":
            ex[reader]["data"] = st["rest"]
            side = ch[key(st["ep"]["chan"])][st["ep"]["sign"]]
            side["h"] = _plus(side["h"], st["value"])
        elif op == "read":  # ``ep``: the end the message was written through, the dual of the reader's
            ch[key(st["ep"]["chan"])][st["ep"]["sign"]]["h"] = st["rest"]
            ex[reader]["data"] = _plus(ex[reader]["data"], st["value"])
        elif op in ("spawn", "dup"):
            other = st["child"] if op == "spawn" else st["target"]
            if op == "spawn":
                ex[st["child"]] = {"data": st["init"]}
            dual = "-" if st["sign"] == "+" else "+"
            ch[key(st["chan"])] = {st["sign"]: {"owner": st["actor"], "h": []}, dual: {"owner": other, "h": []}}
        elif op == "xfer":
            ch[key(st["ep"]["chan"])][st["ep"]["sign"]]["owner"] = st["target"]
        elif op == "close":
            del ch[key(st["chan"])]
        elif op == "term":
            del ex[st["actor"]]
        else:
            raise ValueError(f"an unknown realized step {op!r}")


class Replayed(Sequence[Snapshot]):
    """The states after every prefix of ``records``, from ``M0``, computed going forward: a state
    shares with the one before it what its commit did not touch, so each commit decodes only the
    data it changed. The last few are kept; going further back starts again from ``M0``."""

    KEEP = 8

    def __init__(self, m0: dict, records: Sequence[dict]) -> None:
        self._m0, self._records = m0, records
        self._restart()

    def _restart(self) -> None:
        self._state = copy.deepcopy({"executors": self._m0["executors"], "channels": self._m0["channels"]})
        self._kept = OrderedDict({0: Snapshot(copy.deepcopy(self._state))})

    def __len__(self) -> int:
        return len(self._records) + 1

    @overload
    def __getitem__(self, i: int) -> Snapshot: ...
    @overload
    def __getitem__(self, i: slice) -> list[Snapshot]: ...

    def __getitem__(self, i: int | slice) -> Snapshot | list[Snapshot]:
        if isinstance(i, slice):
            return [self[k] for k in range(*i.indices(len(self)))]
        i = i + len(self) if i < 0 else i
        if not 0 <= i < len(self):
            raise IndexError(i)
        if i not in self._kept and i < next(reversed(self._kept)):
            self._restart()
        while i not in self._kept:
            n = next(reversed(self._kept))
            self._kept[n + 1] = self._next(self._kept[n], self._records[n])
            if len(self._kept) > self.KEEP:
                self._kept.popitem(last=False)
        return self._kept[i]

    def _next(self, last: Snapshot, record: dict) -> Snapshot:
        apply(self._state, record)
        ex, ch = self._state["executors"], self._state["channels"]
        touched = {record["actor"], *(s["child"] for s in record["steps"] if s["op"] == "spawn"),
                   *(s["actor"] for s in record["steps"] if s["op"] == "comp")} & set(ex)
        one = Snapshot({"executors": {c: copy.deepcopy(ex[c]) for c in touched}, "channels": {}})
        one.states = {c: one.states.get(c) or last.states[c] for c in ex if c in one.states or (c in last.states and c not in touched)}
        one.data = {c: one.data[c] if c in touched else last.data[c] for c in ex}
        changed = {key(c) for c in (s.get("chan") or s.get("ep", {}).get("chan") for s in record["steps"]) if c}
        one.channels = {c: copy.deepcopy(v) if c in changed else last.channels[c] for c, v in ch.items()}
        return one


def replay(m0: dict, records: Iterable[dict]) -> Sequence[Snapshot]:
    """The states after every prefix of ``records``, from ``M0``."""
    return Replayed(m0, list(records))


def _same(a: dict, b: dict) -> bool:
    def norm(s: dict) -> Any:
        return ({c: _payload(e["data"]) for c, e in s["executors"].items()},
                {c: {g: (v[g]["owner"], _payload(v[g]["h"])) for g in "+-"} for c, v in s["channels"].items()})
    return norm(a) == norm(b)


def check_replay(snapshot: Callable[[int], dict], records: Sequence[dict]) -> dict:
    """``M0``, once the replay of ``records`` from it was compared with the Engine's snapshot at the end and at eight
    points between (``snapshot(i)`` is the state after the prefix ``i``)."""
    m0 = snapshot(0)
    n = len(records)
    points = sorted({n, *(n * k // 8 for k in range(8))})
    state = copy.deepcopy({"executors": m0["executors"], "channels": m0["channels"]})
    for i in range(n + 1):
        if i:
            apply(state, records[i - 1])
        if i in points and not _same(state, snapshot(i)):
            raise AssertionError(f"the replay differs from the Engine's snapshot at {i}")
    return {"executors": m0["executors"], "channels": m0["channels"]}


def history(snapshot: Callable[[int], dict], records: Sequence[dict]) -> Sequence[Snapshot]:
    """The states after every prefix of ``records``, as ``checks.history`` reads them from the Engine, but replayed here
    from ``M0`` (``check_replay``: compared with the Engine at nine points). The Engine rebuilds the state after a
    prefix by replaying the journal up to it, so reading every prefix from it takes time quadratic in the journal's
    length: a deployment test with some thousands of large commits did not finish its checks in 25 minutes.

    The states are ``Replayed``: the same ``apply`` the comparison checked, computed going forward, so a checker's
    pass over the history decodes only what each commit changed (``records`` stay as they are, a ``Spilled`` journal
    read one record at a time). ``tests/test_saved_history.py`` shows them equal to every state decoded whole."""
    return Replayed(check_replay(snapshot, records), records)


def save(path: Path, snapshot: Callable[[int], dict], records: Sequence[dict], **more: Any) -> None:
    """Writes ``M0``, the records and ``more`` (what the checks of that deployment also take), the replay checked
    (``check_replay``)."""
    doc = {"m0": check_replay(snapshot, records), "records": list(records), **more}
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(path, "wb", mtime=0) as f:
        f.write(json.dumps(doc, sort_keys=True).encode())


def load(path: Path) -> dict:
    with gzip.open(path, "rt") as f:
        return json.load(f)
