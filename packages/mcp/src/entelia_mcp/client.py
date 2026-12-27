"""The MCP client over stdio (H_MCP, SEL15). The server process gets a minimal environment — the
server's own configured ``env`` and, for a call with a credential, ``MCP_TOKEN`` — never the
Worker's (which may hold other services' secrets). The session follows the protocol's lifecycle:
the ``initialize`` answer is read before anything else is sent.

**Persistent sessions.** A Worker keeps one server process per server and credential (the
credential is in its environment, so a process never serves another principal's call) and reuses
it across calls; it is ended after ``mcp_session_idle_s`` unused (default 300), when it closes or
fails, after a request whose response never came (``Uncertain``, backend.py: never reused), and
when the Worker exits.

**Nothing sent.** A server whose command cannot be started, or whose ``initialize`` fails, has been
sent nothing of a call: ``NotSent`` (backend.py), never ``Uncertain``.

**Requests from the server** (mcp.md §1, §II.5.1). The client offers no capabilities in ``initialize``. A request the
server sends during a session anyway (a message with a ``method`` and an ``id``) is answered at once, while the client
waits for its own response: ``ping`` with an empty result, any other with JSON-RPC error -32601. It is never left
unanswered, and never taken for the response it waits for."""

from __future__ import annotations

import atexit
import hashlib
import json
import queue
import subprocess
import threading
import time
from typing import Any

from entelia_std import decimals

from .backend import NotSent, Uncertain, next_request

PROTOCOL = "2025-06-18"
BASE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}


def answers(m: Any, id_: int) -> bool:
    """``m`` is the message that answers request ``id_`` (``1.0`` is ``1``): a response, never the server's own request."""
    v = m.get("id") if isinstance(m, dict) and "method" not in m else None
    return (decimals.normal(v) if decimals.is_number(v) else v) == id_


def from_server(m: Any) -> dict | None:
    """The answer to a request the server sent (``ping``: an empty result; anything else: -32601), or ``None`` if ``m``
    is no request of the server (a response, or a notification, which needs none)."""
    if not isinstance(m, dict) or not isinstance(m.get("method"), str) or "id" not in m:
        return None
    if m["method"] == "ping":
        return {"jsonrpc": "2.0", "id": m["id"], "result": {}}
    return {"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": f"method not found: {m['method'][:100]}"}}


class _Process:
    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc, self.next_id, self.used, self.lock = proc, 1, time.monotonic(), threading.Lock()

    def end(self) -> None:
        self.proc.kill()
        self.proc.wait()


def _lines(proc: subprocess.Popen) -> queue.Queue:
    """The server's output, line by line, read by a thread of its own (F.3 audit). The caller
    waits on the queue with its deadline: a line already in a read buffer is never missed (as with
    ``select`` on the pipe under a buffered reader), a partial line never blocks past the deadline,
    and pipes need no ``select`` (Windows has it only for sockets). The queue is bounded: a
    server that floods its output waits for its reader. ``""`` marks the end."""
    got = getattr(proc, "entelia_lines", None)
    if got is None:
        got = queue.Queue(maxsize=1024)

        out = proc.stdout
        assert out is not None  # opened with stdout=PIPE

        def read() -> None:
            for line in iter(out.readline, ""):
                got.put(line)
            got.put("")
        setattr(proc, "entelia_lines", got)  # kept on the process itself, read back with getattr above
        threading.Thread(target=read, daemon=True).start()
    return got


_POOL: dict[tuple[str, str], _Process] = {}
_POOL_LOCK = threading.Lock()


def _end_all() -> None:
    with _POOL_LOCK:
        procs = list(_POOL.values())
        _POOL.clear()
    for p in procs:
        p.end()


atexit.register(_end_all)


class StdioClient:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.servers = dict(cfg.get("mcp_servers") or {})
        self.timeout_s = float(cfg.get("mcp_timeout_s", 30))
        self.idle_s = float(cfg.get("mcp_session_idle_s", 300))

    def _open(self, conf: dict, secret: str | None, deadline: float) -> _Process:
        """A started and initialized server; ``NotSent`` if it could not be: nothing of a call reached it."""
        env = {**BASE_ENV, **(conf.get("env") or {}), **({"MCP_TOKEN": secret} if secret else {})}
        try:
            proc = subprocess.Popen(conf["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, env=env)
        except (OSError, ValueError, TypeError, KeyError) as e:
            raise NotSent(f"the server could not be started: {type(e).__name__}") from None
        init = self._call(proc, 0, "initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                                  "clientInfo": {"name": "entelia-mcp", "version": "0"}}, deadline)
        if "result" not in init:
            proc.kill()
            proc.wait()
            raise NotSent(f"initialize: {str((init.get('error') or {}).get('message'))[:200]}")
        self._send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        return _Process(proc)

    def _expire(self) -> None:
        now = time.monotonic()
        with _POOL_LOCK:
            idle = [(k, p) for k, p in _POOL.items()
                    if (now - p.used > self.idle_s or p.proc.poll() is not None) and not p.lock.locked()]
            for k, _ in idle:
                del _POOL[k]
        for _, p in idle:
            p.end()

    def session(self, server: str, requests: list[dict], secret: str | None) -> list[dict]:
        conf = self.servers.get(server)
        if not conf:
            return [{"error": {"message": f"no MCP server {server!r}"}} for _ in requests]
        self._expire()
        key = (server, hashlib.sha256((secret or "").encode()).hexdigest())
        deadline = time.monotonic() + self.timeout_s
        with _POOL_LOCK:
            p = _POOL.get(key)
            if p is not None and not p.lock.acquire(blocking=False):
                p = None  # in use by another call: this one opens its own, not pooled
                pooled = False
            else:
                pooled = True
        if p is None:
            p = self._open(conf, secret, deadline)
            p.lock.acquire()
            if pooled:
                with _POOL_LOCK:
                    _POOL.setdefault(key, p)
                    pooled = _POOL[key] is p
        try:
            out: list[dict] = []
            for each in requests:
                r = next_request(each, out)
                if r is None:
                    break
                m = self._call(p.proc, p.next_id, r["method"], r.get("params", {}), deadline)
                p.next_id += 1
                if m.get("error", {}).get("message") == "the server closed" and not m["error"].get("lost") \
                        and not out:  # it ended between calls, before this was sent: open it again
                    opened = self._open(conf, secret, deadline)
                    p.proc, p.next_id = opened.proc, 1
                    m = self._call(p.proc, p.next_id, r["method"], r.get("params", {}), deadline)
                    p.next_id += 1
                elif m.get("error", {}).get("message") == "the server closed" and not m["error"].get("lost"):
                    raise NotSent(f"{r['method']}: the server closed before it was sent")
                if m.get("error", {}).get("lost"):  # sent, never answered: it may have run
                    raise Uncertain(f"{r['method']}: {m['error']['message']}", r["method"])
                out.append(m)
            return out
        except (Uncertain, NotSent):  # its state is unknown, or it is gone: never reused
            pooled = False
            with _POOL_LOCK:
                if _POOL.get(key) is p:
                    del _POOL[key]
            raise
        finally:
            p.used = time.monotonic()
            p.lock.release()
            if not pooled:
                p.end()

    @staticmethod
    def _send(proc: subprocess.Popen, message: dict) -> None:
        assert proc.stdin is not None  # opened with stdin=PIPE
        proc.stdin.write(decimals.dumps(message) + "\n")
        proc.stdin.flush()

    def _call(self, proc: subprocess.Popen, id_: int, method: str, params: dict, deadline: float) -> dict:
        try:
            self._send(proc, {"jsonrpc": "2.0", "id": id_, "method": method, "params": params})
        except OSError:
            return {"error": {"message": "the server closed"}}
        lines = _lines(proc)
        while (left := deadline - time.monotonic()) > 0:
            try:
                line = lines.get(timeout=left)
            except queue.Empty:
                break
            if not line:
                return {"error": {"message": "the server closed", "lost": True}}
            try:
                m = decimals.loads(line, constants=True)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            except ValueError as e:  # a message, but none we can read: perhaps the answer
                return {"error": {"message": f"an unreadable message: {e}", "lost": True}}
            if (reply := from_server(m)) is not None:     # the server's own request: answered, and waited on
                try:
                    self._send(proc, reply)
                except OSError:
                    pass                    # it has gone: its response, if any, is read or missed as any other
                continue
            if answers(m, id_):
                return m
        return {"error": {"message": "no response", "lost": True}}
