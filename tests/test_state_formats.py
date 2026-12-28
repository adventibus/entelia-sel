"""What a system's states say of their format, and what code does with a format it does not read
(docs/operations/formats.md): it hosts nothing of that system and changes nothing in it. The
system of another format is a real one, made and run by the code of ``f8c53a2``, from before
states named their format."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from deployment import HERE, POLICY, POOLS, USERS, _free_port, until
from entelia import packages
from entelia_session.client import SessionClient
from entelia_session.gateway import Gateway
from entelia_std import effects, effects_admin, lock, runtime
from entelia_std import protocol as P
from entelia_std.protocol import state_of

ALICE, REPO = "tok-alice", HERE.parent
VERSIONS = HERE / "state_versions.json"


# ---- what is declared is true ------------------------------------------------------------------------------


def programs() -> dict[str, type]:
    sys.path.insert(0, str(HERE / "thirdparty"))
    try:
        from acme_echo import Echo
    finally:
        sys.path.remove(str(HERE / "thirdparty"))
    return {"acme.echo": Echo, **{t: packages.program(t) for p in packages.installed().values()
                                 if p.name.startswith("entelia/") for t in p.programs}}   # SEL's own types


def digest(cls: type) -> str:
    """Of everything the state class says: its fields, their types, defaults and which may be absent."""
    said = {"fields": cls.State.field_schemas(), "default": cls.State().to_value(), "absent": sorted(cls.State.omit_defaults)}
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def test_a_changed_state_has_a_new_version():
    """``state_versions.json`` keeps, for each type, the digest of its state class at its version. A
    change of the class without a new version fails here. The maps inside a field have no schema:
    who changes what one holds raises the version too (docs/operations/formats.md)."""
    kept = json.loads(VERSIONS.read_text())
    now = {t: {str(cls.State().format): digest(cls)} for t, cls in sorted(programs().items())}
    now["effect ledger"] = {str(effects.FORMAT): hashlib.sha256(effects.SCHEMA.encode()).hexdigest()}
    assert now == {t: {v: kept.get(t, {}).get(v) for v in versions} for t, versions in now.items()}, \
        "a state changed: raise its `format` and its manifest's `state`, and record the new digest:\n" + json.dumps(now, indent=1)


def test_every_manifest_says_what_its_code_writes_and_reads():
    """No code reads an earlier format, so ``accepts`` is the one version the states are written in."""
    for t in programs():
        if t == "acme.echo":
            import yaml
            [sp] = yaml.safe_load((HERE / "thirdparty" / "acme_echo" / "entelia.yaml").read_text())["programs"]
            said = lock.state_version(sp)
        else:
            said = lock.state_version(next(p for p in packages.spec(t)[0].manifest["programs"] if p["type"] == t))
        n = programs()[t].State().format
        assert said == (n, [n, n]), t


# ---- a Worker ----------------------------------------------------------------------------------------------


def test_a_state_without_a_format_or_of_another_is_not_read():
    n = packages.program("std.session").State().format
    assert lock.unreadable("std.session", {"format": n}) is None
    assert lock.unreadable("std.session", {}) == {"type": "std.session", "found": None, "accepts": [n, n]}
    for other in (n - 1, n + 1, str(n), True):
        assert lock.unreadable("std.session", {"format": other})["found"] == other


def test_a_worker_with_the_lock_of_another_format_does_not_start(tmp_path):
    """Before it asks the Engine for anything: no Engine is there."""
    cls = packages.program("std.session")
    pkg = packages.spec("std.session")[0]
    locked = lock.entry(pkg.manifest, "")
    locked["types"]["std.session"] = 1
    locked["states"]["std.session"] = [1]  # an executor still holds a state of format 1
    (tmp_path / "lock.json").write_text(json.dumps({pkg.name: locked}))
    with pytest.raises(SystemExit) as e:
        runtime.serve("http://127.0.0.1:9", "t", [cls()], {"package_lock": str(tmp_path / "lock.json"),
                                                           "health_dir": str(tmp_path / "health")}, worker_id="w1")
    n = cls.State().format
    assert f"std.session: its states are of format 1, this code reads {n}" in str(e.value) and "unchanged" in str(e.value)
    health = json.loads((tmp_path / "health" / "w1.json").read_text())
    assert health["ok"] is False and "format 1" in health["package_lock"]["detail"]


# ---- the Configurator --------------------------------------------------------------------------------------


@pytest.mark.parametrize("op", ["upgrade", "prepare"])
def test_an_upgrade_to_code_that_cannot_read_the_states_changes_nothing(op):
    from entelia import codec
    from entelia.testing.system import System
    from entelia_core.configurator import Configurator, ConfiguratorState, Control, Phase
    s = System([Configurator])
    a, b = s.channel()
    s.add("conf", Configurator, ConfiguratorState(), [b])
    u = s.outside("u", [a])
    pkg = packages.spec("std.session")[0]
    locked = {pkg.name: {**lock.entry(pkg.manifest, "d1")}}
    newer = json.loads(json.dumps(pkg.manifest))
    for p in newer["programs"]:
        n = lock.state_version(p)[0] + 1
        p["state"] = {"version": n, "accepts": [n, n]}
    # a run done through ``b``: changes come through the run end (C1)
    s.executors["conf"].data = codec.typed("std.configurator", ConfiguratorState(step=Control.SELECT, phase=Phase.DONE, lock=locked, run_end=b).to_value())
    u.send(a, P.Call(1, {"op": op, "package": pkg.name, "manifest": newer, "digest": "d2", "generation": 0}))
    s.run()
    [out] = [m.out for m in u.read(P.Reply)]
    assert out["refused"].startswith("incompatible: type std.session") and "not accepted" in out["refused"]
    x = s.state("conf")
    assert x.lock == locked and x.generation == 0 and x.uninstalled == {}


# ---- the ledger -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("said", [None, 2])
def test_a_ledger_of_another_format_is_neither_used_nor_changed(effect_ledger, said):
    """Its own record says the format, inside the chain; one made before it did says none."""
    path = Path(effect_ledger["effect_ledger"])
    db = effects.connect(path)
    meta = json.loads(db.execute("SELECT doc FROM meta").fetchone()[0])
    if said is None:
        del meta["format"]
    else:
        meta["format"] = said
    db.execute("UPDATE meta SET doc = ?", (json.dumps(meta),))
    db.close()
    before = {p: p.read_bytes() for p in path.parent.iterdir() if p.is_file()}
    held = effects.Ledger(path, effect_ledger["system_namespace"])
    for use in (held.usable, lambda: effects_admin.opened(path).usable()):
        with pytest.raises(effects.Unusable) as e:
            use()
        assert e.value.why == "ledger_unavailable" and "format" in str(e.value) and "not changed" in str(e.value)
    held.close()
    with pytest.raises(effects_admin.Refused):  # nor is a new one made in its place
        effects_admin.create(path, "ns-other")
    assert before == {p: p.read_bytes() for p in path.parent.iterdir() if p.is_file()}


# ---- a real system of an earlier format ------------------------------------------------------------------------

OLD = "f8c53a2"
OLD_SDK = "6a06b88"  # the ``entelia`` commit OLD ran on: its SDK, from the repository ``ENTELIA`` names
PLAN_OF = """
import json, sys
from entelia_core.bootstrap import DEFINITION, bootstrap
from entelia_core.definitions import load
from pathlib import Path
print(json.dumps(bootstrap(load(Path(sys.argv[1]) / DEFINITION, {"sandbox_driver": "process"}))))
"""


class System:
    """One store, and the processes of one build of SEL on it: its Workers and its gateway."""

    def __init__(self, d: Path, old: Path) -> None:
        self.dir, self.old = d, old
        self.server: Any = None
        self.procs: list[subprocess.Popen] = []
        self.url = ""

    def run(self, code: str, *args: str) -> str:
        """What the earlier code prints."""
        return subprocess.run([sys.executable, "-c", code, *args], env=self.env(True), check=True, capture_output=True, text=True).stdout

    def env(self, old: bool) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV", "ENTELIA_CATALOG")}
        code = [self.old / "sdk" / "python" / "src", self.old / "std" / "src", *sorted(self.old.glob("packages/*/src")),
                self.old / "tests"] if old else [HERE]
        return {**env, "PYTHONPATH": os.pathsep.join(map(str, code))}

    def start(self, old: bool, cfg: dict, gateway: dict) -> None:
        run = f"{'old' if old else 'new'}-{len(self.procs)}"
        (self.dir / f"{run}.json").write_text(json.dumps(cfg))
        for pool, pkgs in POOLS.items():
            self.spawn(old, f"{run}-{pool}", ["-m", "entelia.worker_cli", "--packages", ",".join(pkgs), self.server.url,
                                              str(self.server.dir / "worker.token"), str(self.dir / f"{run}.json"), pool])
        port = _free_port()
        (self.dir / f"{run}-gw.json").write_text(json.dumps(gateway))
        self.spawn(old, f"{run}-gateway", ["-m", "entelia_session.gateway", str(self.dir / f"{run}-gw.json"), f"127.0.0.1:{port}"])
        self.url = f"http://127.0.0.1:{port}"
        until(lambda: self.up(), 30, "the gateway")

    def up(self) -> bool:
        try:
            return httpx.get(f"{self.url}/v1/me", headers={"Authorization": f"Bearer {ALICE}"}).status_code == 200
        except httpx.TransportError:
            return False

    def spawn(self, old: bool, name: str, argv: list[str]) -> None:
        log = open(self.dir / f"{name}.log", "ab")
        self.procs.append(subprocess.Popen([sys.executable, *argv], stdout=log, stderr=log, env=self.env(old), cwd=self.dir))

    def stop(self) -> None:
        for p in self.procs:
            p.terminate()
        for p in self.procs:
            assert p.wait(timeout=30) in (0, -15)
        self.procs = []

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        r = httpx.request(method, self.url + path, json=body or {}, timeout=60, headers={"Authorization": f"Bearer {ALICE}"})
        return r.status_code, r.json()

    def get(self, path: str, **params) -> dict:
        r = httpx.get(f"{self.server.direct_url}{path}", params=params, timeout=60,
                      headers={"Authorization": f"Bearer {self.server.token('admin.token')}"})
        r.raise_for_status()
        return r.json()

    def bootstrap(self) -> None:
        out = self.run(PLAN_OF, str(self.old / "definitions"))
        token = (self.server.dir / "aliases" / "admin").read_text()
        h = {"Authorization": f"Bearer {token}"}

        def results() -> dict:
            return state_of(httpx.get(f"{self.server.url}/v1/external/admin/data", headers=h).json()["data"])[1].get("results", {})
        for stage in json.loads(out):
            for c in stage:
                httpx.post(f"{self.server.url}/v1/external/admin/inputs", headers=h, json={
                    "input": base64.b64encode(json.dumps(c).encode()).decode()}).raise_for_status()
            until(lambda: all(c["key"] in results() for c in stage), 90, "a construction step")
        assert results()["bootstrap:run"]["ok"]["phase"] == "done"

    def kept(self) -> dict:
        """Everything the system is: its journal, its states and channels, who is exposed, its files."""
        n = self.get("/v1/admin/snapshot", prefix=0)["journal_length"]
        files = {str(p.relative_to(self.dir)): hashlib.sha256(p.read_bytes()).hexdigest()
                 for top in ("ws", "sandboxes", "vault", "effects") for p in sorted((self.dir / top).rglob("*")) if p.is_file()}
        return {"length": n, "journal": self.get("/v1/admin/journal", **{"from": 1, "limit": n}),
                "snapshot": self.get("/v1/admin/snapshot", prefix=n), "exposure": self.server.admin().exposure()["exposure"],
                "files": files}


@pytest.fixture
def system(start_server, tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    tar = subprocess.run(["git", "-C", str(REPO), "archive", OLD], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(old)], input=tar, check=True)
    sdk = os.environ.get("ENTELIA")
    if not sdk:
        pytest.skip("the earlier build's SDK: set ENTELIA to the entelia repository")
    tar = subprocess.run(["git", "-C", sdk, "archive", OLD_SDK, "sdk/python/src"], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(old)], input=tar, check=True)
    s = System(tmp_path / "system", old)
    start = s.run("import json; from entelia_core.bootstrap import m0; print(json.dumps(m0()))")
    s.server = server = start_server(json.loads(start), {"server.exposure_token_file": "exposure.token", "lease.reaper_interval_ms": 200})
    d = tmp_path / "system"
    (d / "ws" / "users" / "alice").mkdir(parents=True)
    (d / "ws" / "users" / "alice" / "plan.md").write_text("Plan: keep it\n")
    (d / "ws" / ".entelia-resource").write_text(json.dumps({"resource": "users"}))
    (d / "assertion.key").write_text("assertion-key-" + os.urandom(8).hex())
    (d / "secrets.json").write_text(json.dumps({"mcp": "mcp-" + os.urandom(8).hex()}))
    (d / "users.json").write_text(json.dumps(USERS))
    yield s
    for p in s.procs:
        p.kill()
        p.wait()


def test_a_system_of_an_earlier_format_is_refused_kept_and_still_its_own_codes(system):
    s, d = system, system.dir
    cfg = {"assertion_key_file": str(d / "assertion.key"), "policy": POLICY, "vault_dir": str(d / "vault"),
           "resource_secrets_file": str(d / "secrets.json"), "exposure_token_file": str(s.server.dir / "exposure.token"),
           "lease_ms": 2000, "storage": {"users": str(d / "ws")}, "model_scripts": ["fixtures.model_scripts"],
           "mcp_servers": {"tools": {"command": [sys.executable, str(s.old / "tests" / "mcp_server.py"), str(d / "secrets.json")]}},
           "sandbox_root": str(d / "sandboxes"), "health_dir": str(d / "health")}
    gateway = {"engine": s.server.url, "alias_dir": str(s.server.dir / "aliases"), "policy": POLICY,
               "assertion_key_file": str(d / "assertion.key"), "users_file": str(d / "users.json"), "vault_dir": str(d / "vault"),
               "resource_secrets_file": str(d / "secrets.json")}
    Gateway(gateway).alias_token("admin")
    s.start(True, cfg, gateway)
    s.bootstrap()
    sid = until(lambda: (r := s.call("POST", "/v1/sessions"))[0] == 202 and r[1]["session"], 60, "a session")
    until(lambda: s.call("GET", f"/v1/sessions/{sid}")[0] == 200, 60, "the session")
    client = SessionClient(lambda m, path, body: s.call(m, f"/v1/sessions/{sid}{path}", body), poll_s=0.05)
    assert client.post("t", {"op": "task", "text": "summarize /users/alice/plan.md"})[0] == 202
    [prompt] = until(lambda: s.call("GET", f"/v1/sessions/{sid}/prompts")[1].get("prompts"), 90, "the question")
    time.sleep(1)  # nothing is left to do but the answer
    s.stop()
    before = s.kept()
    assert before["length"] > 100 and before["files"]

    # this code: told no lock, so it learns the format from the first state it is offered
    namespace = effects.new_namespace()
    settings = {"effect_ledger": str(d / "effects" / "tools.sqlite"), "system_namespace": namespace}
    s.start(False, {**cfg, **settings}, {**gateway, **settings})

    def refused() -> list[dict]:
        found = [json.loads(p.read_text()) for p in (d / "health").glob("*.json")]
        return [h for h in found if h.get("state_format")]
    until(refused, 60, "the refusal")
    time.sleep(5)
    reports = refused()  # of the Workers that were offered an executor: a waiting system offers only the exposed ones
    assert "control" in [h["worker"] for h in reports]
    for h in reports:
        told = h["state_format"]
        assert h["ok"] is False and told["found"] is None and told["accepts"][0] == told["accepts"][1]
        assert "unchanged" in told["detail"] and told["type"].startswith("std.")
    [log] = d.glob("new-*-control.log")
    asked = log.read_text().count("/engine/acquire")
    time.sleep(3)
    assert asked and log.read_text().count("/engine/acquire") == asked  # it asks for no executor any more
    assert all(p.poll() is None for p in s.procs)  # they stay, and host nothing: no one has to start them again
    for pool in POOLS:
        [log] = d.glob(f"new-*-{pool}.log")
        text = log.read_text()
        assert "Traceback" not in text, text[-3000:]
        assert "bound alias" not in text
    for method, path in (("GET", "/v1/sessions"), ("POST", "/v1/sessions"), ("GET", f"/v1/sessions/{sid}"),
                         ("GET", f"/v1/sessions/{sid}/prompts"), ("POST", f"/v1/sessions/{sid}/requests")):
        status, out = s.call(method, path, {"op": "task", "text": "x"} if path.endswith("requests") else None)
        assert status == 503 and out["error"] == "state_format" and out["found"] is None, (method, path, status, out)
    engine = effects_admin.Engine(s.server.direct_url, s.server.token("admin.token"))
    with pytest.raises(effects_admin.Refused, match="format"):  # nor is it given a ledger
        effects_admin.init(Path(settings["effect_ledger"]), namespace, effects_admin.now_of(engine))
    from entelia_packages.engine import AdminUser, ToolError
    with pytest.raises(ToolError, match="format"):  # nor asked to change its packages
        AdminUser(s.server.url, (s.server.dir / "aliases" / "admin").read_text()).call("bootstrap:lookup", {"op": "lock"})
    s.stop()
    after = s.kept()
    assert after == before

    # its own code: everything is there, and the question is answered
    s.start(True, cfg, gateway)
    until(lambda: s.call("GET", f"/v1/sessions/{sid}/prompts")[1].get("prompts"), 60, "the question, still there")
    assert client.post("a", {"op": "respond", "prompt": prompt["prompt"], "answer": "yes"})[0] == 202
    done = until(lambda: (r := client.status("t")).get("status") == "done" and r, 90, "the task")
    assert done["result"]["ok"]["text"].startswith("Plan: keep it") and "style: yes" in done["result"]["ok"]["text"], done
    s.stop()


def test_a_system_of_this_format_starts_again(deployment):
    """The same refusal path, on states of the format this code writes: they are read."""
    d = deployment
    sid = d.session(ALICE)
    assert d.post(ALICE, sid, "t", {"op": "task", "text": "summarize /users/alice/notes/plan.md"})[0] == 202
    [p] = d.prompted(ALICE, sid)["prompts"]
    for name in list(d.workers):
        d.kill_worker(name)
    d.start_pools(2)
    assert d.respond(ALICE, sid, p["prompt"], "a", "yes")[0] == 202
    assert "style: yes" in d.done(ALICE, sid, "t")["result"]["ok"]["text"]
    for f in (d.dir / "health").glob("*-2.json"):
        assert not json.loads(f.read_text()).get("state_format"), f.read_text()


def _conf(lock_: dict, uninstalled: dict | None = None):
    from entelia import codec
    from entelia.testing.system import System
    from entelia_core.configurator import Configurator, ConfiguratorState, Control, Phase
    s = System([Configurator])
    a, b = s.channel()
    s.add("conf", Configurator, ConfiguratorState(), [b])
    u = s.outside("u", [a])
    s.executors["conf"].data = codec.typed("std.configurator", ConfiguratorState(
        step=Control.SELECT, phase=Phase.DONE, lock=lock_, uninstalled=uninstalled or {}, run_end=b).to_value())   # b: the run end (C1)
    calls = iter(range(1, 100))

    def ask(req: dict) -> dict:
        u.send(a, P.Call(next(calls), req))
        s.run()
        return [m.out for m in u.read(P.Reply)][-1]
    return s, ask


def _shifted(manifest: dict, version: str, by: int, reads_back: int) -> dict:
    """``manifest`` as ``version``: each type writes its state version + ``by`` and reads ``reads_back`` back."""
    m = json.loads(json.dumps(manifest))
    m["metadata"]["version"] = version
    for p in m["programs"]:
        v = lock.state_version(p)[0] + by
        p["state"] = {"version": v, "accepts": [v - reads_back, v]}
    return m


def test_successive_upgrades_cannot_strand_a_state_an_earlier_version_left():
    """1 → 2 (reads 1, 2) and then 3 (reads 2, 3): each step looks compatible with the last, but an executor that
    has not run since version 1 still holds a state of format 1. The lock keeps it in ``states`` and refuses 3."""
    pkg = packages.spec("std.session")[0]
    n = lock.state_version(next(p for p in pkg.manifest["programs"] if p["type"] == "std.session"))[0]
    s, ask = _conf({pkg.name: lock.entry(pkg.manifest, "d1")})
    out = ask({"op": "upgrade", "package": pkg.name, "manifest": _shifted(pkg.manifest, "9.1", 1, 1),
               "digest": "d2", "generation": 0})
    assert out == {"ok": {"upgraded": pkg.name, "version": "9.1"}}
    assert s.state("conf").lock[pkg.name]["states"]["std.session"] == [n, n + 1]
    out = ask({"op": "upgrade", "package": pkg.name, "manifest": _shifted(pkg.manifest, "9.2", 2, 1),
               "digest": "d3", "generation": 1})
    assert out["refused"].startswith("incompatible: type ") and "not accepted" in out["refused"], out
    last_only = {**s.state("conf").lock[pkg.name]}
    last_only["states"] = {t: [v] for t, v in last_only["types"].items()}
    assert lock.incompatible(last_only, _shifted(pkg.manifest, "9.2", 2, 1)) is None  # against 9.1 alone: accepted
    assert s.state("conf").lock[pkg.name]["version"] == "9.1"


@pytest.mark.parametrize("where", ["lock", "uninstalled"])
def test_no_package_brings_a_type_of_another(where):
    """One type, one implementation: a package that would bring a type another package provides, locked or
    uninstalled (its executors stay), is refused, and nothing changes."""
    pkg = packages.spec("std.session")[0]
    theirs = {**lock.entry(pkg.manifest, "d1"), "name": "acme/clone"}
    stealer = json.loads(json.dumps(pkg.manifest))
    stealer["metadata"] = {**stealer["metadata"], "name": "acme/stealer", "version": "1.0"}
    s, ask = _conf({"acme/clone": theirs} if where == "lock" else {},
                   {"acme/clone": theirs} if where == "uninstalled" else None)
    out = ask({"op": "prepare", "package": "acme/stealer", "manifest": stealer, "digest": "d9", "generation": 0})
    assert out["refused"].startswith("incompatible: types of another package: ") and "std.session" in out["refused"]
    assert "acme/stealer" not in s.state("conf").lock and s.state("conf").generation == 0


def test_a_packages_wheel_is_found_by_the_manifest_it_carries_not_by_its_name(tmp_path):
    """The restore check finds a package's wheel by the manifest the wheel carries: an outside package named
    ``acme/graph`` may be built as the distribution ``graph_kit`` (its file ``graph_kit-1.0.0-….whl``), and its
    digest is of that module's files. A wheel that is no Worker Package (the SDK, the library) is not one."""
    import base64
    import hashlib
    import zipfile

    from entelia.artifacts import wheel_digest
    from entelia_std.lock import restore_problems

    def wheel(dist: str, files: dict[str, bytes]) -> Path:
        path = tmp_path / f"{dist}-1.0.0-py3-none-any.whl"
        sha = {n: base64.urlsafe_b64encode(hashlib.sha256(b).digest()).rstrip(b"=").decode() for n, b in files.items()}
        record = "".join(f"{n},sha256={sha[n]},{len(b)}\n" for n, b in files.items()) + f"{dist}-1.0.0.dist-info/RECORD,,\n"
        with zipfile.ZipFile(path, "w") as z:
            for n, b in files.items():
                z.writestr(n, b)
            z.writestr(f"{dist}-1.0.0.dist-info/RECORD", record)
        return path
    manifest = b"apiVersion: entelia.adventibus.com/v1\nkind: WorkerPackage\nmetadata: {name: acme/graph, version: 1.0.0}\n"
    graph = wheel("graph_kit", {"graph_kit/__init__.py": b"", "graph_kit/entelia.yaml": manifest})
    wheel("some_library", {"some_library/__init__.py": b""})
    digest = wheel_digest(graph)
    assert restore_problems({"acme/graph": {"version": "1.0.0", "digest": digest}}, tmp_path) == []
    assert restore_problems({"acme/graph": {"version": "1.0.0", "digest": "0" * 64}}, tmp_path) \
        == ["acme/graph 1.0.0: no wheel with the locked digest"]
    assert restore_problems({"acme/graph": {"version": "2.0.0", "digest": digest}}, tmp_path) == ["acme/graph 2.0.0: no wheel"]
    # a file changed after the wheel was built, its RECORD not: reported, not raised
    with zipfile.ZipFile(graph) as z:
        kept = {n: z.read(n) for n in z.namelist()}
    with zipfile.ZipFile(graph, "w") as z:
        for n, data in kept.items():
            z.writestr(n, b"changed" if n == "graph_kit/__init__.py" else data)
    [problem] = restore_problems({"acme/graph": {"version": "1.0.0", "digest": digest}}, tmp_path)
    assert problem.startswith("acme/graph 1.0.0: no wheel with the locked digest (") and "differs from its record" in problem
    # the platform tool refuses such a wheel as a switch's new version, before it reaches the Engine
    run = subprocess.run([sys.executable, "-m", "entelia_packages", "--engine", "http://127.0.0.1:9", "--home",
                          str(tmp_path / "home"), "switch", "acme/graph", "--wheel", str(graph)],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 1 and "differs from its record" in json.loads(run.stdout)["refused"], run.stdout + run.stderr
    # a truncated wheel, or one whose manifest is no YAML: reported, not raised
    (tmp_path / "graph_kit-1.0.0-py3-none-any.whl").write_bytes(b"PK\x03\x04 cut short")
    with zipfile.ZipFile(tmp_path / "other_kit-1.0.0-py3-none-any.whl", "w") as z:
        z.writestr("other_kit/entelia.yaml", "metadata: [unclosed")
    [problem] = restore_problems({"acme/graph": {"version": "1.0.0", "digest": digest}}, tmp_path)
    assert problem.startswith("acme/graph 1.0.0: no wheel (unreadable: ") and "BadZipFile" in problem and "other_kit-1.0.0-py3-none-any.whl: ParserError" in problem, problem
