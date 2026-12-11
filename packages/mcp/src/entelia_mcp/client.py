"""The MCP client over stdio (H_MCP, SEL15)."""

from __future__ import annotations

import json
import os
import subprocess


def session(command: list[str], requests: list[dict], secret: str | None) -> list[dict]:
    """One stdio session: ``initialize``, then the requests in order; the responses to them. The
    secret reaches the server through its environment only."""
    env = {**os.environ, **({"MCP_TOKEN": secret} if secret else {})}
    msgs = [
        {"jsonrpc": "2.0", "id": 0, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "entelia-sel", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        *({"jsonrpc": "2.0", "id": i + 1, **r} for i, r in enumerate(requests)),
    ]
    stdin = "".join(json.dumps(m) + "\n" for m in msgs)
    out = subprocess.run(command, input=stdin, capture_output=True, text=True, env=env, timeout=30, check=False)
    responses = {}
    for line in out.stdout.splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if isinstance(m, dict) and "id" in m:
            responses[m["id"]] = m
    return [responses.get(i + 1, {"error": {"message": "no response"}}) for i in range(len(requests))]
