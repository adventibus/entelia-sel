"""A real OpenID Connect issuer for the gateway's OIDC identity provider (production.md C5): Dex,
with two static users (alice, bob; password "password") and the gateway's client. Set
``ENTELIA_DEX_BIN`` to its binary (``go build ./cmd/dex`` in a Dex checkout)."""

from __future__ import annotations

import json
import os
import subprocess
import time

import httpx
import pytest

from .minio import free_port

DEX = os.environ.get("ENTELIA_DEX_BIN")
HASH = "$2a$10$2b2cU8CPhOTaGrs1HRQuAueS7JTT5ZHsHSzYiFPm1leZck7Mc8T4W"  # bcrypt of "password" (Dex's example)
CLIENT, CLIENT_SECRET = "entelia-gateway", "entelia-gateway-secret"


class Dex:
    def __init__(self, issuer: str) -> None:
        self.issuer = issuer

    def token(self, user: str, client: str = CLIENT, secret: str = CLIENT_SECRET) -> str:
        """An ID token for ``user`` (resource-owner password grant: tests only)."""
        r = httpx.post(f"{self.issuer}/token", auth=(client, secret), timeout=10, data={
            "grant_type": "password", "username": f"{user}@example.com", "password": "password",
            "scope": "openid profile email"})
        r.raise_for_status()
        return r.json()["id_token"]


def start(d, id_token_ttl: str = "10m") -> tuple[subprocess.Popen, Dex]:
    if not DEX:
        pytest.skip("OIDC: set ENTELIA_DEX_BIN to a Dex binary")
    port = free_port()
    issuer = f"http://127.0.0.1:{port}/dex"
    users = [{"email": f"{u}@example.com", "hash": HASH, "username": u, "preferredUsername": u, "userID": f"id-{u}"}
             for u in ("alice", "bob")]
    client = lambda cid, sec: {"id": cid, "secret": sec, "name": cid, "redirectURIs": ["http://127.0.0.1/cb"]}  # noqa: E731
    config = {"issuer": issuer, "storage": {"type": "memory"}, "web": {"http": f"127.0.0.1:{port}"},
              "oauth2": {"passwordConnector": "local", "skipApprovalScreen": True},
              "expiry": {"idTokens": id_token_ttl},
              "enablePasswordDB": True, "staticPasswords": users,
              "staticClients": [client(CLIENT, CLIENT_SECRET), client("another-app", "another-secret")],
              "logger": {"level": "warn"}}
    (d / "dex.yaml").write_text(json.dumps(config))  # YAML is a superset of JSON
    proc = subprocess.Popen([DEX, "serve", str(d / "dex.yaml")], stdout=open(d / "dex.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(200):
        try:
            if httpx.get(f"{issuer}/.well-known/openid-configuration", timeout=1).status_code == 200:
                return proc, Dex(issuer)
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    proc.kill()
    raise RuntimeError("Dex did not start: " + (d / "dex.log").read_text()[-2000:])


@pytest.fixture
def dex(tmp_path):
    proc, issuer = start(tmp_path)
    yield issuer
    proc.kill()
    proc.wait()
