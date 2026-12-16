"""The reference deployment (production.md E): the standard system built from a minimal M0 on
independent processes, with real backends and one Worker pool in a container.

    python deploy/reference/launch.py up   deploy/reference/reference.yaml
    python deploy/reference/launch.py down deploy/reference/reference.yaml

``up`` starts, in order:
1. MinIO (a process) and Keycloak (a container, the realm imported).
2. The engine, initialized from ``M0`` (``entelia_core.bootstrap.m0``).
3. The gateway, with OIDC from Keycloak.
4. The MCP server over Streamable HTTP (the official SDK's).
5. One Worker per pool, each from its artifact environment; a ``container`` pool runs in a container,
   installed there from its hashed lockfile.
6. The bootstrap: the definition compiled and run by the Configurator, with the package lock.

It writes ``<dir>/deployment.json``: the URLs, the admin token's file, Keycloak's issuer. Secrets
are read from the environment (``secrets``) or generated (the MCP server's, the stream key). They
are written owner-only into the secrets file, never into the configuration. ``down`` stops what
``up`` recorded, by process id and container name.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets as rnd
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import yaml

SEL = Path(__file__).resolve().parents[2]



def free_port() -> int:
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

def until(test, timeout: float, what: str):
    deadline = time.monotonic() + timeout
    while True:
        try:
            v = test()
        except (httpx.HTTPError, OSError):
            v = None
        if v:
            return v
        if time.monotonic() > deadline:
            raise SystemExit(f"timed out: {what}")
        time.sleep(0.5)


class Reference:
    def __init__(self, path: Path) -> None:
        self.config = path.resolve()
        self.base = path.parent.resolve()
        self.c = yaml.safe_load(path.read_text())
        self.dir = self.path(self.c["dir"])
        self.artifacts = self.path(self.c["artifacts"])
        self.ports = self.c["ports"]
        self.name = str(self.c.get("name", "ref"))  # container names: entelia-<name>-…
        self.procs: dict[str, int] = {}
        self.how: dict[str, dict] = {}  # how each process was started, to start it again (no secret values)
        self.containers: list[str] = []
        if (self.dir / "pids.json").exists():
            rec = json.loads((self.dir / "pids.json").read_text())
            self.procs, self.how, self.containers = rec["procs"], rec.get("how", {}), rec["containers"]

    def path(self, p: str) -> Path:
        return (self.base / p).resolve()

    def record(self) -> None:
        (self.dir / "pids.json").write_text(json.dumps({"procs": self.procs, "how": self.how, "containers": self.containers}))

    def spawn(self, name: str, argv: list[str], env: dict | None = None, cwd: Path | None = None,
              secret_env: dict | None = None) -> None:
        """Start ``name``: ``env`` adds plain values, ``secret_env`` maps variables to names in the
        secrets file (read when started, never recorded). The configuration's own secret variables
        are not passed on: a process gets only what it is given."""
        self.how[name] = {"argv": argv, "env": env or {}, "cwd": str(cwd) if cwd else None, "secret_env": secret_env or {}}
        held = set((self.c.get("secrets") or {}).values()) | {"VIRTUAL_ENV", "PYTHONPATH"}
        full = {k: v for k, v in os.environ.items() if k not in held} | (env or {})
        if secret_env:
            values = json.loads((self.dir / "secrets.json").read_text())
            full |= {var: values[name] for var, name in secret_env.items()}
        log = open(self.dir / "logs" / f"{name}.log", "ab")
        p = subprocess.Popen(argv, stdout=log, stderr=log, env=full, cwd=cwd, start_new_session=True)
        self.procs[name] = p.pid
        self.record()

    def kill(self, name: str) -> None:
        """Kill ``name`` at once (SIGKILL; a container: docker kill), as a crash would."""
        if name in self.containers:
            subprocess.run(["docker", "kill", name], capture_output=True)
            return
        try:
            os.killpg(self.procs[name], signal.SIGKILL)
        except ProcessLookupError:
            pass

    def start(self, name: str) -> None:
        """Start ``name`` again as it was started (a container: docker start)."""
        if name in self.containers:
            subprocess.run(["docker", "start", name], check=True, capture_output=True)
            return
        h = self.how[name]
        self.spawn(name, h["argv"], h["env"], Path(h["cwd"]) if h["cwd"] else None, h["secret_env"])

    def docker(self, name: str, args: list[str]) -> None:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        subprocess.run(["docker", "run", "-d", "--name", name, *args], check=True, capture_output=True)
        self.containers.append(name)
        self.record()

    # ---- the steps ----------------------------------------------------------------------------

    def secrets(self) -> Path:
        values = {name: os.environ[var] for name, var in (self.c.get("secrets") or {}).items() if os.environ.get(var)}
        missing = [var for name, var in (self.c.get("secrets") or {}).items() if not os.environ.get(var)]
        if missing:
            raise SystemExit(f"missing in the environment: {missing}")
        values |= {"mcp": rnd.token_hex(16), "stream_key": rnd.token_hex(16),
                   "minio-user": "entelia" + rnd.token_hex(4), "minio-password": rnd.token_hex(16)}
        f = self.dir / "secrets.json"
        f.touch(mode=0o600)
        f.write_text(json.dumps(values))
        return f

    def minio(self, s: dict) -> dict:
        data = self.dir / "minio"
        data.mkdir(exist_ok=True)
        self.spawn("minio", [str(self.path(self.c["minio"])), "server", str(data), "--address",
                             f"127.0.0.1:{self.ports['minio']}", "--console-address", "127.0.0.1:0"],
                   secret_env={"MINIO_ROOT_USER": "minio-user", "MINIO_ROOT_PASSWORD": "minio-password"})
        url = f"http://127.0.0.1:{self.ports['minio']}"
        until(lambda: httpx.get(f"{url}/minio/health/ready").status_code == 200, 60, "MinIO")
        import boto3
        s3 = boto3.client("s3", endpoint_url=url, aws_access_key_id=s["minio-user"], aws_secret_access_key=s["minio-password"],
                          region_name="us-east-1")
        if "users" not in [b["Name"] for b in s3.list_buckets().get("Buckets", [])]:
            s3.create_bucket(Bucket="users")
        try:  # the storage's identity (entelia-workspace targets), written once, never renamed
            s3.put_object(Bucket="users", Key=".entelia-resource", Body=json.dumps({"resource": "users"}).encode(),
                          IfNoneMatch="*")
        except s3.exceptions.ClientError as e:
            if e.response.get("Error", {}).get("Code") != "PreconditionFailed":
                raise
        return {"users": {"endpoint": url, "bucket": "users", "root": "", "access_key_env": "ENTELIA_S3_KEY",
                          "secret_key_env": "ENTELIA_S3_SECRET"}}

    def keycloak(self) -> str:
        kc = self.c["keycloak"]
        self.docker(f"entelia-{self.name}-keycloak", [
            "-p", f"127.0.0.1:{self.ports['keycloak']}:8080", "-e", "KC_BOOTSTRAP_ADMIN_USERNAME=admin",
            "-e", "KC_BOOTSTRAP_ADMIN_PASSWORD=" + rnd.token_hex(8),
            "-v", f"{self.path(kc['realm'])}:/opt/keycloak/data/import/realm.json:ro",
            kc["image"], "start-dev", "--import-realm"])
        issuer = f"http://127.0.0.1:{self.ports['keycloak']}/realms/entelia"
        until(lambda: httpx.get(f"{issuer}/.well-known/openid-configuration").status_code == 200, 240, "Keycloak")
        return issuer

    def engine(self) -> str:
        from entelia_core.bootstrap import m0
        e = self.dir / "engine"
        (e / "aliases").mkdir(parents=True, exist_ok=True)
        (e / "server.toml").write_text("\n".join([
            "[store]", 'path = "state.db"', "[server]", f'listen = "0.0.0.0:{self.ports["engine"]}"',
            'exposure_token_file = "exposure.token"', "[log]", 'level = "info"', 'format = "text"',
            "[lease]", "reaper_interval_ms = 500", ""]))
        (e / "m0.json").write_text(json.dumps(m0()))
        binary = str(self.path(self.c["engine"]))
        subprocess.run([binary, "init", "--initial", "m0.json", "--config", "server.toml"], cwd=e, check=True,
                       capture_output=True)
        self.spawn("engine", [binary, "serve", "--config", "server.toml"], cwd=e)
        url = f"http://127.0.0.1:{self.ports['engine']}"
        until(lambda: (e / "admin.token").exists() and (e / "worker.token").exists(), 60, "the engine's tokens")
        token = (e / "admin.token").read_text().strip()
        until(lambda: httpx.get(f"{url}/v1/admin/executors", headers={"Authorization": f"Bearer {token}"}).status_code < 500,
              60, "the engine")
        return url

    def mcp(self, secrets_file: Path) -> dict:
        port = free_port()  # a port the kernel reports free, never a guess in its ephemeral range
        self.spawn("mcp-http", [sys.executable, str(SEL / "tests" / "mcp_http_server.py"), str(secrets_file), str(port)])
        until(lambda: httpx.post(f"http://127.0.0.1:{port}/mcp", json={}).status_code in (400, 401, 404, 405, 406), 60,
              "the MCP server")
        return {"tools": {"transport": "http", "url": f"http://127.0.0.1:{port}/mcp"}}

    def effects(self, engine: str) -> dict:
        """The system's namespace and its Tools' effect ledger, made once, here, with the system: the
        two settings every Worker and the gateway get. A ledger lost later is never made again by a
        start (docs/operations/restore.md)."""
        from entelia_std import effects, effects_admin
        namespace, ledger = effects.new_namespace(), self.dir / "effects" / "tools.sqlite"
        admin = (self.dir / "engine" / "admin.token").read_text().strip()
        effects_admin.init(ledger, namespace, effects_admin.now_of(effects_admin.Engine(engine, admin)))
        return {"effect_ledger": str(ledger), "system_namespace": namespace}

    def worker_config(self, secrets_file: Path, s3: dict, mcp: dict, issuer: str) -> Path:
        cfg = {
            "assertion_key_file": str(self.dir / "assertion.key"), "policy": self.c.get("policy", POLICY),
            "vault_dir": str(self.dir / "vault"), "resource_secrets_file": str(secrets_file),
            "exposure_token_file": str(self.dir / "engine" / "exposure.token"),
            **s3, "mcp_servers": mcp, "sandbox_root": str(self.dir / "sandboxes"),
            "stream_url": f"http://127.0.0.1:{self.ports['gateway']}",
            "package_lock": str(self.dir / "lock.json"),
            **self.ledger, "health_dir": str(self.dir / "health"),
            **(self.c.get("worker") or {})}
        f = self.dir / "worker.json"
        f.write_text(json.dumps(cfg))
        return f

    def gateway(self, secrets_file: Path, issuer: str) -> str:
        cfg = {"engine": f"http://127.0.0.1:{self.ports['engine']}", "alias_dir": str(self.dir / "engine" / "aliases"),
               "policy": self.c.get("policy", POLICY), "assertion_key_file": str(self.dir / "assertion.key"),
               "oidc": {"issuer": issuer, "audience": "entelia-gateway", "principal_claim": "preferred_username"},
               "vault_dir": str(self.dir / "vault"), "resource_secrets_file": str(secrets_file), **self.ledger}
        (self.dir / "gateway.json").write_text(json.dumps(cfg))
        py = self.artifacts / "envs" / "control" / "bin" / "python"
        self.spawn("gateway", [str(py), "-m", "entelia_session.gateway", str(self.dir / "gateway.json"),
                               f"127.0.0.1:{self.ports['gateway']}"])
        url = f"http://127.0.0.1:{self.ports['gateway']}"
        until(lambda: httpx.get(f"{url}/v1/sessions").status_code == 401, 60, "the gateway")
        return url

    def workers(self, cfg: Path, s: dict) -> None:
        token = self.dir / "engine" / "worker.token"
        catalog = os.pathsep.join(str(p) for p in sorted((self.artifacts / "catalog").iterdir()))
        env = {"ENTELIA_CATALOG": catalog}
        s3 = {"ENTELIA_S3_KEY": "minio-user", "ENTELIA_S3_SECRET": "minio-password"}
        for pool in self.c["pools"]:
            name = pool["env"]
            packages = (self.artifacts / "envs" / name / "packages.txt").read_text().split()
            if pool.get("container"):
                self.container_worker(name, packages, cfg, token, env)
                continue
            py = self.artifacts / "envs" / name / "bin" / "python"
            self.spawn(f"worker-{name}", [str(py), "-m", "entelia.worker_cli", "--packages", ",".join(packages),
                                          f"http://127.0.0.1:{self.ports['engine']}", str(token), str(cfg), f"{name}-1"],
                       env, secret_env=s3)

    def container_worker(self, name: str, packages: list[str], cfg: Path, token: Path, env: dict) -> None:
        """A Worker on another network host: a container that installs its environment from the
        hashed lockfile (the wheels mounted where the lockfile names them) and reaches the engine
        through the host's address."""
        a = self.artifacts
        script = (f"python -m venv /env && /env/bin/pip install -q --require-hashes -r {a}/locks/{name}.txt && "
                  f"exec /env/bin/python -m entelia.worker_cli --packages {','.join(packages)} "
                  f"http://host.docker.internal:{self.ports['engine']} {token} {cfg}.container {name}-c1")
        c = json.loads(cfg.read_text())
        c["stream_url"] = f"http://host.docker.internal:{self.ports['gateway']}"
        Path(f"{cfg}.container").write_text(json.dumps(c))
        self.docker(f"entelia-{self.name}-worker-{name}", [
            "--add-host", "host.docker.internal:host-gateway",
            "-v", f"{a}:{a}:ro", "-v", f"{self.dir}:{self.dir}",
            "-e", f"ENTELIA_CATALOG={env['ENTELIA_CATALOG']}",
            "python:3.12-slim", "sh", "-c", script])

    def bootstrap(self, engine: str) -> dict:
        from entelia_core.bootstrap import bootstrap
        from entelia_core.definitions import compile_definition
        doc = yaml.safe_load(self.path(self.c["definition"]).read_text())
        for p in self.c.get("patch") or []:
            *parents, last = p["path"].split(".")
            node = doc
            for k in parents:
                node = node[k]
            if p.get("append"):
                node[last].append(p["value"])
            else:
                node[last] = p["value"]
        os.environ["ENTELIA_CATALOG"] = os.pathsep.join(str(p) for p in sorted((self.artifacts / "catalog").iterdir()))
        plan = compile_definition(doc, self.c.get("spec") or {})
        lock = json.loads((self.artifacts / "lock.json").read_text())
        admin = rnd.token_hex(16)
        alias = self.dir / "engine" / "aliases"
        (alias / ".admin.part").write_text(admin)
        (alias / ".admin.part").replace(alias / "admin")
        (self.dir / "admin.token").write_text(admin)
        os.chmod(self.dir / "admin.token", 0o600)
        h = {"Authorization": f"Bearer {admin}"}
        import base64

        def results():
            data = httpx.get(f"{engine}/v1/external/admin/data", headers=h).json()["data"]
            from entelia_std.protocol import state_of
            return state_of(data)[1]["results"]
        for stage in bootstrap(plan, lock, self.ledger["system_namespace"]):
            for c in stage:
                raw = base64.b64encode(json.dumps(c).encode()).decode()
                until(lambda: httpx.post(f"{engine}/v1/external/admin/inputs", json={"input": raw}, headers=h).status_code < 300,
                      120, "the admin alias")
            got = until(lambda: all(c["key"] in results() for c in stage) and results(), 300, "the bootstrap stage")
            if not all("ok" in got[c["key"]] for c in stage):
                raise SystemExit(f"bootstrap refused: {got}")
        if got["bootstrap:run"]["ok"]["phase"] != "done":
            raise SystemExit(f"bootstrap failed: {got['bootstrap:run']}")
        return got

    def up(self) -> None:
        if self.dir.exists():
            raise SystemExit(f"{self.dir} exists: down first")
        (self.dir / "logs").mkdir(parents=True)
        (self.dir / "assertion.key").write_text(rnd.token_hex(32))
        os.chmod(self.dir / "assertion.key", 0o600)
        shutil.copy(self.artifacts / "lock.json", self.dir / "lock.json")  # the operator's, exported again after the bootstrap
        secrets_file = self.secrets()
        s = json.loads(secrets_file.read_text())
        if self.c.get("storage", "s3") == "s3":  # MinIO: the users' storage on S3
            s3 = {"s3": self.minio(s)}
        else:  # a local filesystem: the users' storage a directory of the deployment
            (self.dir / "ws" / "users").mkdir(parents=True)
            (self.dir / "ws" / ".entelia-resource").write_text(json.dumps({"resource": "users"}))  # its identity
            s3 = {"storage": {"users": str(self.dir / "ws")}}
        issuer = self.keycloak()
        engine = self.engine()
        self.ledger = self.effects(engine)
        mcp = self.mcp(secrets_file)
        cfg = self.worker_config(secrets_file, s3, mcp, issuer)
        gateway = self.gateway(secrets_file, issuer)
        self.workers(cfg, s)
        self.bootstrap(engine)
        (self.dir / "deployment.json").write_text(json.dumps({
            "engine": engine, "gateway": gateway, "admin_token_file": str(self.dir / "admin.token"),
            "issuer": issuer, "client_id": "entelia-gateway", "storage": self.c.get("storage", "s3"), "name": self.name,
            "pools": [p["env"] for p in self.c["pools"]], "config": str(self.config)}, indent=1))
        print(json.dumps({"gateway": gateway, "engine": engine, "issuer": issuer}))

    def down(self) -> None:
        f = self.dir / "pids.json"
        if not f.exists():
            return
        rec = json.loads(f.read_text())
        for name, pid in rec["procs"].items():
            try:
                os.killpg(pid, signal.SIGTERM)  # each was started in its own session
            except ProcessLookupError:
                pass
        for c in rec["containers"]:
            subprocess.run(["docker", "rm", "-f", c], capture_output=True)
        # the Sandbox's runtime containers of this deployment (labelled with its sandboxes root)
        found = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=entelia.sandbox.root={self.dir / 'sandboxes'}"],
                               capture_output=True, text=True)
        for c in found.stdout.split():
            subprocess.run(["docker", "rm", "-f", c], capture_output=True)
        f.unlink()


POLICY = {"allow": {
    "alice": ["createSession", "use:model", "use:workspace", "use:sandbox", "use:mcp", "use:auth", "use:ui", "use:agents",
              "use:docs", "credential:mcp", "session:task", "session:respond", "session:open", "session:message",
              "session:stop", "session:close", "session:refresh", "session:end", "session:file", "session:delegate", "session:resolve",
              "session:reserve", "session:release", "session:lane_close"],
    "bob": ["createSession", "use:model", "use:workspace", "use:ui", "session:task", "session:respond", "session:open",
            "session:message", "session:close", "session:end", "session:file", "session:reserve", "session:release",
            "session:lane_close"],
}, "tenants": {"example": {"members": ["alice", "bob", "carol"]}, "other": {"members": ["erin"]}}}


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("cmd", choices=["up", "down", "kill", "start"])
    a.add_argument("config", type=Path)
    a.add_argument("names", nargs="*", help="kill/start: process names (pids.json) or container names")
    args = a.parse_args()
    r = Reference(args.config)
    if args.cmd in ("kill", "start"):
        for n in args.names:
            getattr(r, args.cmd)(n)
        return
    if args.cmd == "down":
        r.down()
        return
    try:
        r.up()
    except BaseException:
        r.down()
        raise


if __name__ == "__main__":
    main()
