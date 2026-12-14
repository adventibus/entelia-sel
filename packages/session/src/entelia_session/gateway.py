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
import json
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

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
                part.write_text(token)
                part.replace(self.alias_dir / alias)
                self.tokens[alias] = token
            return self.tokens[alias]

    def submit(self, alias: str, body: dict) -> int:
        raw = base64.b64encode(json.dumps(body).encode()).decode()
        r = self.http.post(f"/v1/external/{alias}/inputs", json={"input": raw},
                           headers={"Authorization": f"Bearer {self.alias_token(alias)}"})
        return r.status_code

    def data(self, alias: str) -> tuple[dict, Any] | None:
        r = self.http.get(f"/v1/external/{alias}/data",
                          headers={"Authorization": f"Bearer {self.alias_token(alias)}"})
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
        sid = secrets.token_hex(8)
        assertion = self.identity.mint(principal, "sessions", session=sid)
        status = self.submit("sessions", {"op": "createSession", "session": sid, "assertion": assertion})
        return (202, {"session": sid}) if status in (200, 201, 202) else (502, {"error": "submit_failed"})

    def get_session(self, principal: str, sid: str) -> tuple[int, dict]:
        got = self.session_state(sid, principal)
        if got is None:
            return 404, {"error": "unknown_session"}
        return 200, {"ready": True, **got[0]}

    def post_request(self, principal: str, sid: str, body: dict) -> tuple[int, dict]:
        if self.session_state(sid, principal) is None:
            return 404, {"error": "unknown_session"}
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
        else:
            status = {"status": "unknown"}
        return 200, {**status, **meta}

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

    def route(self, method: str, path: str, bearer: str | None, body: dict) -> tuple[int, dict]:
        path, _, query = path.partition("?")
        if method == "GET" and path == "/v1/oauth/callback":  # the browser's redirect: no bearer
            return self.oauth_callback(query)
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
            def _do(self, method: str) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    body = None
                auth = self.headers.get("Authorization", "")
                bearer = auth[7:] if auth.startswith("Bearer ") else None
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

            def do_GET(self) -> None:  # noqa: N802
                self._do("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._do("POST")

            def log_message(self, *args: Any) -> None:
                pass

        return ThreadingHTTPServer((host, port), Handler)
