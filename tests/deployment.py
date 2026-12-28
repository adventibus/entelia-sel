"""A standard deployment for the tests: server, Workers (processes), gateway (in process)."""

from __future__ import annotations

import base64
import re
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
import retained
import yaml

HERE = Path(__file__).resolve().parent
SLICE_MS = 2_000                # the Workers' timing.slice_ms in a deployment (timing.md §III.3): a slice waited for is short
# Worker pools (platform-design.md §4): disjoint sets of installed packages, each its own Workers.
# Every package must be installed in the environment (entry points); none is imported by name here.
POOLS = {
    "control": ["entelia/core", "entelia/session"],
    "agents": ["entelia/agent", "entelia/model", "entelia/interaction"],
    "tools": ["entelia/workspace", "entelia/sandbox", "entelia/mcp", "entelia/auth"],
}
# other layouts a test may start instead (the Agent alone: its Worker can fail on its own)
SPLIT = {"agent": ["entelia/agent"], "assist": ["entelia/model", "entelia/interaction"]}
THIRD_PARTY = {"acme": ["acme/echo"]}  # tests/thirdparty: its code only in its own pool's environment
# every SEL package: what a Worker hosting the whole SEL names. A Worker started without --packages hosts every
# installed package, the independent implementations too (conftest), whose manifests name another runtime.
SEL_PACKAGES = sorted({p for ps in POOLS.values() for p in ps})

from fixtures import fake_inference  # noqa: E402
from entelia_core.bootstrap import DEFINITION, bootstrap, m0
from entelia_core.definitions import load  # noqa: E402
from entelia_session.client import SessionClient  # noqa: E402
from entelia_session.gateway import Gateway  # noqa: E402
from entelia_std import decimals, effects, effects_admin  # noqa: E402
from entelia_std.protocol import state_of  # noqa: E402

DEFINITIONS = HERE.parent / "definitions"

SECRET = "mcp-secret-0f9e8d7c"
USERS = {"tok-alice": "alice", "tok-bob": "bob", "tok-carol": "carol", "tok-dave": "dave", "tok-erin": "erin"}
SESSION = ["session:task", "session:respond", "session:open", "session:message", "session:stop", "session:close", "session:refresh", "session:file",
           "session:resolve", "session:end", "session:reserve", "session:release", "session:lane_close"]  # the lanes: request-identity.md R7
POLICY = {"allow": {
    "alice": ["createSession", "use:model", "use:models", "use:workspace", "use:sandbox", "use:mcp", "use:auth", "use:ui",
              "use:acme", "use:docs", "use:agents", "credential:mcp", *SESSION, "session:delegate"],  # docs: test_extensibility
    "bob": ["createSession", "use:model", "use:workspace", "use:ui", *SESSION],
    "dave": ["createSession", "use:model", "use:ui"],  # authenticated, a session, no request allowed
}, "tenants": {  # a delegation stays inside a tenant (C5); erin's grants come only from hers
    "example": {"members": ["alice", "bob", "carol", "dave"]},
    "other": {"members": ["erin"], "allow": ["createSession", "use:model", "use:ui", *SESSION, "session:delegate"]},
}}
PLAN = "Plan: ship the standard library\n- protocol\n- sessions\n"


def until(f, timeout: float = 60.0, what: str = "") -> Any:
    deadline = time.monotonic() + timeout
    while True:
        v = f()
        if v:
            return v
        assert time.monotonic() < deadline, f"timed out: {what}"
        time.sleep(0.1)


_CLIENT = httpx.Client(limits=httpx.Limits(max_connections=256, max_keepalive_connections=64))


@dataclass
class Deployment:
    server: Any
    dir: Path
    cfg: Path
    gateway_url: str
    workers: dict[str, subprocess.Popen] = field(default_factory=dict)
    logs: list[Path] = field(default_factory=list)
    admin_token: str = ""
    inference: dict = field(default_factory=dict)  # the fake inference servers' requests, by service
    pools: dict = field(default_factory=lambda: dict(POOLS))  # pool → the packages its Workers host
    envs: Path | None = None  # @pytest.mark.artifacts: one environment per package (scripts/artifacts.py)
    clients: dict = field(default_factory=dict)  # (token, session) → SessionClient
    submitted: list = field(default_factory=list)  # every input sent to a session's U: {alias, id, by, body}
    gateway: Any = None
    lost_in_gap: list = field(default_factory=list)  # the rows of calls the test made and then lost with the ledger
    forgotten: bool = False  # the test checked the history itself, then had the Engine forget it

    def worker_env(self, pool: str) -> dict:
        """A pool's environment: the acme pool alone has acme's code; every other Worker knows the
        package by its metadata only (a copy of its manifest and descriptor, ENTELIA_CATALOG)."""
        # A Worker on the tests' interpreter imports what the tests import (their PYTHONPATH: the SDK and SEL under
        # test), never whatever that interpreter has installed; one in a package's environment imports only that.
        inherited = [os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else []
        if pool in THIRD_PARTY:
            return {**os.environ, "PYTHONPATH": os.pathsep.join([str(HERE), str(HERE / "thirdparty"), *inherited])}
        if self.envs is not None and (self.envs / pool).is_dir():  # the package's own environment; the tests' fixtures only from here
            env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH")}
            return {**env, "PYTHONPATH": str(HERE), "ENTELIA_CATALOG": self.catalogs()}
        catalog = self.catalogs() if self.envs is not None else str(self.dir / "catalog" / "acme_echo")
        return {**os.environ, "PYTHONPATH": os.pathsep.join([str(HERE), *inherited]), "ENTELIA_CATALOG": catalog}

    def worker_cfg(self, pool: str) -> Path:
        """The Worker configuration; a Worker from an artifact environment also gets the system's
        package lock, as exported from the Configurator's committed lock (``lock.json``)."""
        if self.envs is None or pool not in self.pools:
            return self.cfg
        locked = self.dir / "worker-locked.json"
        if not locked.exists():
            locked.write_text(json.dumps({**json.loads(self.cfg.read_text()), "package_lock": str(self.dir / "lock.json")}))
        return locked

    def export_lock(self) -> dict:
        """The Configurator's committed lock, written where the Workers read it."""
        [lock] = [x["lock"] for _, t, x, _ in self.states() if t == "std.configurator"]
        (self.dir / "lock.json").write_text(json.dumps(lock))
        return lock

    def catalogs(self) -> str:
        """Every package known by its metadata only: acme's, and with artifacts every package's
        (its manifest and descriptors from its wheel, A4)."""
        known = [str(c) for c in sorted((self.envs.parent / "catalog").iterdir())] if self.envs is not None else []
        return os.pathsep.join([*known, str(self.dir / "catalog" / "acme_echo")])

    def python(self, pool: str) -> str:
        if self.envs is not None and (self.envs / pool).is_dir():  # every pool of an artifacts deployment
            return str(self.envs / pool / "bin" / "python")
        return sys.executable

    def admin(self, key: str, to: str, req: dict, give: str | None = None, timeout: float = 60.0) -> dict:
        """One keyed call by the Admin User through its end ``to``; its answer."""
        h = {"Authorization": f"Bearer {self.admin_token}"}
        c = {"op": "call", "key": key, "to": to, "req": req, **({"give": give} if give else {})}
        httpx.post(f"{self.server.url}/v1/external/admin/inputs", headers=h,
                   json={"input": base64.b64encode(json.dumps(c).encode()).decode()}).raise_for_status()

        def answer():
            data = httpx.get(f"{self.server.url}/v1/external/admin/data", headers=h).json()["data"]
            return state_of(data)[1]["results"].get(key)
        return until(answer, timeout, f"admin {key}")

    def start_worker(self, name: str, pool: str, url: str | None = None) -> None:
        """A Worker of ``pool``: it hosts that pool's packages only (``entelia-worker --packages``),
        reaching the Engine at ``url`` (default: the server's; a test may put a proxy between)."""
        path = self.dir / f"worker-{name}.log"
        self.logs.append(path)
        log = open(path, "ab")
        self.workers[name] = subprocess.Popen(
            [self.python(pool), "-m", "entelia.worker_cli", "--packages", ",".join({**self.pools, **SPLIT, **THIRD_PARTY}[pool]), url or self.server.url,
             str(self.server.dir / "worker.token"), str(self.worker_cfg(pool)), name], stdout=log, stderr=log,
            env=self.worker_env(pool))

    def start_pools(self, generation: int = 1) -> None:
        for pool in self.pools:
            self.start_worker(f"{pool}-{generation}", pool)

    def prompted(self, token: str, sid: str) -> dict:
        return until(lambda: (r := self.call("GET", f"/v1/sessions/{sid}/prompts", token)[1])["prompts"] and r,
                     90, "a prompt")

    def kill_worker(self, name: str) -> None:
        p = self.workers.pop(name)
        p.send_signal(signal.SIGKILL)
        p.wait()

    def stop(self) -> list[str]:
        problems = []
        for p in self.workers.values():  # every Worker told first, so they stop together
            p.terminate()
        for p in self.workers.values():
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        for log in self.logs:
            text = log.read_text(errors="replace")
            if "Traceback" in text or "ProgramError" in text:
                problems.append(f"{log.name}:\n{text[-4000:]}")
            if "no program for" in text:  # offered an executor of a type its pool does not host
                problems.append(f"{log.name}: offered a type it does not host:\n{text[-2000:]}")
        return problems

    def rights(self, worker: str) -> list[dict]:
        """The rights the Worker holds (operator's view, not recorded): one whose lease is over is gone."""
        r = httpx.get(f"{self.server.direct_url}/v1/admin/rights", params={"worker": worker}, timeout=30,
                      headers={"Authorization": f"Bearer {self.server.token('admin.token')}"})
        r.raise_for_status()
        return r.json()["rights"]

    def states(self) -> list[tuple[str, Any, Any, bool]]:
        """Every executor's decoded state, read by the test (operator's view, not recorded)."""
        from entelia_std.protocol import state_of
        r = httpx.get(f"{self.server.direct_url}/v1/admin/executors", timeout=30,
                      headers={"Authorization": f"Bearer {self.server.token('admin.token')}"})
        out = []
        for e in r.json()["executors"]:
            s = state_of(e["data"])
            out.append((e["executor"], s[0] if s else None, s[1] if s else e["data"], e["executable"]))
        return out

    def history(self) -> Any:
        """The states after every prefix of the retained journal (operator's view, not recorded): replayed from its
        records, checked against the Engine's snapshots (``saved.history``)."""
        return self.history_of(self.records())

    def history_of(self, records: list) -> Any:
        from entelia_conformance import saved
        return saved.history(retained.reader(self.server)[0], records)

    def records(self) -> list:
        """The retained journal's records (operator's view): the steps SEL-21's premises are about."""
        from entelia_conformance import checks
        headers = {"Authorization": f"Bearer {self.server.token('admin.token')}"}

        def get(start: int, limit: int) -> dict:
            r = httpx.get(f"{self.server.direct_url}/v1/admin/journal", params={"from": start, "limit": limit},
                          headers=headers, timeout=60)
            r.raise_for_status()
            return r.json()

        return checks.journal(get, get(1, 1)["journal_length"])

    def contract_violations(self) -> list[str]:
        from entelia_conformance import checks
        from entelia_std.authz import LocalPolicy
        policy = LocalPolicy({"policy": POLICY})  # the deployment's own Allow, tenants included
        records = self.records()
        h = self.history_of(records)
        retained.keep(retained.reader(self.server)[0], records, policy=POLICY)
        taken = checks.evidence(self.submitted, self.input_status) if self.submitted else None
        return checks.all_checks(h, policy.allow, records, taken) + self.effect_violations(h, policy.allow)

    def effect_violations(self, h: Any, allow: Any) -> list[str]:
        """The effect ledger against the history, the services' logs and the Engine's outcomes."""
        from entelia_conformance import effects as checker
        cfg = json.loads(self.cfg.read_text())
        engine = effects_admin.Engine(self.server.direct_url, self.server.token("admin.token"), self.server.token("worker.token"))
        executed = []
        for log, field_ in (("sandbox.log", "call_id"), ("mcp-started.log", "key"), ("mcp.log", "key")):
            path = self.dir / log
            if path.exists() and not (log == "mcp.log" and (self.dir / "mcp-started.log").exists()):
                executed += [v for line in path.read_text().splitlines() if (v := json.loads(line).get(field_))]
        return checker.ledger(checker.dump(cfg["effect_ledger"]), h, allow, executed,
                              lambda x, n: engine.outcome(x, n)["status"], restored=engine.point()["generation"] > 0,  # the first is 0
                              lost=self.lost_in_gap)

    # ---- the input evidence of request-identity.md §7 -----------------------------------------------

    def record_input(self, alias: str, answer: Any, body: dict) -> None:
        """An input submitted to a session's ``U`` (``session.<id>``), for the checker: its id, the
        principal its assertion was minted for, and its body."""
        if not alias.startswith("session.") or not isinstance(answer, dict) or "id" not in answer:
            return
        from entelia_std import authz
        claims = authz.LocalIdentity({"assertion_key_file": str(self.dir / "assertion.key")}).verify(
            body.get("assertion"), alias) or {}
        token = (self.server.dir / "aliases" / alias).read_text()  # kept: the gateway drops it when U ends
        self.submitted.append({"alias": alias, "id": answer["id"], "by": claims.get("sub"), "body": body, "token": token})

    def input_status(self, item: dict) -> dict:
        r = httpx.get(f"{self.server.url}/v1/external/{item['alias']}/inputs/{item['id']}",
                      headers={"Authorization": f"Bearer {item['token']}"}, timeout=30)
        return r.json() if r.status_code == 200 else {}

    # ---- the user's side: the gateway -----------------------------------------------------------

    def call(self, method: str, path: str, token: str, body: dict | None = None) -> tuple[int, dict]:
        # One client for every call and thread: a client per call is a new TLS context each time,
        # native memory that many polling threads multiply (F.4).
        r = _CLIENT.request(method, self.gateway_url + path, json=body or {}, timeout=60,
                            headers={"Authorization": f"Bearer {token}"})
        return r.status_code, r.json()

    def gateway_text(self, token: str, path: str) -> str:
        """A GET's answer as the text it is (a number as it is written)."""
        return _CLIENT.get(self.gateway_url + path, headers={"Authorization": f"Bearer {token}"}).text

    def session(self, token: str) -> str:
        status, body = self.call("POST", "/v1/sessions", token)
        assert status == 202, body
        sid = body["session"]
        until(lambda: self.call("GET", f"/v1/sessions/{sid}", token)[0] == 200, what="session ready")
        return sid

    # A client of the User API (request-identity.md §4): it reserves a work lane and a control lane
    # per user and session, numbers its requests in them, sends the generation it read with every
    # call, and remembers each request by the test's own label (``key``). A conversation is named
    # by its opening request's label in tests; the client sends the id the answer gave.

    def client(self, token: str, sid: str) -> SessionClient:
        if (token, sid) not in self.clients:
            self.clients[token, sid] = SessionClient(
                lambda method, path, body: self.call(method, f"/v1/sessions/{sid}{path}", token, body), poll_s=0.05)
        return self.clients[token, sid]

    def post(self, token: str, sid: str, key: str, body: dict) -> tuple[int, dict]:
        """A numbered request labelled ``key``: ``(status, answer)`` of the gateway."""
        return self.client(token, sid).post(key, body)

    def request(self, token: str, sid: str, key: str) -> dict:
        return self.client(token, sid).status(key)

    def done(self, token: str, sid: str, key: str, timeout: float = 90.0) -> dict:
        return until(lambda: (r := self.request(token, sid, key)).get("status") == "done" and r,
                     timeout, f"request {key} done")

    def observed(self, token: str, sid: str, key: str, timeout: float = 90.0) -> dict:
        """The response labelled ``key`` once its question is settled: its status, with the
        ``observation`` of a response that has no result."""
        return until(lambda: (r := self.request(token, sid, key)).get("observation") and r,
                     timeout, f"response {key} observing its question")

    def respond(self, token: str, sid: str, prompt: str, key: str, answer: Any) -> tuple[int, dict]:
        """``respond`` to a prompt, a control request on the user's control lane."""
        return self.client(token, sid).post(key, {"op": "respond", "prompt": prompt, "answer": answer})

    def release(self, token: str, sid: str, key: str | None = None) -> tuple[int, dict]:
        """Releases the user's lanes up to and including ``key`` (all their requests if None)."""
        return self.client(token, sid).release(key)

    def open(self, token: str, sid: str, key: str) -> str:
        """Opens a conversation (the request labelled ``key``): the id ``U`` named it by."""
        status, out = self.post(token, sid, key, {"op": "open"})
        assert status == 202, out
        result = self.done(token, sid, key)["result"]
        conv = self.conversation(token, sid, key)
        assert result == {"ok": {"conversation": conv}}, result
        return conv

    def conversation(self, token: str, sid: str, key: str) -> str:
        """The id of the conversation the request labelled ``key`` opened (or ran in)."""
        return self.client(token, sid).conversation(key)


def has_e10(request) -> None:
    """Skips the test unless the server binary has the Worker credential API (E-10:
    ``/v1/admin/worker-credentials``, the ``credentials`` command)."""
    out = subprocess.run([str(request.getfixturevalue("server_bin"))], capture_output=True, text=True)  # its usage
    usage = out.stdout + out.stderr
    if "credentials list" not in usage:
        pytest.skip("E-10: this entelia-server has no Worker credential API (/v1/admin/worker-credentials); "
                    "set ENTELIA_SERVER_BIN to a server built from feature/e10-credentials")


def supervise(dep: "Deployment") -> None:
    """The package supervisor of an artifacts deployment (``entelia_packages``): its home in the
    deployment's directory; each hand-off starts that package's Worker under the handed credential
    (``--packages <package>`` from the environment that has it), replacing the one of another
    credential; a withdrawn hand-off stops it."""
    from entelia_packages import Config, Supervisor
    (dep.dir / "engine-admin.token").write_text(dep.server.token("admin.token"))

    def env_of(package: str) -> str:
        return next(env for env, pkgs in dep.pools.items() if package in pkgs)

    def handed(h: dict) -> None:
        name = f"pkg:{h['package']}"
        running = dep.handed.get(name)
        if running == h["credential"] and name in dep.workers and dep.workers[name].poll() is None:
            return
        if name in dep.workers:
            dep.kill_worker(name)
        pool = env_of(h["package"])
        envs = dep.version_envs.get((h["package"], h["version"]), dep.envs)  # a new version's own environment
        path = dep.dir / f"worker-{h['credential']}.log"
        dep.logs.append(path)
        # the credential fences the Worker: no lock file (package-switch.md P2)
        dep.workers[name] = subprocess.Popen(
            [str(envs / pool / "bin" / "python"), "-m", "entelia.worker_cli", "--packages", h["package"], dep.server.url,
             h["token_file"], str(dep.cfg), f"{h['worker']}/1"], stdout=open(path, "ab"), stderr=subprocess.STDOUT,
            env=dep.worker_env(pool))
        dep.handed[name] = h["credential"]

    def withdrawn(h: dict) -> None:
        name = f"pkg:{h['package']}"
        if name in dep.workers:
            dep.kill_worker(name)
        dep.handed.pop(name, None)

    dep.handed = {}
    dep.handoff = handed
    dep.version_envs = {}  # (package, version) → the envs directory of a version built apart
    # through the recorder: its disables revoke rights, which the oracle must see
    dep.supervisor = Supervisor(Config(engine=dep.server.url, engine_admin_token=dep.server.token("admin.token"),
                                       admin_token=dep.admin_token, home=dep.dir / "packages",
                                       artifacts=dep.envs.parent if dep.envs is not None else None),
                                on_handoff=handed, on_withdrawn=withdrawn, log=lambda m: None)


def configure(server: Any, admin_token: str, plan: list[dict], lock: dict | None = None, timeout: float = 90.0,
              namespace: str | None = None) -> dict:
    """The Admin User's bootstrap calls (``standard.bootstrap``), each stage awaited; the answers."""
    admin = {"Authorization": f"Bearer {admin_token}"}

    def results():
        return state_of(httpx.get(f"{server.url}/v1/external/admin/data", headers=admin).json()["data"])[1]["results"]

    for stage in bootstrap(plan, lock, namespace):
        for c in stage:
            raw = base64.b64encode(json.dumps(c).encode()).decode()
            httpx.post(f"{server.url}/v1/external/admin/inputs", json={"input": raw},
                       headers=admin).raise_for_status()
        got = until(lambda: all(c["key"] in results() for c in stage) and results(), timeout, "configured")
        assert all("ok" in got[c["key"]] for c in stage), got
    assert got["bootstrap:run"]["ok"]["phase"] == "done", got
    return got


def _texts(value: Any) -> Any:
    """Every string in ``value``, and what base64 or JSON strings decode to, recursively."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _texts(v)
    elif isinstance(value, list):
        for v in value:
            yield from _texts(v)
    elif isinstance(value, str):
        yield value
        if len(value) >= 8 and re.fullmatch(r"[A-Za-z0-9+/=_-]+", value):
            try:  # payloads are CBOR: text strings are contiguous bytes, so the bytes are searched as such
                raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_" if "-" in value or "_" in value else None)
                text = raw.decode("latin-1")
            except ValueError:
                text = None
            if text:
                yield text
                try:
                    yield from _texts(json.loads(text))
                except ValueError:
                    pass


def secret_leaks(dep: Any, secrets_: list[str]) -> list[str]:
    """Where any of ``secrets_`` appears (each must be ASCII, as tokens are): the recorded history (every input, message and state the
    Engine saw, payloads decoded), the committed states, and every log of the deployment."""
    found = []
    wanted = [x for x in secrets_ if x]
    recorded = dep.server.dir / "recorded.jsonl"
    with (recorded.open() if recorded.exists() else open(os.devnull)) as lines:  # line by line: it can be large
        for n, line in enumerate(lines):
            try:
                texts = list(_texts(json.loads(line)))
            except ValueError:
                texts = [line]
            found += [f"recorded.jsonl:{n}" for x in wanted if any(x in t for t in texts)]
    states = json.dumps(dep.states(), default=str)
    found += ["states" for x in wanted if x in states or any(x in t for t in _texts(json.loads(states)))]
    for log in [*dep.dir.glob("*.log"), *dep.server.dir.glob("*.log"), *dep.server.dir.glob("*.err")]:
        text = log.read_text(errors="replace")
        found += [log.name for x in wanted if x in text]
    return sorted(set(found))


def _free_port() -> int:
    """A TCP port on 127.0.0.1, free now, below the kernel's ephemeral range (32768 and up on
    Linux): a port bound later, after other processes start, is then never taken by one of their
    outgoing connections."""
    import random
    import socket
    for _ in range(200):
        port = random.randrange(20000, 32000)
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("no free port below the ephemeral range")


def _listening(port: int) -> bool:
    import socket
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


@pytest.fixture
def deployment(request, start_server, tmp_path: Path):
    d = tmp_path / "deploy"
    (d / "ws" / "users" / "alice" / "notes").mkdir(parents=True)
    (d / "ws" / "users" / "bob").mkdir(parents=True)
    (d / "ws" / "users" / "alice" / "notes" / "plan.md").write_text(PLAN)
    (d / "ws" / ".entelia-resource").write_text(json.dumps({"resource": "users"}))  # the storage's identity (targets.stamp)
    (d / "assertion.key").write_text("assertion-key-" + os.urandom(8).hex())
    real = {"openrouter": os.environ["OPENROUTER_KEY"]} if os.environ.get("OPENROUTER_KEY") else {}  # test_real_model
    (d / "secrets.json").write_text(json.dumps({"mcp": SECRET, "inference-b": "b-token", "stream_key": secrets.token_hex(16),
                                                **real}))
    inference = {name: fake_inference.serve(name) for name in ("inference-a", "inference-b")}
    (d / "users.json").write_text(json.dumps(USERS))
    spec: dict = {}  # the definition's defaults: model summarize, storage users, MCP server tools
    storage: dict = {"storage": {"users": str(d / "ws")}}
    if (m := request.node.get_closest_marker("storage")) is not None and m.args[0] == "s3":
        from fixtures.minio import s3_storage
        url = request.getfixturevalue("minio")["url"]
        root = "dep-" + os.urandom(4).hex()  # this test's own key prefix in the shared bucket
        s3 = s3_storage(url, root=root)
        s3.write("users", "/", "/users/alice/notes/plan.md", PLAN)
        from entelia_workspace import targets as storage_targets
        storage_targets.stamp(s3, "users")
        storage = {"s3": s3.targets}  # the executor selects s3 (the definition's storage_driver)
        spec["storage_driver"] = "s3"
    # the executor selects the runtime (the definition's sandbox_driver); the held adapters log and hold
    sandbox_drivers = {"bwrap": "fixtures.sandbox_backends:HeldBwrap", "process": "fixtures.sandbox_backends:HeldLocal",
                       "container": "fixtures.sandbox_backends:HeldContainer"}
    spec["sandbox_driver"] = "bwrap" if shutil.which("bwrap") else "process"
    if (m := request.node.get_closest_marker("sandbox")) is not None:
        spec["sandbox_driver"] = m.args[0]
    mcp_tools: dict = {"command": [sys.executable, str(HERE / "mcp_server.py"), str(d / "secrets.json")]}
    mcp_proc, oauth, procs, dep_dex = None, {}, [], None
    gateway_port = _free_port()  # known before the Workers' configuration: the OAuth redirect names it
    if (m := request.node.get_closest_marker("mcp")) is not None and m.args[0] == "numbers":
        mcp_tools = {"command": [sys.executable, str(HERE / "number_mcp_server.py"), str(d)]}
    if (m := request.node.get_closest_marker("mcp")) is not None and m.args[0] in ("http", "oauth"):
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        flags = ["--oauth", *(["--expires", str(m.kwargs["expires"])] if "expires" in m.kwargs else [])] \
            if m.args[0] == "oauth" else []
        mcp_proc = subprocess.Popen([sys.executable, str(HERE / "mcp_http_server.py"), str(d / "secrets.json"), str(port),
                                     *flags], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        request.addfinalizer(lambda p=mcp_proc: (p.kill(), p.wait()))  # ended even if the setup fails later
        mcp_tools = {"transport": "http", "url": f"http://127.0.0.1:{port}/mcp"}
        if m.args[0] == "oauth":
            oauth = {"mcp": {"resource_url": mcp_tools["url"], "client_id": "entelia-test",
                             "redirect_uri": f"http://127.0.0.1:{gateway_port}/v1/oauth/callback"}}
        until(lambda: _listening(port), 30, "the MCP HTTP server")
    # the Workers' secrets: in the secrets file, or (@pytest.mark.credentials("bao")) only in OpenBao
    secret_store: dict = {"resource_secrets_file": str(d / "secrets.json")}
    scanned = [(d / "assertion.key").read_text()]
    if (m := request.node.get_closest_marker("credentials")) is not None and m.args[0] == "bao":
        from fixtures import openbao as bao_fixture
        bao_dir = d / "bao"
        bao_dir.mkdir()
        bao_proc, bao = bao_fixture.start(bao_dir)
        procs.append(bao_proc)
        request.addfinalizer(lambda p=bao_proc: (p.kill(), p.wait()))  # ended even if the setup fails later
        for name, value in json.loads((d / "secrets.json").read_text()).items():
            bao.put_secret(name, value)
        secret_store = {"backends": {"credentials": "entelia_std.credentials:BaoVault"}, "bao": bao.config()}
        scanned += [bao.secret_id(), bao.root]
    # scale runs (F.4, tests/test_scale.py) measure, without the oracle's recorder in the way
    supervised = request.node.get_closest_marker("supervised") is not None
    if supervised:  # every Worker under a per-version credential the package supervisor issues (E-10)
        has_e10(request)
    # the Engine's limit for one request, when a test sets it: the same for the Workers and the gateway
    commit_bytes = (m.args[0] if (m := request.node.get_closest_marker("worker_config")) is not None else {}).get("max_request_bytes")
    # M0 is made where the third party is known by its metadata: without a lock, Root approves every type known
    # there (bootstrap.approved_types, registry.md §2)
    known, os.environ["ENTELIA_CATALOG"] = os.environ.get("ENTELIA_CATALOG"), str(HERE / "thirdparty" / "acme_echo")
    try:
        made = m0()
    finally:
        if known is None:
            os.environ.pop("ENTELIA_CATALOG")
        else:
            os.environ["ENTELIA_CATALOG"] = known
    server = start_server(made, {"server.exposure_token_file": "exposure.token", "lease.reaper_interval_ms": 200,
                                 **({"server.unrestricted_worker_token": False} if supervised else {}),
                                 **({"server.max_request_bytes": commit_bytes} if commit_bytes else {})},
                          oracle=request.node.get_closest_marker("scale") is None
                          and request.node.get_closest_marker("store_replaced") is None)
    # what the operator makes before any Worker starts: the system's namespace, and its effect ledger
    namespace, ledger = effects.new_namespace(), d / "effects" / "tools.sqlite"
    effects_admin.init(ledger, namespace, effects_admin.now_of(
        effects_admin.Engine(server.direct_url, server.token("admin.token"))))
    effect_ledger = {"effect_ledger": str(ledger), "system_namespace": namespace}
    cfg = d / "worker.json"
    cfg.write_text(json.dumps({
        "assertion_key_file": str(d / "assertion.key"), "policy": POLICY, "vault_dir": str(d / "vault"),
        **secret_store, "exposure_token_file": str(server.dir / "exposure.token"),
        "sandbox_log": str(d / "sandbox.log"), "sandbox_hold_file": str(d / "hold"), "lease_ms": 2000,
        "timing": {"slice_ms": SLICE_MS},   # short slices (timing.md §III.3); the in-process benches keep the default
        "model_log": str(d / "model.log"), "model_hold_file": str(d / "model-hold"),
        **storage,
        "mcp_servers": {"tools": mcp_tools}, "oauth": oauth,
        "model_scripts": ["fixtures.model_scripts"],
        "model_drivers": {"scripted": "fixtures.model_backends:HeldModel"},
        "model_services": {"inference-a": {"endpoint": inference["inference-a"][1]},
                           "inference-b": {"endpoint": inference["inference-b"][1], "secret": "inference-b"},
                           "openrouter": {"endpoint": "https://openrouter.ai/api/v1", "secret": "openrouter"}},
        "sandbox_drivers": sandbox_drivers, "sandbox_root": str(d / "sandboxes"),
        **effect_ledger, "health_dir": str(d / "health"),
        "stream_url": f"http://127.0.0.1:{gateway_port}",  # streamed output (entelia_std.stream)
        **(m.args[0] if (m := request.node.get_closest_marker("worker_config")) is not None else {})}))
    identity: dict = {"users_file": str(d / "users.json")}
    if (m := request.node.get_closest_marker("identity")) is not None and m.args[0] == "oidc":
        from fixtures import dex as dex_fixture
        dex_proc, dex_issuer = dex_fixture.start(d)
        dep_dex = dex_issuer
        procs.append(dex_proc)
        identity = {"oidc": {"issuer": dex_issuer.issuer, "audience": dex_fixture.CLIENT,
                             "principal_claim": "preferred_username"}}
    gw = Gateway({"engine": server.url, "alias_dir": str(server.dir / "aliases"), "policy": POLICY,
                  "assertion_key_file": str(d / "assertion.key"), **identity,
                  "vault_dir": str(d / "vault"), "oauth": oauth, **secret_store, **effect_ledger,
                  **({"max_request_bytes": commit_bytes} if commit_bytes else {})})
    gw.alias_token("sessions")  # the gateway grants itself the sessions alias
    http = gw.server(port=gateway_port)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    dep_storage = storage
    dep = Deployment(server, d, cfg, f"http://127.0.0.1:{http.server_address[1]}", admin_token=gw.alias_token("admin"))
    dep.gateway = gw
    request.addfinalizer(lambda: [p.kill() for p in dep.workers.values() if p.poll() is None])  # also if the setup fails later

    def submit(alias: str, body: dict, generation: int | None = None) -> int:
        """The gateway's submit, recording each input to a ``U`` for the checker (§7 evidence)."""
        raw = base64.b64encode(decimals.dumps(body).encode()).decode()
        r = gw.http.post(f"/v1/external/{alias}/inputs",
                         json={"input": raw, **({"expected_generation": generation} if generation is not None else {})},
                         headers={"Authorization": f"Bearer {gw.alias_token(alias)}"})
        if r.status_code in (200, 201, 202):
            dep.record_input(alias, r.json(), body)
        return r.status_code
    gw.submit = submit
    dep.storage = dep_storage
    if request.node.get_closest_marker("artifacts") is not None:
        built = os.environ.get("ENTELIA_ARTIFACTS")
        if not built:
            pytest.skip("artifacts: set ENTELIA_ARTIFACTS to scripts/artifacts.py's output")
        dep.envs = Path(built) / "envs"
        dep.pools = {e.name: (e / "packages.txt").read_text().split() for e in sorted(dep.envs.iterdir())}
        # the operator's lock, from the artifacts; the Workers read its export (until bootstrap
        # commits it, the export is the operator's file)
        shutil.copy(Path(built) / "lock.json", d / "lock.json")
    if (m := request.node.get_closest_marker("pools")) is not None:  # another layout of the same packages
        dep.pools = dict(m.args[0])
    dep.dex = dep_dex  # the OIDC issuer, under @pytest.mark.identity("oidc")
    dep.inference = {name: seen for name, (_, _, seen) in inference.items()}
    catalog = d / "catalog" / "acme_echo"  # acme's metadata, without its code
    shutil.copytree(HERE / "thirdparty" / "acme_echo", catalog, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    if supervised:  # the supervisor issues a credential per locked version; each hand-off starts its Worker
        # No unrestricted token is accepted; the harness still reads a worker.token file at the end
        # (to settle commits whose answer was lost): one the server never accepts.
        (server.dir / "worker.token").write_text("not-accepted-" + secrets.token_hex(16))
        supervise(dep)
        dep.supervisor.resume(lock_file=d / "lock.json")
    else:
        dep.start_pools()
    # the operator starts the configurator on the standard definition, from M0 = {u, Root}
    # a test may change the definition as an operator would (``@pytest.mark.definition(change, params)``)
    marker = request.node.get_closest_marker("definition")
    definition = DEFINITIONS / DEFINITION
    if marker is not None:
        doc = yaml.safe_load(definition.read_text())
        marker.args[0](doc)
        definition = d / "definition.yaml"
        definition.write_text(yaml.safe_dump(doc))
        spec.update(marker.args[1] if len(marker.args) > 1 else {})
    # the operator compiles the definition where every package it names is known, the third party's
    # by its metadata (its manifest's description and operations go into the registered descriptions)
    known, os.environ["ENTELIA_CATALOG"] = os.environ.get("ENTELIA_CATALOG"), dep.catalogs()
    try:
        plan = load(definition, spec)
    finally:
        if known is None:
            os.environ.pop("ENTELIA_CATALOG")
        else:
            os.environ["ENTELIA_CATALOG"] = known
    configure(server, dep.admin_token, plan,
              json.loads((d / "lock.json").read_text()) if dep.envs is not None else None,
              namespace=namespace)
    if dep.envs is not None:
        dep.export_lock()
    # the Session Provider binds its alias at its first activation: until then no session can be asked for
    until(lambda: any(e["alias"] == "sessions" for e in dep.server.admin().exposure()["exposure"]), 60, "sessions bound")
    yield dep
    (d / "states.json").write_text(json.dumps(dep.states(), indent=1, default=str))
    http.shutdown()
    problems = dep.stop()
    if supervised:  # the harness settles lost commits with the worker.token file: accepted from here only
        dep.supervisor.engine.add_credential("harness", server.token("worker.token"), None)
    for proc in [*([mcp_proc] if mcp_proc is not None else []), *procs]:
        proc.kill()
        proc.wait()
    # no session ends yet, so nothing disposes a session's runtime: the test removes its own
    if shutil.which("docker"):  # its containers are labelled with its sandboxes root
        found = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=entelia.sandbox.root={d / 'sandboxes'}"],
                               capture_output=True, text=True, check=False)
        for c in found.stdout.split():
            subprocess.run(["docker", "rm", "-f", c], capture_output=True, check=False)
    problems += [f"contract: {v}" for v in ([] if dep.forgotten else dep.contract_violations())]
    # production.md C5: no configured secret anywhere in the history, the states or the logs
    configured = [v for v in json.loads((d / "secrets.json").read_text()).values() if isinstance(v, str)]
    problems += [f"secret leaked into {w}" for w in secret_leaks(dep, configured + scanned)]
    assert not problems, "\n".join(problems)
