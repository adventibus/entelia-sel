"""The MCP client over Streamable HTTP (MCP 2025-06-18; production.md C4).

**Persistent sessions.** A Worker keeps one MCP session per server URL and credential (a
session opened with one principal's token never carries another's call), and reuses it across
calls:

1. **Opening.** ``initialize``; its ``Mcp-Session-Id``, if the server gives one, goes on every later
   request, with ``MCP-Protocol-Version``; then ``notifications/initialized``.
2. **The requests**, each a POST with an id unique in the session. The response is a JSON body
   or an SSE stream, and the response with the request's id is taken from either.
3. **A 404 for the session id** means the server has ended the session and did not process the
   request (MCP lifecycle): the session is opened again and the request sent once more.
4. **Closing**, with a ``DELETE``: after ``mcp_session_idle_s`` unused (default 300), after a
   request whose outcome is unknown, and when the Worker exits.

The session is the Worker's, never committed: a replacement Worker opens its own. Each call
still carries its idempotency key.

**Credentials.** A credential goes as ``Authorization: Bearer``. It is never logged; the pool is
keyed by its digest.

**Failures:**

- the connection fails before a request is sent, or the session cannot be opened (``initialize``
  fails): ``NotSent`` (nothing ran);
- it fails after sending (dropped, timed out, a malformed or missing response): ``Uncertain``;
- 401 or 403, at ``initialize`` or at a request: an ``unauthorized`` error, with the server's
  ``WWW-Authenticate`` kept for OAuth discovery.

**Requests from the server.** A response stream is read as it comes: a request the server sends in it (a ``ping``, a
``sampling/createMessage``) is answered at once with a POST of its own (``client.from_server``: ``ping`` an empty
result, anything else -32601), and the client goes on reading for its own response.
"""

from __future__ import annotations

import atexit
import hashlib
import itertools
import threading
import time
from typing import Any

import httpx

from entelia_std import decimals

from .backend import NotSent, Uncertain, next_request
from .client import PROTOCOL, answers, from_server


def _sse_messages(text: str) -> list[dict]:
    out, data = [], []
    for line in text.splitlines() + [""]:
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
        elif line == "" and data:
            try:
                out.append(decimals.loads("\n".join(data), constants=True))
            except ValueError:
                pass
            data = []
    return out


def _answer(r: httpx.Response, id_: int) -> dict | None:
    kind = r.headers.get("content-type", "")
    try:
        messages = _sse_messages(r.text) if kind.startswith("text/event-stream") else [decimals.loads(r.content, constants=True)]
    except ValueError:
        return None
    return next((m for m in messages if answers(m, id_)), None)


def refused_at_opening(failed: dict) -> dict:
    """An ``initialize`` that failed: the server's refusal of the credential is its answer; anything else means that
    nothing of the request was sent (``NotSent``)."""
    if (failed.get("error") or {}).get("message") == "unauthorized":
        return failed
    raise NotSent(f"initialize: {str((failed.get('error') or {}).get('message'))[:200]}")


class _Session:
    """One open MCP session: its HTTP connection, headers and next request id."""

    def __init__(self, url: str, timeout_s: float, secret: str | None) -> None:
        self.url = url
        self.http = httpx.Client(timeout=timeout_s, follow_redirects=False)
        self.headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                        **({"Authorization": f"Bearer {secret}"} if secret else {})}
        self.next_id = 1
        self.used = time.monotonic()
        self.lock = threading.Lock()
        self.open = self.closed = False

    def post(self, message: dict, sent_matters: bool) -> tuple[httpx.Response | None, dict | None]:
        try:
            r = self.http.post(self.url, content=decimals.dumps(message).encode(), headers=self.headers)
        except httpx.ConnectError as e:  # nothing reached the server
            raise NotSent(f"cannot connect: {type(e).__name__}") from None
        except httpx.HTTPError as e:
            if sent_matters:
                raise Uncertain(f"{message.get('method')}: {type(e).__name__}", message.get("method")) from None
            return None, {"error": {"message": type(e).__name__}}
        if r.status_code in (401, 403):
            return r, {"error": {"message": "unauthorized", "status": r.status_code,
                                 "www_authenticate": r.headers.get("www-authenticate", "")}}
        return r, None

    def initialize(self) -> dict | None:
        """None once open; else the error every request is answered with."""
        self.headers.pop("Mcp-Session-Id", None)
        self.headers.pop("MCP-Protocol-Version", None)
        init = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
                "params": {"protocolVersion": PROTOCOL, "capabilities": {},
                           "clientInfo": {"name": "entelia-mcp", "version": "0"}}}
        r, err = self.post(init, sent_matters=False)
        if err is not None:
            return err
        assert r is not None  # post has a response whenever it has no error
        answer = _answer(r, 0) if r.status_code < 400 else None
        if answer is None or "result" not in answer:
            return answer or {"error": {"message": f"initialize: HTTP {r.status_code}"}}
        if sid := r.headers.get("mcp-session-id"):
            self.headers["Mcp-Session-Id"] = sid
        self.headers["MCP-Protocol-Version"] = answer["result"].get("protocolVersion", PROTOCOL)
        self.post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sent_matters=False)
        self.open, self.next_id = True, 1
        return None

    def request(self, req: dict) -> dict:
        for attempt in (0, 1):
            id_ = self.next_id
            self.next_id += 1
            msg = {"jsonrpc": "2.0", "id": id_, "method": req["method"], "params": req.get("params", {})}
            status, m = self.exchange(msg)
            if status == 404 and "Mcp-Session-Id" in self.headers and not attempt:
                # the server ended the session; it did not process the request: open it again
                self.open = False
                if (failed := self.initialize()) is not None:
                    return refused_at_opening(failed)
                continue
            if m is None:  # sent, and no response we can read: it may have run
                raise Uncertain(f"{req['method']}: HTTP {status}, no response", req["method"])
            return m
        raise AssertionError("unreachable")

    def exchange(self, msg: dict) -> tuple[int, dict | None]:
        """Posts a request and reads its response, from a JSON body or an SSE stream as the stream comes, answering
        each request the server sends in it meanwhile. ``(status, response)``: an ``unauthorized`` error for 401/403;
        ``None`` for no response that can be read (a status ≥ 500 included). ``NotSent`` if the connection failed
        before sending; ``Uncertain`` if it failed after."""
        try:
            with self.http.stream("POST", self.url, content=decimals.dumps(msg).encode(), headers=self.headers) as r:
                if r.status_code in (401, 403):
                    return r.status_code, {"error": {"message": "unauthorized", "status": r.status_code,
                                                     "www_authenticate": r.headers.get("www-authenticate", "")}}
                if r.status_code >= 500 or r.status_code == 404:
                    return r.status_code, None
                if not r.headers.get("content-type", "").startswith("text/event-stream"):
                    r.read()
                    return r.status_code, _answer(r, msg["id"])
                data: list[str] = []
                for line in itertools.chain(r.iter_lines(), [""]):     # as it comes; a last event with no blank line too
                    if line.startswith("data:"):
                        data.append(line[5:].lstrip(" "))
                        continue
                    if line or not data:
                        continue
                    try:
                        m = decimals.loads("\n".join(data), constants=True)
                    except ValueError:
                        m = None
                    data = []
                    if (reply := from_server(m)) is not None:
                        self.post(reply, sent_matters=False)        # answered at once; its own outcome changes nothing
                    elif answers(m, msg["id"]):
                        return r.status_code, m
                return r.status_code, None
        except httpx.ConnectError as e:  # nothing reached the server
            raise NotSent(f"cannot connect: {type(e).__name__}") from None
        except httpx.HTTPError as e:
            raise Uncertain(f"{msg.get('method')}: {type(e).__name__}", msg.get("method")) from None

    def close(self) -> None:
        if self.open and "Mcp-Session-Id" in self.headers:
            try:
                self.http.delete(self.url, headers=self.headers)
            except httpx.HTTPError:
                pass
        self.open, self.closed = False, True
        self.http.close()


_POOL: dict[tuple[str, str], _Session] = {}
_POOL_LOCK = threading.Lock()


def _close_all() -> None:
    with _POOL_LOCK:
        sessions = list(_POOL.values())
        _POOL.clear()
    for s in sessions:
        s.close()


atexit.register(_close_all)


class HttpClient:
    def __init__(self, cfg: dict[str, Any], conf: dict[str, Any]) -> None:
        self.url = conf["url"]
        self.timeout_s = float(cfg.get("mcp_timeout_s", 30))
        self.idle_s = float(cfg.get("mcp_session_idle_s", 300))

    def _expire(self) -> None:
        """Close the sessions unused for longer than the idle limit (none in use is waited for)."""
        now = time.monotonic()
        with _POOL_LOCK:
            idle = [(k, s) for k, s in _POOL.items() if now - s.used > self.idle_s and not s.lock.locked()]
            for k, _ in idle:
                del _POOL[k]
        for _, s in idle:
            s.close()

    def session(self, server: str, requests: list[dict], secret: str | None) -> list[dict]:
        self._expire()
        key = (self.url, hashlib.sha256((secret or "").encode()).hexdigest())
        while (answers := self._in_session(key, requests, secret)) is None:
            pass  # closed while we waited for it: nothing was sent, and the next one is new
        return answers

    def _in_session(self, key: tuple[str, str], requests: list[dict], secret: str | None) -> list[dict] | None:
        with _POOL_LOCK:
            s = _POOL.get(key)
            if s is None:
                s = _POOL[key] = _Session(self.url, self.timeout_s, secret)
            s.used = time.monotonic()  # taken: never idle to _expire before its lock is held (F.3 audit)
        with s.lock:
            if s.closed:
                return None
            s.used = time.monotonic()
            if not s.open and (failed := s.initialize()) is not None:
                return [refused_at_opening(failed) for _ in requests[:1]]
            try:
                out: list[dict] = []
                for each in requests:
                    req = next_request(each, out)
                    if req is None:
                        break
                    out.append(s.request(req))
                return out
            except Uncertain:  # the session's state is unknown too: never reused
                with _POOL_LOCK:
                    if _POOL.get(key) is s:
                        del _POOL[key]
                s.close()
                raise
            finally:
                s.used = time.monotonic()
