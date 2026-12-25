"""A real OpenBao server as the credential store (production.md C5). Set ``ENTELIA_BAO_BIN`` to
its binary (``go build -o bao .`` in an OpenBao checkout). A dev server (in memory, KV v2 at
``secret``) with an AppRole whose policy covers only ``secret/*/entelia/...`` (secrets, grants, and the kept
entries of the OAuth flows, ``oauth-*``, and of Auth, ``auth-*``); its tokens live
``token_ttl`` seconds, so a Worker logs in again during a test."""

from __future__ import annotations

import os
import secrets
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from .minio import free_port

BAO = os.environ.get("ENTELIA_BAO_BIN")
POLICY = """
path "secret/data/entelia/secrets/*"     { capabilities = ["read"] }
path "secret/data/entelia/grants/*"      { capabilities = ["create", "read"] }
path "secret/metadata/entelia/grants/*"  { capabilities = ["delete"] }
path "secret/data/entelia/oauth-*"         { capabilities = ["create", "update", "read"] }
path "secret/metadata/entelia/oauth-*"     { capabilities = ["delete"] }
path "secret/data/entelia/auth-*"          { capabilities = ["create", "update", "read"] }
"""


class OpenBao:
    def __init__(self, addr: str, root: str, d: Path) -> None:
        self.addr, self.root, self.dir = addr, root, d
        self.http = httpx.Client(base_url=addr, headers={"X-Vault-Token": root}, timeout=10)

    def put_secret(self, name: str, value: str) -> None:
        self.http.post(f"/v1/secret/data/entelia/secrets/{name}", json={"data": {"value": value}}).raise_for_status()

    def config(self) -> dict:
        """The Worker's ``bao`` configuration: an AppRole login from two files."""
        return {"addr": self.addr, "approle": {"role_id_file": str(self.dir / "role_id"),
                                               "secret_id_file": str(self.dir / "secret_id")}}

    def secret_id(self) -> str:
        return (self.dir / "secret_id").read_text()


def start(d: Path, token_ttl: int = 3) -> tuple[subprocess.Popen, OpenBao]:
    if not BAO:
        pytest.skip("OpenBao: set ENTELIA_BAO_BIN to an OpenBao binary")
    port, root = free_port(), secrets.token_hex(16)
    proc = subprocess.Popen([BAO, "server", "-dev", f"-dev-root-token-id={root}",
                             f"-dev-listen-address=127.0.0.1:{port}"],
                            stdout=open(d / "bao.log", "w"), stderr=subprocess.STDOUT, env={**os.environ, "HOME": str(d)})
    bao = OpenBao(f"http://127.0.0.1:{port}", root, d)
    for _ in range(200):
        try:
            if bao.http.get("/v1/sys/health").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    else:
        proc.kill()
        raise RuntimeError("OpenBao did not start: " + (d / "bao.log").read_text()[-2000:])
    h = bao.http
    h.post("/v1/sys/auth/approle", json={"type": "approle"}).raise_for_status()
    h.put("/v1/sys/policies/acl/entelia-worker", json={"policy": POLICY}).raise_for_status()
    h.post("/v1/auth/approle/role/worker", json={"token_policies": ["entelia-worker"], "token_ttl": f"{token_ttl}s",
                                                  "token_max_ttl": f"{token_ttl}s"}).raise_for_status()
    role_id = h.get("/v1/auth/approle/role/worker/role-id").raise_for_status().json()["data"]["role_id"]
    secret_id = h.post("/v1/auth/approle/role/worker/secret-id").raise_for_status().json()["data"]["secret_id"]
    for name, value in (("role_id", role_id), ("secret_id", secret_id)):
        fd = os.open(d / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(value)
    return proc, bao


@pytest.fixture
def openbao(tmp_path):
    proc, bao = start(tmp_path)
    yield bao
    proc.kill()
    proc.wait()
