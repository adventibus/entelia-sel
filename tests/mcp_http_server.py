"""An MCP server over Streamable HTTP for the tests (production.md C4): the official SDK's
``MCPServer`` with one tool, ``word_stats``, behind a small gate in front of it:

- a ``tools/call`` must carry ``Authorization: Bearer <the "mcp" secret of the secrets file>``,
  else 401 with a ``WWW-Authenticate`` header;
- every call is logged with its idempotency key to ``mcp.log`` beside the secrets file;
- ``--drop-after-call`` closes the connection after a ``tools/call`` has run, before answering, to
  exercise an uncertain call.

Usage: ``mcp_http_server.py <secrets.json> <port> [--json] [--drop-after-call]``.
"""

import json
import os
import sys

import uvicorn
from mcp.server.mcpserver import MCPServer

SECRETS, PORT = sys.argv[1], int(sys.argv[2])
JSON_RESPONSE, DROP = "--json" in sys.argv, "--drop-after-call" in sys.argv
EXPECTED = json.load(open(SECRETS))["mcp"]
LOG = os.path.join(os.path.dirname(SECRETS), "mcp.log")

server = MCPServer("test-mcp-http")


@server.tool()
def word_stats(text: str) -> str:
    """Counts the words of a text."""
    return f"words: {len(text.split())}"


inner = server.streamable_http_app(json_response=JSON_RESPONSE)


async def app(scope, receive, send):
    if scope["type"] != "http" or scope["method"] != "POST":
        return await inner(scope, receive, send)
    body, more = b"", True
    while more:
        m = await receive()
        body += m.get("body", b"")
        more = m.get("more_body", False)
    try:
        msg = json.loads(body)
    except ValueError:
        msg = {}
    headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
    if isinstance(msg, dict) and msg.get("method") == "tools/call":
        if headers.get("authorization") != f"Bearer {EXPECTED}":
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"www-authenticate", b'Bearer resource_metadata="http://127.0.0.1/.well-known/oauth-protected-resource"'),
                                    (b"content-type", b"application/json")]})
            return await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
        with open(LOG, "a") as f:
            f.write(json.dumps({"tool": msg["params"]["name"], "transport": "http",
                                "key": msg["params"].get("_meta", {}).get("idempotencyKey")}) + "\n")
        if DROP:
            raise ConnectionResetError("dropped after the call ran")

    sent = False

    async def replay():
        nonlocal sent
        if sent:
            return await receive()  # the client's own disconnect, when it comes
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}
    return await inner(scope, replay, send)


uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
