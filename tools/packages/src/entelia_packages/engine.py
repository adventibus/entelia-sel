"""The two parties the tool talks to: the Engine's admin API (executors, snapshots, restore and the
Worker credentials of E-10) and the Admin User executor (keyed calls through its ends).

The Engine knows nothing of packages here: the tool reads committed states and acts on
credentials; every package decision is the Configurator's, through the Admin User.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from typing import Any

import httpx

from entelia_std import lock
from entelia_std.protocol import state_of


class ToolError(Exception):
    """A refusal or a failure the operator must see; nothing after it was done."""


class NoCredentialApi(ToolError):
    """The Engine has no Worker credential API (E-10)."""


def sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Engine:
    """The Engine's admin API (``/v1/admin/*``)."""

    def __init__(self, url: str, admin_token: str, timeout: float = 60.0) -> None:
        self.url = url.rstrip("/")
        self.http = httpx.Client(base_url=self.url, timeout=timeout, headers={"Authorization": f"Bearer {admin_token}"})

    def _json(self, r: httpx.Response) -> Any:
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = r.text
            raise ToolError(f"{r.request.method} {r.request.url.path}: {r.status_code} {body}")
        return r.json() if r.content else None

    # ---- committed states (the operator's view, not recorded) -------------------------------------

    def executors(self) -> list[dict]:
        """Every executor: ``{executor, type, state, executable}`` (``state`` decoded when it is a
        typed state, else ``None``)."""
        out = []
        for e in self._json(self.http.get("/v1/admin/executors"))["executors"]:
            s = state_of(e["data"])
            out.append({"executor": e["executor"], "type": s[0] if s else None, "state": s[1] if s else None,
                        "executable": e.get("executable")})
        return out

    def snapshot(self, prefix: int | None = None) -> dict:
        r = self.http.get("/v1/admin/snapshot", params={} if prefix is None else {"prefix": prefix})
        return self._json(r)

    def horizon(self) -> int:
        """The lowest restorable point: 0, or the horizon a forget moved."""
        r = self.http.get("/v1/admin/snapshot", params={"prefix": 0})
        if r.status_code == 422:
            details = (r.json().get("error") or {}).get("details") or r.json().get("details") or {}
            if "horizon" in details:
                return int(details["horizon"])
        self._json(r)
        return 0

    def restore(self, prefix: int, expected_generation: int) -> dict:
        """An Engine restore with ``expected_generation``, repeated until answered (api.md: safe to
        repeat with it)."""
        body = {"prefix": prefix, "expected_generation": expected_generation}
        for attempt in range(5):
            try:
                r = self.http.post("/v1/admin/restore", json=body)
            except httpx.TransportError:
                time.sleep(0.5 * (attempt + 1))
                continue
            if r.status_code == 409 and attempt > 0:  # our earlier attempt applied it
                return {"generation": expected_generation + 1, "repeated": True}
            return self._json(r)
        raise ToolError("restore: no answer")

    # ---- Worker credentials (E-10; proposals/package-switch.md §3) --------------------------------

    def credentials(self) -> dict:
        """``{unrestricted_token, quiesced, credentials: [{name, state, classes?, rights, …}]}``."""
        r = self.http.get("/v1/admin/worker-credentials")
        if r.status_code in (404, 405):
            raise NoCredentialApi("this Engine has no Worker credential API (E-10): per-version credentials, "
                                  "fencing and a quiesced boundary are not available")
        return self._json(r)

    def has_credentials(self) -> bool:
        try:
            self.credentials()
            return True
        except NoCredentialApi:
            return False

    def add_credential(self, name: str, token: str, classes: list[str] | None) -> dict:
        body = {"name": name, "token_sha256": sha256(token), **({"classes": classes} if classes is not None else {})}
        return self._json(self.http.post("/v1/admin/worker-credentials", json=body))

    def disable_credential(self, name: str) -> dict:
        return self._json(self.http.post(f"/v1/admin/worker-credentials/{name}/disable"))

    def disable_all(self) -> dict:
        """The recovery bootstrap after the store was replaced by a backup."""
        return self._json(self.http.post("/v1/admin/worker-credentials/disable-all"))


class AdminUser:
    """Keyed calls by the Admin User executor (exposed as ``admin``) through its named ends; the
    answer is read from its committed data. Needs the control Workers running."""

    def __init__(self, url: str, alias_token: str, prefix: str = "packages") -> None:
        self.url = url.rstrip("/")
        self.http = httpx.Client(base_url=self.url, timeout=30, headers={"Authorization": f"Bearer {alias_token}"})
        self.prefix = prefix

    def data(self) -> tuple[dict, int, int]:
        """Its state, the journal length and the generation."""
        r = self.http.get("/v1/external/admin/data")
        r.raise_for_status()
        body = r.json()
        s = state_of(body["data"])
        assert s is not None  # the Admin User is a standard executor: its data is a typed state
        why = lock.unreadable(*s)
        if why:  # another build's system: nothing is asked of it
            raise ToolError(lock.told(why))
        return s[1], body["journal_length"], body["generation"]

    def ends(self) -> dict:
        return self.data()[0]["ends"]

    def call(self, to: str, req: dict, timeout: float = 60.0, key: str | None = None) -> dict:
        """One keyed call through the end ``to``; its answer. A key is never sent twice."""
        key = key or f"{self.prefix}:{req['op']}:{os.urandom(6).hex()}"
        c = {"op": "call", "key": key, "to": to, "req": req}
        self.data()  # of a format this code reads, or nothing is sent
        r = self.http.post("/v1/external/admin/inputs", json={"input": base64.b64encode(json.dumps(c).encode()).decode()})
        r.raise_for_status()
        until = time.monotonic() + timeout
        while True:
            try:
                out = self.data()[0]["results"].get(key)
            except httpx.TransportError:
                out = None
            if out is not None:
                return out
            if time.monotonic() > until:
                raise ToolError(f"no answer to {req['op']} through {to} within {timeout:.0f} s "
                                "(are the control Workers running?)")
            time.sleep(0.2)
