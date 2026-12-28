"""The quick tier: the implementation's executors in one process, without a server (the SDK's
``entelia.testing.system.System``), the test playing its caller as an outside executor that only writes and reads
messages. Same interface as ``contract_harness.Running`` for what the tests use.

Only an implementation that needs no Worker configuration can run here: the SDK's in-process system gives an
executor no Worker configuration, and setting one would mean importing the implementation's own runtime. The
others run on the composed tier (``contract_harness``) only.
"""

from __future__ import annotations

import itertools
from typing import Any

from entelia import codec, packages
from entelia.testing.system import Outside, System
from entelia.wire import Endpoint

from contract_harness import CLIENT, Ends, Impl, until  # noqa: F401  (until: the same polling helper)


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


class Quick:
    def __init__(self, impl: Impl, env: Any) -> None:
        self.impl, self.env = impl, env
        ends = Ends()
        made = impl.build(ends, env)
        types = {t for t, _ in made.values()}
        self.system = System([packages.program(t) for t in sorted(types | {"std.wait"})])   # std.wait: timing.md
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
        self.ends = ends
        self.inbox: list[dict] = []
        self._keys = itertools.count(1)

    # ---- running --------------------------------------------------------------------------------------------

    def _settle(self) -> None:
        self.system.run()
        for p in sorted(self.client.endpoints, key=Endpoint.sort_key):
            for x in self.client.read(_Raw, p):
                self.inbox.append({"on": p.to_json(), "m": x.value})

    def client_state(self) -> dict:
        self._settle()
        return {"inbox": list(self.inbox)}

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
        got = self.replies(end, key)
        assert len(got) == nth, f"{nth} replies expected to key {key!r}: {got}"
        return got[nth - 1]["out"]

    def ask(self, end: dict, req: dict, key: Any = None, timeout: float = 60.0, nth: int = 1) -> dict:
        return self.answer(end, self.call(end, req, key), timeout, nth)

    def returned(self, end: dict, key: Any) -> bool:
        dual = {"chan": end["chan"], "sign": "-" if end["sign"] == "+" else "+"}
        return any(isinstance(m, dict) and m.get("p") == "call" and m.get("key") == key for m in self.messages(dual))

    def answered_or_returned(self, end: dict, key: Any, timeout: float = 60.0) -> dict | None:
        r = self.replies(end, key)
        assert len(r) <= 1 and (r or self.returned(end, key)), (r, key)
        return r[0]["out"] if r else None

    def give(self, end: dict, via: dict, *more: dict) -> None:
        self.do({"give": {"end": end, "via": via}}, *more)

    def give_back(self, end: dict) -> None:
        self.give(end, end)

    def executor_alive(self, name: str) -> bool:
        self._settle()
        return name in self.system.executors

    def wait_gone(self, name: str, timeout: float = 60.0) -> None:
        assert not self.executor_alive(name), f"{name} still there"

    def stop(self) -> list[str]:
        return []
