"""The user-facing gateway (docs/spec/user-api.md §3): outside the model, it never commits, never
holds a right, never uses the Admin API. It authenticates users with its identity provider, mints
short-lived ingress assertions, submits inputs to the ``sessions`` alias and to each session's
User executor, and answers from ``U``'s committed data (K4 egress) only what is visible to the
authenticated user (SEL21.4).

Configuration (JSON): ``engine`` (server URL), ``alias_dir`` (the server's external token
directory), ``assertion_key_file``, and the identity provider: ``oidc`` (``oidc.py``: ID tokens of an
OpenID Connect issuer) or ``users_file`` (``{bearer token: principal}``: the local one); optionally ``policy`` (the same
``Allow`` as the Workers': a request the User executor would not admit is answered 403 at once
instead of staying unknown; ``U`` enforces it regardless).

Visible (SEL7.3 egress, SEL21.4): a session is visible to its principal and to the principals it
recorded a delegation for; a request's status and result to the principal and to the principal
who made it; prompts to the principal and to delegates whose scope covers ``respond``. A prompt is
named by its channel ι, never by a position.
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote

import httpx
from entelia_std import authz
from entelia_std.protocol import state_of

from .oidc import Oidc
from .session import prompt_id

KEY = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class Gateway:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.http = httpx.Client(base_url=cfg["engine"], timeout=30)
        self.alias_dir = Path(cfg["alias_dir"])
        self.identity = authz.LocalIdentity(cfg)  # the assertions it issues
        self.policy = authz.LocalPolicy(cfg)
        self.tokens: dict[str, str] = {}
        self.lock = threading.Lock()
        self.oidc = Oidc(cfg["oidc"]) if cfg.get("oidc") else None
        self.streams: dict[str, list[dict]] = {}  # session → its last deltas, in memory only (never stored)
        self.stream_seq: dict[str, int] = {}  # session → the next delta's sequence number (never reused)
        self.stream_known: dict[str, float] = {}  # session → when its existence was last read from the Engine
        self.stream_last: dict[str, float] = {}  # session → when its last delta came
        self.stream_swept = time.monotonic()
        self.stream_cv = threading.Condition()
        # finding #10: bounded requests (body size, how many at once)
        self.max_body = int(cfg.get("max_body_bytes", 1 << 20))
        self.slots = threading.BoundedSemaphore(int(cfg.get("max_concurrent_requests", 64)))

    # ---- identity ------------------------------------------------------------------------------

    def principal(self, bearer: str | None) -> str | None:
        """The configured identity provider's answer: OIDC (``oidc``) or the local users file."""
        if not bearer:
            return None
        if self.oidc is not None:
            return self.oidc.principal(bearer)
        users = json.loads(Path(self.cfg["users_file"]).read_text())
        return users.get(bearer)

    # ---- External API --------------------------------------------------------------------------

    def alias_token(self, alias: str) -> str:
        with self.lock:
            if alias not in self.tokens:
                token = secrets.token_hex(16)
                part = self.alias_dir / f".{alias}.part"
                fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # a bearer: owner-only
                with os.fdopen(fd, "w") as f:
                    f.write(token)
                part.replace(self.alias_dir / alias)
                self.tokens[alias] = token
            return self.tokens[alias]

    def forget_alias(self, alias: str) -> None:
        """The token of an alias the Engine does not know (no such session, or one gone) is
        dropped again: asking about made-up ids leaves nothing behind (F.3 audit)."""
        with self.lock:
            self.tokens.pop(alias, None)
            (self.alias_dir / alias).unlink(missing_ok=True)

    def submit(self, alias: str, body: dict) -> int:
        raw = base64.b64encode(json.dumps(body).encode()).decode()
        r = self.http.post(f"/v1/external/{alias}/inputs", json={"input": raw},
                           headers={"Authorization": f"Bearer {self.alias_token(alias)}"})
        return r.status_code

    def data(self, alias: str) -> tuple[dict, Any] | None:
        r = self.http.get(f"/v1/external/{alias}/data",
                          headers={"Authorization": f"Bearer {self.alias_token(alias)}"})
        # no executor bound to it (404), or it has ended (410: a session that ended itself once
        # every request was released): the token is not kept
        if r.status_code in (404, 410) and alias != "sessions":
            self.forget_alias(alias)
        if r.status_code != 200:
            return None
        body = r.json()
        decoded = state_of(body["data"])
        return ({"generation": body["generation"], "journal_length": body["journal_length"]},
                decoded if decoded else None)

    def allowed(self, principal: str, op: str) -> bool:
        """``Allow(principal, session:<op>)`` from the gateway's policy: the same backend and the same
        deny-by-default as the executors (``entelia_std.authz``)."""
        return self.policy.allow(principal, f"session:{op}")

    @staticmethod
    def delegated(x: dict, principal: str, op: str | None = None) -> bool:
        return any(u == principal and (op is None or op in scope) for u, scope in x.get("delegations", []))

    def session_state(self, sid: str, principal: str) -> tuple[dict, dict] | None:
        """``U``'s state if the session is visible to the principal, else ``None``."""
        alias = f"session.{sid}"
        if not re.fullmatch(r"[a-z0-9]{8,32}", sid):
            return None
        got = self.data(alias)  # an unbound alias answers 404: nothing
        if got is None or got[1] is None:
            return None
        meta, (t, x) = got
        # the alias is trusted only for the User executor of this session (user-api.md §2.2)
        if t != "std.session" or not isinstance(x, dict) or x.get("session") != sid or x.get("alias") != alias:
            return None
        if x.get("principal") != principal and not self.delegated(x, principal):
            return None
        return meta, x

    # ---- operations (user-api.md §3) ---------------------------------------------------------------

    def create_session(self, principal: str) -> tuple[int, dict]:
        if not self.policy.allow(principal, "createSession"):  # the Provider refuses it regardless
            return 403, {"error": "forbidden"}
        sid = secrets.token_hex(8)
        assertion = self.identity.mint(principal, "sessions", session=sid)
        status = self.submit("sessions", {"op": "createSession", "session": sid, "assertion": assertion})
        return (202, {"session": sid}) if status in (200, 201, 202) else (502, {"error": "submit_failed"})

    def get_session(self, principal: str, sid: str) -> tuple[int, dict]:
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        ended = bool(got[1].get("ending"))  # its end admitted: it takes no new work (kept to answer it)
        return 200, {"ready": not ended, "ended": ended, **got[0]}

    def post_request(self, principal: str, sid: str, body: dict) -> tuple[int, dict]:
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        if body.get("op") == "release":  # I0′: the principal's; U checks it again and records nothing
            if principal != got[1]["principal"]:
                return 403, {"error": "forbidden"}
            below = body.get("below")
            if not isinstance(below, int) or isinstance(below, bool) or below < 0:
                return 400, {"error": "bad_request"}
            assertion = self.identity.mint(principal, f"session.{sid}")
            status = self.submit(f"session.{sid}", {"op": "release", "below": below, "assertion": assertion})
            return (202, {"below": below}) if status in (200, 201, 202) else (502, {"error": "submit_failed"})
        seq = body.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool) and seq < got[1].get("watermark", 0):
            return 409, {"error": "released"}  # never sent again (U ignores it too)
        key = body.get("key")
        if not isinstance(key, str) or not KEY.match(key):
            return 400, {"error": "bad_key"}
        if not self.allowed(principal, str(body.get("op"))):
            return 403, {"error": "forbidden"}
        if body.get("op") == "delegate" and isinstance(body.get("to"), str) \
                and not self.policy.allow(principal, "delegate-to:" + body["to"]):
            return 403, {"error": "forbidden"}  # U refuses it regardless
        alias = f"session.{sid}"
        assertion = self.identity.mint(principal, alias)
        status = self.submit(alias, {**{k: v for k, v in body.items() if k != "assertion"}, "assertion": assertion})
        return (202, {"key": key}) if status in (200, 201, 202) else (502, {"error": "submit_failed"})

    def get_request(self, principal: str, sid: str, key: str) -> tuple[int, dict]:
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        meta, x = got
        r = x["requests"].get(key)
        if principal != x["principal"] and (r is None or r.get("by") != principal
                                            or not self.allowed(principal, "task")):
            return 200, {"status": "unknown", **meta}  # not visible: reveals nothing (SEL7.3: same binding)
        if key in x["conflicts"]:
            status = {"status": "conflict"}
        elif key in x["requests"]:
            r = x["requests"][key]
            status = {"status": r["status"], **({"result": r["out"]} if r["status"] == "done" else {})}
        else:  # nothing committed for the key, or released (``low``: a key of a lower seq was)
            status = {"status": "unknown"}
        return 200, {**status, "low": x.get("watermark", 0), **meta}

    def get_prompts(self, principal: str, sid: str) -> tuple[int, dict]:
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        meta, x = got
        if principal != x["principal"] and not (self.delegated(x, principal, "respond")
                                                and self.allowed(principal, "respond")):
            return 200, {"prompts": [], **meta}
        # Obs: the principal and the delegates allowed to respond (A ⊆ Obs); what they see is the
        # committed record: the question, its status and, once resolved, the resolution (SEL10)
        prompts = [{"prompt": prompt_id(p["iota"]), "question": p["question"], "status": p["status"],
                    **({"answer": p["answer"], "by": p["by"]} if p["status"] == "resolved" else {})}
                   for p in x["prompts"]]
        return 200, {"prompts": prompts, **meta}

    # ---- HTTP ------------------------------------------------------------------------------------

    def oauth_callback(self, query: str) -> tuple[int, dict]:
        """The OAuth redirect (mcp-oauth.md, approved 2026-12-14): the code is exchanged here, and
        the tokens stored in the vault the Workers share. Nothing is committed and nothing logged.
        The user then answers the Agent's prompt, and the Agent asks Auth again. The ``state`` is
        the binding: one use, recorded with its principal when the authorization began."""
        from urllib.parse import parse_qs
        from entelia_std import oauth
        q = {k: v[0] for k, v in parse_qs(query).items()}
        if "error" in q:
            return 400, {"error": "authorization_refused"}
        try:
            oauth.complete(self.cfg, q.get("state", ""), q.get("code", ""))
        except (oauth.OAuthError, httpx.HTTPError):
            return 400, {"error": "authorization_failed"}
        return 200, {"ok": "authorized: return to the conversation and answer 'done'"}

    # ---- streamed output (stream.py): not committed, kept in memory, relayed to the principal ----

    STREAM_KEEP = 2000  # deltas kept per session (older ones dropped: a reader behind them is told)
    STREAM_RECHECK_S = 5.0  # how long a session's existence, read for a delta, is taken as known
    STREAM_IDLE_S = 600.0  # a session without a delta this long loses its buffered deltas
    STREAM_SWEEP_S = 60.0  # how often idle sessions are looked for

    def session_exists(self, sid: str) -> bool:
        got = self.data(f"session.{sid}") if re.fullmatch(r"[a-z0-9]{8,32}", sid) else None
        return got is not None and got[1] is not None and got[1][0] == "std.session" and got[1][1].get("session") == sid

    def stream_sweep(self) -> None:
        """Finding #10: the stream state stays bounded by the live, recently active sessions. An idle
        session's buffered deltas go: a reader behind them is told the gap, as for any dropped
        delta. An ended session's sequence goes too. It can post no delta any more, so its numbers
        are never reused."""
        now = time.monotonic()
        if now - self.stream_swept < self.STREAM_SWEEP_S:
            return
        self.stream_swept = now
        with self.stream_cv:
            idle = [sid for sid, t in self.stream_last.items() if now - t > self.STREAM_IDLE_S]
        for sid in idle:
            ended = not self.session_exists(sid)
            with self.stream_cv:
                if now - self.stream_last.get(sid, now) <= self.STREAM_IDLE_S:
                    continue  # a delta came meanwhile
                for m in (self.streams, self.stream_known, self.stream_last, *((self.stream_seq,) if ended else ())):
                    m.pop(sid, None)

    STREAM_KEY_S = 30.0

    def stream_key(self, credentials: Any) -> str | None:
        """``stream_key`` from the credential store, read again at most every ``STREAM_KEY_S``
        (F.3 audit: not at every delta, one store read or OpenBao round trip each). A delta whose
        credential the cached key does not verify has the key read again (at most once a second),
        so a rotated key is in use at its first delta."""
        now = time.monotonic()
        cached = getattr(self, "_stream_key", None)
        if cached is None or now - cached[1] > self.STREAM_KEY_S:
            cached = self._stream_key = (credentials.secret("stream_key", self.cfg), now)
        return cached[0]

    def stream_post(self, bearer: str | None, body: dict) -> tuple[int, dict]:
        """A Model Worker's delta: its credential is the HMAC of the reference under ``stream_key``,
        and the reference is the one this session's U gives its Agents."""
        from entelia_std import credentials, stream
        ref, key = body.get("ref"), self.stream_key(credentials)
        sid = stream.session_of(ref)
        if key and sid is not None and bearer and not hmac.compare_digest(bearer, stream.credential(key, ref)) \
                and time.monotonic() - self._stream_key[1] > 1.0:  # perhaps rotated: read again, once a second at most
            self._stream_key = None
            key = self.stream_key(credentials)
        if not key or sid is None or not bearer or not hmac.compare_digest(bearer, stream.credential(key, ref)):
            return 401, {"error": "unauthorized"}
        self.stream_sweep()
        if time.monotonic() - self.stream_known.get(sid, -1e9) > self.STREAM_RECHECK_S:
            # the session read from the Engine at most every few seconds, not at every delta
            if not self.session_exists(sid):
                return 404, {"error": "unknown_session"}
            self.stream_known[sid] = time.monotonic()
        event = {k: body[k] for k in ("turn", "n", "delta", "end") if k in body}
        with self.stream_cv:
            seq = self.stream_seq.get(sid, 0)
            self.stream_seq[sid] = seq + 1
            events = self.streams.setdefault(sid, [])
            events.append({"id": seq, **event, "committed": False})
            self.stream_last[sid] = time.monotonic()
            del events[:-self.STREAM_KEEP]
            self.stream_cv.notify_all()
        return 202, {}

    def stream_events(self, principal: str, sid: str, start: int, wait_s: float) -> list[dict] | None:
        """The session's deltas whose sequence number is ``start`` or later, waiting up to
        ``wait_s`` for one; None if the session is not the principal's. Numbers are never reused.
        When deltas from ``start`` were dropped (the buffer keeps the last ``STREAM_KEEP``), the
        first event is a ``gap`` naming the missing range: the client reads the committed history
        for it (deltas are not committed) and goes on from ``next``."""
        if self.session_state(sid, principal) is None:
            return None
        with self.stream_cv:
            self.stream_cv.wait_for(lambda: self.stream_seq.get(sid, 0) > start, timeout=wait_s)
            events = self.streams.get(sid, [])
            kept = [e for e in events if e["id"] >= start]
            first = events[0]["id"] if events else self.stream_seq.get(sid, 0)
            gap = [{"id": start, "gap": {"from": start, "to": first}, "next": first, "committed": False}] \
                if start < first else []
            return gap + kept

    def route(self, method: str, path: str, bearer: str | None, body: dict) -> tuple[int, dict]:
        path, _, query = path.partition("?")
        if method == "GET" and path == "/v1/oauth/callback":  # the browser's redirect: no bearer
            return self.oauth_callback(query)
        if method == "POST" and path == "/v1/streams":  # a Model Worker's delta (its own credential)
            return self.stream_post(bearer, body)
        principal = self.principal(bearer)
        if principal is None:
            return 401, {"error": "unauthorized"}
        parts = [p for p in path.split("/") if p]
        if parts[:2] != ["v1", "sessions"]:
            return 404, {"error": "not_found"}
        rest = parts[2:]
        if method == "POST" and rest == []:
            return self.create_session(principal)
        if method == "GET" and len(rest) == 1:
            return self.get_session(principal, rest[0])
        if method == "POST" and len(rest) == 2 and rest[1] == "requests":
            return self.post_request(principal, rest[0], {**body, "op": body.get("op", "task")})
        if method == "GET" and len(rest) == 3 and rest[1] == "requests":
            return self.get_request(principal, rest[0], rest[2])
        if method == "GET" and len(rest) == 2 and rest[1] == "prompts":
            return self.get_prompts(principal, rest[0])
        if method == "POST" and len(rest) == 3 and rest[1] == "prompts":
            return self.post_request(principal, rest[0], {"op": "respond", "key": body.get("key"),
                                                          "prompt": unquote(rest[2]), "answer": body.get("answer")})
        return 404, {"error": "not_found"}

    def server(self, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            # a client that stalls (a body never sent, a connection left open) gives its request
            # slot back after this many seconds (F.3 audit): never held forever
            timeout = float(gateway.cfg.get("request_timeout_s", 30))

            def _reply(self, status: int, out: dict, **headers: str) -> None:
                raw = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _do(self, method: str) -> None:
                if not gateway.slots.acquire(blocking=False):  # finding #10: at most so many at once
                    self.close_connection = True
                    return self._reply(503, {"error": "busy"}, **{"Retry-After": "1"})
                try:
                    self._serve(method)
                finally:
                    gateway.slots.release()

            def _serve(self, method: str) -> None:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = -1
                if n < 0 or n > gateway.max_body:  # never read: the connection is closed
                    self.close_connection = True
                    return self._reply(413, {"error": "too_large", "max_body_bytes": gateway.max_body})
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    body = None
                auth = self.headers.get("Authorization", "")
                bearer = auth[7:] if auth.startswith("Bearer ") else None
                m = re.fullmatch(r"/v1/sessions/([a-z0-9]+)/stream(?:\?(.*))?", self.path)
                if method == "GET" and m:
                    return self._stream(bearer, m.group(1), parse_qs(m.group(2) or ""))
                if not isinstance(body, dict):
                    status, out = 400, {"error": "bad_body"}
                else:
                    try:
                        status, out = gateway.route(method, self.path, bearer, body)
                    except httpx.HTTPError as e:
                        status, out = 502, {"error": str(e)}
                raw = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _stream(self, bearer: str | None, sid: str, q: dict) -> None:
                """Server-sent events: the session's deltas from ``from``, held up to ``wait`` s."""
                principal = gateway.principal(bearer)
                try:
                    start, wait = int(q.get("from", ["0"])[0]), min(float(q.get("wait", ["0"])[0]), 30.0)
                except ValueError:
                    start, wait = -1, 0.0
                events = gateway.stream_events(principal, sid, start, wait) if principal and start >= 0 else None
                if events is None:
                    raw = json.dumps({"error": "not_found"}).encode()
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                raw = "".join(f"id: {e['id']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                self._do("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._do("POST")

            def log_message(self, *args: Any) -> None:
                pass

        return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> None:
    """``python -m entelia_session.gateway <config.json> [host:port]``: the gateway as a process (the
    reference deployment); it grants itself the ``sessions`` alias and serves until stopped."""
    import argparse
    import logging
    a = argparse.ArgumentParser(prog="entelia-gateway", description=main.__doc__)
    a.add_argument("config", type=Path)
    a.add_argument("listen", nargs="?", default="127.0.0.1:8090")
    args = a.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    gw = Gateway(json.loads(args.config.read_text()))
    gw.alias_token("sessions")
    host, _, port = args.listen.rpartition(":")
    http = gw.server(host or "127.0.0.1", int(port))
    logging.getLogger("entelia_session").info("gateway on http://%s:%s", *http.server_address[:2])
    http.serve_forever()


if __name__ == "__main__":
    main()
