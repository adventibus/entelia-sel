"""The quick tier: the implementation's executors in one process, without a server (the SDK's
``entelia.testing.system.System``), the test playing its caller as an outside executor that only writes and reads
messages. Same interface as ``contract_harness.Running`` for what the tests use, but no Worker to lose or restart.

The SDK's in-process system gives an executor no Worker configuration and no effect ledger. The implementation's
entry in ``contract_impls`` gives them instead (``Impl.inprocess``): it sets them up in this process around the test,
with its own configuration hooks, and takes them down after. An implementation without one runs on the composed tier
only.

Time is real, as on a Worker: the test waits for an answer (``until``) while the system runs. A ``std.wait`` (timing.md
Part I: it never sends before its ``until_ms``) is not activated before its time unless something came for it: here
its activation would only hold the one thread asleep, as it holds one Worker slot.
"""

from __future__ import annotations

import itertools
import time
from typing import Any

from entelia import codec, packages
from entelia.testing.system import Outside, System
from entelia.wire import Endpoint

from contract_harness import CLIENT, Ends, Impl, until  # noqa: F401  (until: the same polling helper)

WAIT = "std.wait"


class _Raw:
    """Reads every message as its decoded value (``Outside.read`` takes a class with ``from_bytes``)."""

    def __init__(self, value: Any) -> None:
        self.value = value

    @classmethod
    def from_bytes(cls, m: bytes) -> Any:
        try:
            return cls(codec.decode(m))
        except codec.EncodingError:
            return cls(None)


class _Installed(dict):
    """The programs by type: a type an executor spawns is found among the installed packages, as a Worker hosting
    them would (``entelia.packages.program``)."""

    def __missing__(self, type_: str):
        self[type_] = packages.program(type_)
        return self[type_]


class _System(System):
    """``System`` in real time: a ``std.wait`` before its ``until_ms``, with nothing come for it and its channel not
    given back to it, rests; and an executor that asked to be offered again later is offered again only then, by the
    wall clock (the SDK's system counts its own steps)."""

    def __init__(self, programs) -> None:
        super().__init__(programs)
        self.programs = _Installed(self.programs)
        self.later: dict[str, float] = {}       # name → the wall time it asked to be offered again at

    def _sleeping(self, name: str) -> bool:
        found = codec.decode_typed(self.executors[name].data)
        if found is None or found[0] != WAIT or not isinstance(found[1], dict):
            return False
        until_ms = found[1].get("until_ms")
        e = self.executors[name]
        mail = any(self.incoming[p] for p in e.endpoints)
        both = any(p.dual in e.endpoints for p in e.endpoints)
        return isinstance(until_ms, int) and until_ms > time.time() * 1000 and not mail and not both

    def executable(self) -> list[str]:
        now = time.monotonic()
        return [n for n in super().executable() if not self._sleeping(n) and self.later.get(n, 0) <= now]

    def activate(self, name: str) -> None:
        e = self.executors.get(name)
        before = self.time
        super().activate(name)
        if e is not None and e.not_before > self.time and e.rested is None:      # ``RetryLater(after_ms)``
            self.later[name] = time.monotonic() + (e.not_before - before) / 1000
            e.not_before = 0
        else:
            self.later.pop(name, None)


class Quick:
    def __init__(self, impl: Impl, env: Any) -> None:
        assert impl.inprocess is not None, f"{impl} runs on a Worker only"
        self.impl, self.env, self.dir = impl, env, env.dir
        ends = Ends()
        made = impl.build(ends, env)
        types = sorted({t for t, _ in made.values()} | {WAIT})
        programs = [packages.program(t) for t in types]
        self._setup = impl.inprocess(env, programs)
        self._setup.__enter__()
        try:
            self.system = _System(programs)
            chans = {k: self.system.channel() for k in range(len(ends.channels))}   # init(k): (+, -)
            owned: dict[int, list[Endpoint]] = {}
            for c in ends.channels:
                plus, minus = chans[c["id"]]
                owned.setdefault(c["plus"]["owner"], []).append(plus)
                owned.setdefault(c["minus"]["owner"], []).append(minus)
            self.names = dict(ends.ids)
            self.client: Outside = self.system.outside(CLIENT, owned.get(0, []))
            for name, (type_, init) in made.items():
                program = packages.program(type_)
                value = codec.decode_typed(packages.initial_payload(type_, init))[1]
                self.system.add(name, program, program.State.from_value(value), owned.get(ends.id(name), []))
        except BaseException:
            self._setup.__exit__(None, None, None)
            raise
        self.ends = ends
        self.inbox: list[dict] = []
        self._keys = itertools.count(1)
        self._ids = itertools.count()
        self.made: dict[str, dict] = {}

    # ---- running --------------------------------------------------------------------------------------------

    def _settle(self) -> None:
        self.system.run()
        for p in sorted(self.client.endpoints, key=Endpoint.sort_key):
            for x in self.client.read(_Raw, p):
                self.inbox.append({"on": p.to_json(), "m": x.value})

    def client_state(self) -> dict:
        self._settle()
        return {"inbox": list(self.inbox), "made": dict(self.made)}

    def end(self, role: str) -> dict:
        return self.ends.client[role]

    def do(self, *steps: dict, wait: bool = True) -> None:
        self._settle()
        for step in steps:
            if "send" in step:
                self.client.send(Endpoint.from_json(step["send"]["end"]), codec.encode(step["send"]["msg"]))
            elif "give" in step:
                self.client.give(Endpoint.from_json(step["give"]["end"]), Endpoint.from_json(step["give"]["via"]))
            else:
                raise AssertionError(f"not offered by the quick tier: {step}")
        self._settle()

    @staticmethod
    def send_step(end: dict, msg: dict) -> dict:
        return {"send": {"end": end, "msg": msg}}

    def send(self, end: dict, msg: dict, *more: dict) -> None:
        self.do(self.send_step(end, msg), *more)

    def key(self) -> int:
        return next(self._keys)

    def call(self, end: dict, req: dict, key: Any = None, *more: dict) -> Any:
        key = self.key() if key is None else key
        self.do(self.send_step(end, {"p": "call", "key": key, "req": req}), *more)
        return key

    def messages(self, end: dict | None = None) -> list[dict]:
        return [x["m"] for x in self.client_state()["inbox"] if end is None or x["on"] == end]

    def replies(self, end: dict, key: Any) -> list[dict]:
        return [m for m in self.messages(end) if isinstance(m, dict) and m.get("p") == "reply" and m.get("key") == key]

    def answer(self, end: dict, key: Any, timeout: float = 60.0, nth: int = 1) -> dict:
        got = until(lambda: len(r := self.replies(end, key)) >= nth and r, timeout, f"reply {nth} to key {key!r}")
        assert len(got) == nth, f"{nth} replies expected to key {key!r}: {got}"
        return got[nth - 1]["out"]

    def ask(self, end: dict, req: dict, key: Any = None, timeout: float = 60.0, nth: int = 1) -> dict:
        return self.answer(end, self.call(end, req, key), timeout, nth)

    def returned(self, end: dict, key: Any) -> bool:
        dual = {"chan": end["chan"], "sign": "-" if end["sign"] == "+" else "+"}
        return any(isinstance(m, dict) and m.get("p") == "call" and m.get("key") == key for m in self.messages(dual))

    def answered_or_returned(self, end: dict, key: Any, timeout: float = 60.0) -> dict | None:
        until(lambda: self.replies(end, key) or self.returned(end, key), timeout, f"key {key!r} answered or returned")
        r = self.replies(end, key)
        assert len(r) <= 1, r
        return r[0]["out"] if r else None

    def silent(self, end: dict, key: Any, seconds: float = 3.0) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.replies(end, key):
                return False
            time.sleep(0.1)
        return True

    def dup(self, end: dict) -> dict:
        """A plain duplicate of ``end``, made by the client: a new channel, one end the client's, the other given to
        whoever holds the other end of ``end`` (as the Engine's ``dup`` step does)."""
        self._settle()
        via = Endpoint.from_json(end)
        assert via in self.client.endpoints, "not the client's end"
        mine, theirs = self.system.channel()
        owner = next(n for n, e in self.system.executors.items() if via.dual in e.endpoints)
        self.client.endpoints.add(mine)
        self.system.executors[owner].endpoints.add(theirs)
        self._settle()
        return mine.to_json()

    def give(self, end: dict, via: dict, *more: dict) -> None:
        self.do({"give": {"end": end, "via": via}}, *more)

    def give_back(self, end: dict) -> None:
        self.give(end, end)

    def executor_alive(self, name: str) -> bool:
        self._settle()
        return name in self.system.executors

    def wait_gone(self, name: str, timeout: float = 60.0) -> None:
        until(lambda: not self.executor_alive(name), timeout, f"{name} ended")

    def stop(self) -> list[str]:
        self._setup.__exit__(None, None, None)
        return []
