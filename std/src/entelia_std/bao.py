"""OpenBao (or HashiCorp Vault) as the credential store (production.md C5): the Worker's secrets and
the references Auth issues live in a KV version 2 engine; nothing of them in a file of the
Worker's or in committed data.

Configuration ``bao``:

    addr: http://127.0.0.1:8200
    mount: secret                    # the KV v2 mount (default "secret")
    prefix: entelia                  # every path below it (default "entelia")
    approle: {role_id_file: …, secret_id_file: …}   # how the Worker logs in; or
    token_file: …                    # a token (development)

Layout: ``<prefix>/secrets/<name>`` holds a secret's ``value`` (a model service's key, an MCP
connection's own secret, an OAuth client secret, a resource's secret); ``<prefix>/grants/<ι>`` a
reference's grant, written once (``cas=0``: an ι is never overwritten). The Worker's policy should
allow read on ``secrets/*`` and create, read and delete on ``grants/*``, nothing else.

The login is renewed by logging in again when the store answers 403 (an expired token); a
secret's absence (404) is ``None``. Any other failure raises: a store that cannot answer is not a
missing secret.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import httpx

from .credentials import StoreUnavailable

NAME_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")


class BaoError(StoreUnavailable):
    """The store did not answer (unreachable, refused, or an unexpected status)."""


class Bao:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.http = httpx.Client(base_url=cfg["addr"].rstrip("/"), timeout=10)
        self.mount = cfg.get("mount", "secret")
        self.prefix = cfg.get("prefix", "entelia").strip("/")
        self.token: str | None = None
        self.lock = threading.Lock()

    def _login(self) -> str:
        if "token_file" in self.cfg:
            return Path(self.cfg["token_file"]).read_text().strip()
        role = self.cfg["approle"]
        try:
            r = self.http.post("/v1/auth/approle/login", json={
                "role_id": Path(role["role_id_file"]).read_text().strip(),
                "secret_id": Path(role["secret_id_file"]).read_text().strip()})
        except httpx.HTTPError as e:
            raise BaoError(f"unreachable: {type(e).__name__}") from None
        if r.status_code != 200:
            raise BaoError(f"login refused: {r.status_code}")
        return r.json()["auth"]["client_token"]

    def _call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        for attempt in (0, 1):
            with self.lock:
                if self.token is None or attempt:
                    self.token = self._login()
                token = self.token
            try:
                r = self.http.request(method, path, headers={"X-Vault-Token": token}, **kw)
            except httpx.HTTPError as e:
                raise BaoError(f"unreachable: {type(e).__name__}") from None
            if r.status_code != 403 or attempt:
                return r
        raise AssertionError("unreachable")

    def _path(self, kind: str, name: str, api: str = "data") -> str:
        if not name or not set(name) <= NAME_OK or name.startswith("."):
            raise ValueError("a name the store does not accept")
        return f"/v1/{self.mount}/{api}/{self.prefix}/{kind}/{name}"

    def read(self, kind: str, name: str) -> dict | None:
        r = self._call("GET", self._path(kind, name))
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise BaoError(f"read {kind}: {r.status_code}")
        return r.json()["data"]["data"]

    def read_versioned(self, kind: str, name: str) -> tuple[dict, int] | None:
        r = self._call("GET", self._path(kind, name))
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise BaoError(f"read {kind}: {r.status_code}")
        body = r.json()["data"]
        return body["data"], int(body["metadata"]["version"])

    def write(self, kind: str, name: str, data: dict, cas: int | None = None) -> bool:
        """Written (replacing); with ``cas``, only over that version: False if another came first."""
        r = self._call("POST", self._path(kind, name), json={**({"options": {"cas": cas}} if cas is not None else {}),
                                                              "data": data})
        if r.status_code == 400 and cas is not None and "check-and-set" in r.text:
            return False
        if r.status_code != 200:
            raise BaoError(f"write {kind}: {r.status_code}")
        return True

    def create(self, kind: str, name: str, data: dict) -> None:
        """Written once: an existing entry is never replaced (check-and-set 0)."""
        r = self._call("POST", self._path(kind, name), json={"options": {"cas": 0}, "data": data})
        if r.status_code != 200:
            raise BaoError(f"create {kind}: {r.status_code}")

    def delete(self, kind: str, name: str) -> None:
        r = self._call("DELETE", self._path(kind, name, "metadata"))  # every version
        if r.status_code not in (200, 204, 404):
            raise BaoError(f"delete {kind}: {r.status_code}")
