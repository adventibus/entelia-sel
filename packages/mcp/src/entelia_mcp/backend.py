"""What the MCP service needs from an MCP client (H_MCP, SEL15). An MCP service's state names its
``server``; the Worker's configuration says how to reach it (``mcp_servers: {name: {command, env}}``)
and binds the client (``backends: {mcp: …}``)."""

from __future__ import annotations

from typing import Protocol


class McpClient(Protocol):
    def session(self, server: str, requests: list[dict], secret: str | None) -> list[dict]:
        """One session with ``server``: initialize, then each request; their JSON-RPC responses."""
        ...
