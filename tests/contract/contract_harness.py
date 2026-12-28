"""A deployment for black-box contract tests: an Engine (``entelia.testing``'s server, its history checked on the
oracle), the implementation under test on Workers started from its installed packages by name
(``entelia.worker_cli``), and the test's own caller (``contract_client.Client``) on an SDK Worker in this process.

Nothing here knows an implementation. An implementation is named in ``contract_impls`` by its packages, its Worker
configuration and the initial executors it is made of (type name and creation init, as plain data); the executors
are made from their packages' initialization descriptors (``entelia.packages.initial_payload``).
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from entelia import codec, packages
from entelia.worker import Worker

from contract_client import Client, ClientState

HERE = Path(__file__).resolve().parent
CLIENT = "client"


def until(f: Callable[[], Any], timeout: float = 60.0, what: str = "") -> Any:
    deadline = time.monotonic() + timeout
    while True:
        v = f()
        if v:
            return v
        assert time.monotonic() < deadline, f"timed out: {what}"
        time.sleep(0.1)


class Ends:
    """The channels of the initial state. The client is executor 0; every other executor gets its id when it is first
    named. ``to(name, role)`` makes a channel between the client (its end is ``client[role]``) and executor ``name``,
    and returns ``name``'s end, to be named in its creation init. ``link(a, b)`` joins two executors."""

    def __init__(self) -> None:
        self.ids: dict[str, int] = {CLIENT: 0}
        self.channels: list[dict] = []
        self.client: dict[str, dict] = {}

    def id(self, name: str) -> int:
        return self.ids.setdefault(name, len(self.ids))

    def _channel(self, plus: str, minus: str) -> int:
        k = len(self.channels)
        self.channels.append({"id": k, "plus": {"owner": self.id(plus), "payload": []},
                              "minus": {"owner": self.id(minus), "payload": []}})
        return k

    def to(self, name: str, role: str) -> dict:
        assert role not in self.client, role
        k = self._channel(CLIENT, name)
        self.client[role] = {"chan": {"init": k}, "sign": "+"}
        return {"chan": {"init": k}, "sign": "-"}

    def link(self, a: str, b: str) -> tuple[dict, dict]:
        k = self._channel(a, b)
        return {"chan": {"init": k}, "sign": "+"}, {"chan": {"init": k}, "sign": "-"}


@dataclass
class Impl:
    """One implementation of one contract: what a test needs to run it, and nothing about how it works.

    ``build(ends, env)`` returns ``{name: (type, init)}``, each init plain data, the ends it names made by ``ends``
    with the roles the contract's tests ask for. ``config(env)`` is the Worker configuration beside the shared keys
    (the effect ledger). ``packages`` are the Worker packages that host it. ``not_applicable`` declares the tests of
    a capability the implementation does not offer (test name -> the reason, naming what its ``describe`` says);
    they are reported skipped with that reason, never run against it.

    ``inprocess(env, programs)``: a context manager that sets up what a Worker would give the implementation's
    executors in this process (its Worker configuration, an effect ledger, its backends), and takes it down again;
    ``None`` if the implementation runs only on a Worker (composed tier). It is the one place that may use the
    implementation's own configuration hooks; the tests never do."""

    name: str
    packages: list[str]
    build: Callable[[Ends, Any], dict[str, tuple[str, dict]]]
    config: Callable[[Any], dict] = lambda env: {}
    not_applicable: dict[str, str] = field(default_factory=dict)
    inprocess: Callable[[Any, list], Any] | None = None
    faults: Callable[..., None] | None = None   # ``faults(env, op, when)``: the implementation's own backend fault, if
                                                # it offers one (tests of `uncertain` are skipped without it)

    def __repr__(self) -> str:
        return self.name


def _payload_json(p: Any) -> list[dict]:
    return [{"msg": base64.b64encode(m).decode(), "count": c} for m, c in p.items()]


@dataclass
class Running:
    server: Any
    dir: Path
    impl: Impl
    env: Any
    ends: Ends
    cfg: Path
    names: dict[str, int]
    workers: dict[str, subprocess.Popen] = field(default_factory=dict)
    logs: list[Path] = field(default_factory=list)
    client_worker: Any = None
    external: Any = None
    _ids: Any = field(default_factory=itertools.count)
    _keys: Any = field(default_factory=lambda: itertools.count(1))

    # ---- Workers ----------------------------------------------------------------------------------

    def start_worker(self, name: str, packages: list[str] | None = None) -> None:
        """A Worker hosting ``packages`` (default: the implementation's). Packages that name different Worker runtimes
        (sdk ``packages.hosted``) need Workers of their own."""
        path = self.dir / f"worker-{name}.log"
        self.logs.append(path)
        log = open(path, "ab")
        env = dict(os.environ)
        self.workers[name] = subprocess.Popen(
            [sys.executable, "-m", "entelia.worker_cli", "--packages", ",".join(packages or self.impl.packages), self.server.url,
             str(self.server.dir / "worker.token"), str(self.cfg), name], stdout=log, stderr=log, env=env)

    def kill_worker(self, name: str) -> None:
        """The Worker is lost: killed at once; its leases end by expiry."""
        p = self.workers.pop(name)
        p.send_signal(signal.SIGKILL)
        p.wait()

    def stop(self) -> list[str]:
        problems = []
        for p in self.workers.values():
            p.terminate()
        for p in self.workers.values():
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        if self.client_worker is not None:
            self.client_worker.stop()
        for log in self.logs:
            text = log.read_text(errors="replace")
            if "ProgramError" in text or "no program for" in text:
                problems.append(f"{log.name}:\n{text[-3000:]}")
        return problems

    # ---- the client ---------------------------------------------------------------------------------

    def client_state(self) -> dict:
        found = codec.decode_typed(self.external.data(CLIENT)["data"])
        assert found is not None and found[0] == Client.type
        return found[1]

    def end(self, role: str) -> dict:
        return self.ends.client[role]

    def do(self, *steps: dict, wait: bool = True) -> str:
        """The client carries out ``steps`` in one commit."""
        id_ = f"i{next(self._ids)}"
        self.external.submit(CLIENT, json.dumps({"id": id_, "steps": list(steps)}).encode())
        if wait:
            until(lambda: id_ in self.client_state()["done"], 60, f"the client did {steps}")
        return id_

    def key(self) -> int:
        return next(self._keys)

    @staticmethod
    def send_step(end: dict, msg: dict) -> dict:
        return {"send": {"end": end, "msg": msg}}

    def send(self, end: dict, msg: dict, *more: dict) -> None:
        self.do(self.send_step(end, msg), *more)

    def call(self, end: dict, req: dict, key: Any = None, *more: dict) -> Any:
        """Sends ``call {key, req}`` on ``end`` (and ``more`` steps in the same commit); returns the key."""
        key = self.key() if key is None else key
        self.do(self.send_step(end, {"p": "call", "key": key, "req": req}), *more)
        return key

    def messages(self, end: dict | None = None) -> list[dict]:
        return [x["m"] for x in self.client_state()["inbox"] if end is None or x["on"] == end]

    def replies(self, end: dict, key: Any) -> list[dict]:
        return [m for m in self.messages(end) if isinstance(m, dict) and m.get("p") == "reply" and m.get("key") == key]

    def answer(self, end: dict, key: Any, timeout: float = 60.0, nth: int = 1) -> dict:
        """The ``out`` of the ``nth`` reply to ``key`` on ``end`` (a repeat of a call gets a reply of its own), waited
        for; never more replies than calls."""
        got = until(lambda: len(r := self.replies(end, key)) >= nth and r, timeout, f"reply {nth} to key {key!r}")
        assert len(got) == nth, f"{nth} replies expected to key {key!r}: {got}"
        return got[nth - 1]["out"]

    def returned(self, end: dict, key: Any) -> bool:
        """The client's own call with ``key`` came back to it unread: the service gave the other end of ``end`` back
        (README §6) with the call on it, so the client now reads it there."""
        dual = {"chan": end["chan"], "sign": "-" if end["sign"] == "+" else "+"}
        return any(isinstance(m, dict) and m.get("p") == "call" and m.get("key") == key for m in self.messages(dual))

    def answered_or_returned(self, end: dict, key: Any, timeout: float = 60.0) -> dict | None:
        """README §1: a call is answered once, or (the executor gone) comes back to its sender unread (``None``)."""
        until(lambda: self.replies(end, key) or self.returned(end, key), timeout, f"key {key!r} answered or returned")
        r = self.replies(end, key)
        assert len(r) <= 1, r
        return r[0]["out"] if r else None

    def ask(self, end: dict, req: dict, key: Any = None, timeout: float = 60.0, nth: int = 1) -> dict:
        return self.answer(end, self.call(end, req, key), timeout, nth)

    def silent(self, end: dict, key: Any, seconds: float = 3.0) -> bool:
        """No reply to ``key`` comes on ``end`` within ``seconds``."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.replies(end, key):
                return False
            time.sleep(0.2)
        return True

    def dup(self, end: dict) -> dict:
        """A plain duplicate of ``end``, made by the client (the service did not make it)."""
        label = f"d{next(self._ids)}"
        self.do({"dup": {"end": end, "as": label}})
        return self.client_state()["made"][label]

    def give(self, end: dict, via: dict, *more: dict) -> None:
        self.do({"give": {"end": end, "via": via}}, *more)

    def give_back(self, end: dict) -> None:
        """README §6: the holder transfers the end back over itself."""
        self.give(end, end)

    def executor_alive(self, name: str) -> bool:
        """Whether executor ``name`` of the initial state still exists (operator's view, not recorded)."""
        import httpx
        r = httpx.get(f"{self.server.direct_url}/v1/admin/executors", timeout=30,
                      headers={"Authorization": f"Bearer {self.server.token('admin.token')}"})
        live = {str(e["executor"]) for e in r.json()["executors"]}
        return str(self.names[name]) in live or f"init:{self.names[name]}" in live

    def wait_gone(self, name: str, timeout: float = 60.0) -> None:
        """Executor ``name`` terminated."""
        until(lambda: not self.executor_alive(name), timeout, f"{name} ended")


def start(start_server, tmp_path: Path, impl: Impl, env: Any) -> Running:
    """The implementation's executors and the client in one new system; its Workers and the client's running."""
    d = tmp_path / "contract"
    d.mkdir(exist_ok=True)
    env.dir = d
    ends = Ends()
    made = impl.build(ends, env)
    executors = [{"id": 0, "data": _payload_json(Client.initial(ClientState()))}]
    for name, (type_, init) in made.items():
        executors.append({"id": ends.id(name), "data": _payload_json(packages.initial_payload(type_, init))})
    assert len(executors) == len(ends.ids), f"an executor without a creation: {set(ends.ids) - set(made) - {CLIENT}}"
    executors.sort(key=lambda e: e["id"])
    m0 = {"executors": executors, "channels": ends.channels, "exposure": {CLIENT: 0}}
    server = start_server(m0, {"server.exposure_token_file": "exposure.token", "lease.reaper_interval_ms": 200})
    # what the operator makes before any Worker starts (docs/operations/restore.md §1): the effect ledger
    namespace, ledger = "ns-" + secrets.token_hex(16), d / "effects" / "tools.sqlite"
    ledger.parent.mkdir()
    subprocess.run([str(Path(sys.executable).parent / "entelia-effects"), "init", "--ledger", str(ledger),
                    "--engine", server.direct_url, "--admin-token", str(server.dir / "admin.token"),
                    "--namespace", namespace], check=True, capture_output=True)
    cfg = d / "worker.json"
    cfg.write_text(json.dumps({"effect_ledger": str(ledger), "system_namespace": namespace, "lease_ms": 2000,
                               "wait_ms": 500, **impl.config(env)}))
    run = Running(server, d, impl, env, ends, cfg, dict(ends.ids))
    run.external = server.external(CLIENT)
    run.client_worker = Worker(server.url, [Client], client=server.engine(), isolation="thread", lease_ms=5000,
                               wait_ms=500, max_activations=2, idle_retry_ms=100)
    run.client_worker.start()
    run.start_worker("w1")
    return run
