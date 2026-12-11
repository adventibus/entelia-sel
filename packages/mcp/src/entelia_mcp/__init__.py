"""MCP (SEL15): an MCP server's tools as Tool operations."""

from __future__ import annotations

from entelia_sel import adapters as A
from entelia_sel import protocol as P
from entelia_sel.tool import ToolService, ToolState


class McpState(ToolState):
    command: list = []
    resource: str = "mcp"


class Mcp(ToolService):
    """An MCP server's tools as Tool operations (SEL15): ``list`` from ``tools/list``; ``invoke``
    maps one-to-one to ``tools/call`` with the secret a credential reference resolves to, as a
    deduplicated operation: the call's idempotency key travels in ``_meta``."""

    type = "std.mcp"
    State = McpState
    EFFECTS = {"list": "read", "invoke": "deduplicated"}

    def invoke(self, s: McpState, job: dict) -> dict:
        req = job["req"]
        if req["op"] == "list":
            [r] = A.mcp_session(s.command, [{"method": "tools/list", "params": {}}], None)
            return P.ok({"tools": [t["name"] for t in r.get("result", {}).get("tools", [])]})
        secret = A.vault_resolve(req.get("cred"), s.resource)
        if secret is None:
            return P.refused("bad_credential")
        [r] = A.mcp_session(s.command, [{"method": "tools/call", "params": {
            "name": req.get("operation"), "arguments": req.get("input", {}),
            "_meta": {"idempotencyKey": self.idempotency_key(job)}}}], secret)
        if "error" in r or r.get("result", {}).get("isError"):
            return P.refused("tool_error")
        return P.ok({"content": [c.get("text") for c in r["result"].get("content", [])]})
