"""The MCP client over Streamable HTTP (MCP 2025-06-18; production.md C4).

One session per ``session()`` call:

1. **``initialize``.** Its ``Mcp-Session-Id``, if the server gives one, goes on every later
   request, with ``MCP-Protocol-Version``.
2. **``notifications/initialized``.**
3. **The requests**, each a POST. The response is a JSON body or an SSE stream, and the response
   with the request's id is taken from either.
4. **``DELETE``**, to end the session.

**Credentials.** A credential goes as ``Authorization: Bearer``. It is never logged.

**Failures:**

- the connection fails before a request is sent: an error answer (nothing ran);
- it fails after sending (dropped, timed out, a malformed or missing response): ``Uncertain``;
- 401 or 403: an ``unauthorized`` error, with the server's ``WWW-Authenticate`` kept for OAuth
  discovery.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from .backend import Uncertain
from .client import PROTOCOL


def _sse_messages(text: str) -> list[dict]:
    out, data = [], []
    for line in text.splitlines() + [""]:
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
        elif line == "" and data:
            try:
                out.append(json.loads("\n".join(data)))
            except ValueError:
                pass
            data = []
    return out


class HttpClient:
    def __init__(self, cfg: dict[str, Any], conf: dict[str, Any]) -> None:
        self.url = conf["url"]
        self.timeout_s = float(cfg.get("mcp_timeout_s", 30))

    def _post(self, http: httpx.Client, headers: dict, message: dict, sent_matters: bool) -> tuple[httpx.Response | None, dict | None]:
        try:
            r = http.post(self.url, json=message, headers=headers)
        except httpx.ConnectError as e:  # nothing reached the server
            return None, {"error": {"message": f"cannot connect: {type(e).__name__}"}}
        except httpx.HTTPError as e:
            if sent_matters:
                raise Uncertain(f"{message.get('method')}: {type(e).__name__}") from None
            return None, {"error": {"message": type(e).__name__}}
        if r.status_code in (401, 403):
            return r, {"error": {"message": "unauthorized", "status": r.status_code,
                                 "www_authenticate": r.headers.get("www-authenticate", "")}}
        return r, None

    def _answer(self, r: httpx.Response, id_: int) -> dict | None:
        kind = r.headers.get("content-type", "")
        try:
            messages = _sse_messages(r.text) if kind.startswith("text/event-stream") else [r.json()]
        except ValueError:
            return None
        return next((m for m in messages if isinstance(m, dict) and m.get("id") == id_), None)

    def session(self, server: str, requests: list[dict], secret: str | None) -> list[dict]:
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                   **({"Authorization": f"Bearer {secret}"} if secret else {})}
        with httpx.Client(timeout=self.timeout_s, follow_redirects=False) as http:
            init = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
                    "params": {"protocolVersion": PROTOCOL, "capabilities": {},
                               "clientInfo": {"name": "entelia-mcp", "version": "0"}}}
            r, err = self._post(http, headers, init, sent_matters=False)
            if err is not None:
                return [err for _ in requests]
            answer = self._answer(r, 0) if r.status_code < 400 else None
            if answer is None or "result" not in answer:
                e = answer or {"error": {"message": f"initialize: HTTP {r.status_code}"}}
                return [e for _ in requests]
            if sid := r.headers.get("mcp-session-id"):
                headers["Mcp-Session-Id"] = sid
            headers["MCP-Protocol-Version"] = answer["result"].get("protocolVersion", PROTOCOL)
            self._post(http, headers, {"jsonrpc": "2.0", "method": "notifications/initialized"}, sent_matters=False)
            out = []
            try:
                for i, req in enumerate(requests, start=1):
                    msg = {"jsonrpc": "2.0", "id": i, "method": req["method"], "params": req.get("params", {})}
                    r, err = self._post(http, headers, msg, sent_matters=True)
                    if err is not None:
                        out.append(err)
                        continue
                    m = self._answer(r, i) if r.status_code < 500 else None
                    if m is None:  # sent, and no response we can read: it may have run
                        raise Uncertain(f"{req['method']}: HTTP {r.status_code}, no response")
                    out.append(m)
            finally:
                if "Mcp-Session-Id" in headers:
                    try:
                        http.delete(self.url, headers=headers)
                    except httpx.HTTPError:
                        pass
            return out
