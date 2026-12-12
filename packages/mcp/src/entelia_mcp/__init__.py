"""MCP (SEL15): an MCP server's tools as Tool operations. The state names the ``server``; the Worker
binds the client and how the server is reached (``backend.McpClient``)."""

from __future__ import annotations

from entelia_std import credentials
from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std.tool import CLASSES, CONFIGURED, ToolService, ToolState

from .backend import McpClient


class McpState(ToolState):
    server: str = ""  # the MCP server, reached as the Worker's configuration says
    resource: str = "mcp"
    # The server's effect class (SEL4), fixed at initialization: nonrepeatable unless the definition
    # names a weaker one for a server known to honour it (deduplicated: it honours
    # ``_meta.idempotencyKey``; idempotent or read: its tools are safe to repeat). H_F_T is the
    # server's: the class is the configuration's claim about it, not checked here.
    effect: str = "nonrepeatable"


class Mcp(ToolService):
    """An MCP server's tools as Tool operations (SEL15): ``list`` from ``tools/list``; ``invoke``
    maps one-to-one to ``tools/call`` with the secret a credential reference resolves to, under the
    server's configured effect class (``effect``); the call's idempotency key travels in ``_meta``
    whatever the class."""

    type = "std.mcp"
    State = McpState
    EFFECT = CONFIGURED  # the server's class, from the state; listing takes the same class
    OPS = {"list": "invoke", "invoke": "invoke"}
    PARAM_SCHEMAS = {"effect": {"type": "string", "enum": list(CLASSES)}}  # fixed: no rule writes it

    def invoke(self, s: McpState, job: dict) -> dict:
        req = job["req"]
        client: McpClient = runtime.backend("mcp", "entelia_mcp.client:StdioClient")
        if req["op"] == "list":  # each tool with its description and schemas (SEL15)
            [r] = client.session(s.server, [{"method": "tools/list", "params": {}}], None)
            if "error" in r:
                return P.refused("server_error")
            return P.ok({"tools": [{"name": t.get("name"), "description": t.get("description", ""),
                                    "input_schema": t.get("inputSchema", {"type": "object"}),
                                    **({"output_schema": t["outputSchema"]} if "outputSchema" in t else {})}
                                   for t in r.get("result", {}).get("tools", [])]})
        secret = credentials.resolve(req.get("cred"), s.resource)
        if secret is None:
            return P.refused("bad_credential")
        [r] = client.session(s.server, [{"method": "tools/call", "params": {
            "name": req.get("operation"), "arguments": req.get("input", {}),
            "_meta": {"idempotencyKey": self.idempotency_key(job)}}}], secret)
        if "error" in r or r.get("result", {}).get("isError"):
            return P.refused("tool_error")
        return P.ok({"content": [c.get("text") for c in r["result"].get("content", [])]})
