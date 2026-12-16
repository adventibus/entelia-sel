"""An MCP server over Streamable HTTP for the tests (production.md C4): the official SDK's
``MCPServer`` with one tool, ``word_stats``, behind a small gate in front of it:

- a ``tools/call`` must carry ``Authorization: Bearer <the "mcp" secret of the secrets file>``,
  else 401 with a ``WWW-Authenticate`` header;
- every call is logged with its idempotency key to ``mcp.log`` beside the secrets file;
- while the file ``mcp-hold`` is beside the secrets file, a call that has arrived (listed in
  ``mcp-started.log``) goes on and completes only once the file is gone, its client there or not;
- ``--drop-after-call`` closes the connection after a ``tools/call`` has run, before answering, to
  exercise an uncertain call;
- ``--oauth`` makes it an OAuth-protected resource with its own authorization server (RFC 9728,
  8414, 7591, PKCE S256, refresh rotation). ``/authorize`` consents at once: the test plays the user
  by following the URL. Then a ``tools/call`` needs an access token it issued and that has not
  expired (``--expires <s>``), and the static secret no longer counts. Every code and token it
  issues is listed in ``oauth-issued.json`` beside the secrets file, for the tests' secret scan.

Usage: ``mcp_http_server.py <secrets.json> <port> [--json] [--drop-after-call] [--oauth [--expires s]]``.
"""

import asyncio
import base64
import hashlib
import json
import os
import secrets
import sys
import time
from urllib.parse import parse_qs, urlencode

import uvicorn
from mcp.server.mcpserver import MCPServer

SECRETS, PORT = sys.argv[1], int(sys.argv[2])
JSON_RESPONSE, DROP, OAUTH = "--json" in sys.argv, "--drop-after-call" in sys.argv, "--oauth" in sys.argv
EXPIRES = int(sys.argv[sys.argv.index("--expires") + 1]) if "--expires" in sys.argv else 3600
ORIGIN = f"http://127.0.0.1:{PORT}"
ISSUED = os.path.join(os.path.dirname(SECRETS), "oauth-issued.json")
clients = {"entelia-test": None}  # client_id -> secret (None: public, PKCE)
codes: dict = {}  # code -> {client_id, redirect_uri, challenge, resource}
access: dict = {}  # token -> expiry
refresh: dict = {}  # token -> client_id
issued: list = []


def remember(value: str) -> str:
    issued.append(value)
    with open(ISSUED, "w") as f:
        json.dump(issued, f)
    return value


async def respond(send, status, body, headers=()):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), *headers]})
    await send({"type": "http.response.body", "body": raw})


async def oauth_route(scope, body, send) -> bool:
    path, method = scope["path"], scope["method"]
    q = {k: v[0] for k, v in parse_qs(scope.get("query_string", b"").decode()).items()}
    if path.startswith("/.well-known/oauth-protected-resource"):
        await respond(send, 200, {"resource": f"{ORIGIN}/mcp", "authorization_servers": [ORIGIN]})
    elif path == "/.well-known/oauth-authorization-server":
        await respond(send, 200, {"issuer": ORIGIN, "authorization_endpoint": f"{ORIGIN}/authorize",
                                  "token_endpoint": f"{ORIGIN}/token", "registration_endpoint": f"{ORIGIN}/register",
                                  "code_challenge_methods_supported": ["S256"],
                                  "grant_types_supported": ["authorization_code", "refresh_token"]})
    elif path == "/authorize" and method == "GET":
        if q.get("client_id") not in clients or q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
            await respond(send, 400, {"error": "invalid_request"})
        else:
            code = remember(secrets.token_urlsafe(16))
            codes[code] = {"client_id": q["client_id"], "redirect_uri": q["redirect_uri"],
                           "challenge": q["code_challenge"], "resource": q.get("resource")}
            location = q["redirect_uri"] + "?" + urlencode({"code": code, "state": q.get("state", "")})
            await respond(send, 302, b"", [(b"location", location.encode())])
    elif path == "/token" and method == "POST":
        f = {k: v[0] for k, v in parse_qs(body.decode()).items()}
        if f.get("grant_type") == "authorization_code":
            c = codes.pop(f.get("code", ""), None)
            verifier = f.get("code_verifier", "")
            if verifier:
                remember(verifier)  # the client's PKCE secret: listed so the tests can scan for it too
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if c is None or c["client_id"] != f.get("client_id") or c["redirect_uri"] != f.get("redirect_uri") \
                    or c["challenge"] != challenge:
                return await respond(send, 400, {"error": "invalid_grant"}) or True
        elif f.get("grant_type") == "refresh_token":
            if refresh.pop(f.get("refresh_token", ""), None) != f.get("client_id"):
                return await respond(send, 400, {"error": "invalid_grant"}) or True
        else:
            return await respond(send, 400, {"error": "unsupported_grant_type"}) or True
        at, rt = remember(secrets.token_urlsafe(24)), remember(secrets.token_urlsafe(24))
        access[at], refresh[rt] = time.time() + EXPIRES, f.get("client_id")
        await respond(send, 200, {"access_token": at, "token_type": "Bearer", "expires_in": EXPIRES, "refresh_token": rt})
    elif path == "/register" and method == "POST":
        cid = "dyn-" + secrets.token_hex(4)
        clients[cid] = None
        await respond(send, 201, {"client_id": cid, "redirect_uris": json.loads(body or b"{}").get("redirect_uris", [])})
    elif path == "/admin/revoke" and method == "POST":
        access.clear()
        refresh.clear()
        await respond(send, 200, {"revoked": True})
    else:
        return False
    return True
EXPECTED = json.load(open(SECRETS))["mcp"]
LOG = os.path.join(os.path.dirname(SECRETS), "mcp.log")

server = MCPServer("test-mcp-http")


@server.tool()
def word_stats(text: str) -> str:
    """Counts the words of a text."""
    return f"words: {len(text.split())}"


inner = server.streamable_http_app(json_response=JSON_RESPONSE)


async def app(scope, receive, send):
    if scope["type"] != "http" or (scope["method"] != "POST" and not OAUTH):
        return await inner(scope, receive, send)
    body, more = b"", True
    while more:
        m = await receive()
        body += m.get("body", b"")
        more = m.get("more_body", False)
    if OAUTH and not scope["path"].startswith("/mcp") and await oauth_route(scope, body, send):
        return
    if scope["method"] != "POST":
        sent0 = False

        async def again():
            nonlocal sent0
            if sent0:
                return await receive()
            sent0 = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await inner(scope, again, send)
    try:
        msg = json.loads(body)
    except ValueError:
        msg = {}
    headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
    if isinstance(msg, dict) and msg.get("method") == "tools/call":
        bearer = headers.get("authorization", "")[7:]
        valid = access.get(bearer, 0) > time.time() if OAUTH else bearer == EXPECTED
        if not valid:
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"www-authenticate", f'Bearer resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp"'.encode()),
                                    (b"content-type", b"application/json")]})
            return await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
        line = json.dumps({"tool": msg["params"]["name"], "transport": "http", "session": headers.get("mcp-session-id"),
                           "key": msg["params"].get("_meta", {}).get("idempotencyKey")}) + "\n"
        if DROP:
            with open(LOG, "a") as f:
                f.write(line)
            raise ConnectionResetError("dropped after the call ran")
        with open(os.path.join(os.path.dirname(SECRETS), "mcp-started.log"), "a") as f:
            f.write(line)
        while os.path.exists(os.path.join(os.path.dirname(SECRETS), "mcp-hold")):
            await asyncio.sleep(0.05)
        inner_send = send

        async def send(event):  # logged when the MCP server took the call (a 404 session: not run)
            if event["type"] == "http.response.start" and event["status"] == 200:
                with open(LOG, "a") as f:
                    f.write(line)
            await inner_send(event)

    sent = False

    async def replay():
        nonlocal sent
        if sent:
            return await receive()  # the client's own disconnect, when it comes
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}
    return await inner(scope, replay, send)


uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
