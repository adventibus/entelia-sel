"""The MCP client over stdio (H_MCP, SEL15). The server process gets a minimal environment — the
server's own configured ``env`` and, for a call with a credential, ``MCP_TOKEN`` — never the
Worker's (which may hold other services' secrets). The session follows the protocol's lifecycle:
the ``initialize`` answer is read before anything else is sent. One process per session. A
request sent whose response never comes raises ``Uncertain`` (backend.py)."""

from __future__ import annotations

import json
import selectors
import subprocess
import time
from typing import Any

from .backend import Uncertain

PROTOCOL = "2025-06-18"
BASE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}


class StdioClient:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.servers = dict(cfg.get("mcp_servers") or {})
        self.timeout_s = float(cfg.get("mcp_timeout_s", 30))

    def session(self, server: str, requests: list[dict], secret: str | None) -> list[dict]:
        conf = self.servers.get(server)
        if not conf:
            return [{"error": {"message": f"no MCP server {server!r}"}} for _ in requests]
        env = {**BASE_ENV, **(conf.get("env") or {}), **({"MCP_TOKEN": secret} if secret else {})}
        proc = subprocess.Popen(conf["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, env=env)
        deadline = time.monotonic() + self.timeout_s
        try:
            init = self._call(proc, 0, "initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                                      "clientInfo": {"name": "entelia-mcp", "version": "0"}},
                              deadline)
            if "result" not in init:
                return [init for _ in requests]
            self._send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            out = []
            for i, r in enumerate(requests):
                m = self._call(proc, i + 1, r["method"], r.get("params", {}), deadline)
                if m.get("error", {}).get("lost"):  # sent, never answered: it may have run
                    raise Uncertain(f"{r['method']}: {m['error']['message']}")
                out.append(m)
            return out
        finally:
            proc.kill()
            proc.wait()

    @staticmethod
    def _send(proc: subprocess.Popen, message: dict) -> None:
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def _call(self, proc: subprocess.Popen, id_: int, method: str, params: dict, deadline: float) -> dict:
        try:
            self._send(proc, {"jsonrpc": "2.0", "id": id_, "method": method, "params": params})
        except OSError:
            return {"error": {"message": "the server closed"}}
        sel = selectors.DefaultSelector()
        sel.register(proc.stdout, selectors.EVENT_READ)
        while (left := deadline - time.monotonic()) > 0:
            if not sel.select(left):
                break
            line = proc.stdout.readline()
            if not line:
                return {"error": {"message": "the server closed", "lost": True}}
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if isinstance(m, dict) and m.get("id") == id_:
                return m
        return {"error": {"message": "no response", "lost": True}}
