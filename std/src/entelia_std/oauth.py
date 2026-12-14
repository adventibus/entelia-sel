"""OAuth 2.1 for resources whose server needs it (docs/spec/proposals/mcp-oauth.md, approved
2026-12-14). Every secret here stays in the vault (``vault_dir``) and the secrets file. A state, a
message, the journal or a log carries none of them.

Configuration, shared by the Auth Worker, the Workers that resolve credentials and the gateway::

    oauth:
      <resource>:
        resource_url: https://mcp.example/mcp     # the protected resource (RFC 8707 ``resource``)
        redirect_uri: https://gateway/v1/oauth/callback
        client_id: <id>                           # a configured client (the default)
        client_secret_secret: <name>              # its secret's name in resource_secrets_file, if any
        register: false                           # true: dynamic registration (RFC 7591), opt-in only
        scope: "…"                                # optional

Flow:

1. **``begin``**, when a principal has no token: discovery (RFC 9728, then RFC 8414) and PKCE
   (S256). A pending authorization ``{verifier, principal, resource}`` is kept in the vault under its
   random ``state``. Returns the authorization URL, which the user opens.
2. **``complete``** (the gateway's callback): ``state`` must name a pending authorization made
   within ``PENDING_S``. The code is exchanged and the tokens stored under ``(principal,
   resource)``. The pending entry is deleted whatever the outcome.
3. **``token``**: the principal's access token, refreshed with its refresh token when it has
   expired. None if there is none, or if the refresh fails.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

PENDING_S = 600
NAME = re.compile(r"^[A-Za-z0-9._@-]{1,128}$")


class AuthorizationRequired(Exception):
    """The principal has no usable token: ``url`` starts the authorization."""

    def __init__(self, url: str) -> None:
        super().__init__("authorization required")
        self.url = url


class OAuthError(Exception):
    pass


def configured(cfg: dict[str, Any], resource: str) -> dict | None:
    return (cfg.get("oauth") or {}).get(resource)


def _vault(cfg: dict[str, Any], *parts: str) -> Path:
    if not cfg.get("vault_dir"):
        raise OAuthError("the configuration has no 'vault_dir'")
    for p in parts:
        if not NAME.match(p):
            raise OAuthError(f"not a vault name: {p!r}")
    d = Path(cfg["vault_dir"], "oauth", *parts[:-1])
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d / parts[-1]


def _write(path: Path, value: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.part")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _secret(cfg: dict[str, Any], name: str | None) -> str | None:
    if not name:
        return None
    path = cfg.get("resource_secrets_file")
    secrets_ = json.loads(Path(path).read_text()) if path else {}
    if name not in secrets_:
        raise OAuthError(f"no secret {name!r}")
    return secrets_[name]


def _metadata(conf: dict) -> dict:
    """The authorization server's metadata, found from the protected resource (RFC 9728, 8414)."""
    u = urllib.parse.urlsplit(conf["resource_url"])
    origin = f"{u.scheme}://{u.netloc}"
    with httpx.Client(timeout=10) as http:
        prm = http.get(f"{origin}/.well-known/oauth-protected-resource{u.path}")
        if prm.status_code == 404:
            prm = http.get(f"{origin}/.well-known/oauth-protected-resource")
        prm.raise_for_status()
        issuer = prm.json()["authorization_servers"][0]
        i = urllib.parse.urlsplit(issuer)
        asm = http.get(f"{i.scheme}://{i.netloc}/.well-known/oauth-authorization-server{i.path.rstrip('/')}")
        asm.raise_for_status()
        meta = asm.json()
    if "S256" not in meta.get("code_challenge_methods_supported", ["S256"]):
        raise OAuthError("the authorization server does not support PKCE S256")
    return meta


def _client(cfg: dict[str, Any], resource: str, conf: dict, meta: dict) -> tuple[str, str | None]:
    """The configured client, or a dynamically registered one if the configuration opts in."""
    if conf.get("client_id"):
        return conf["client_id"], _secret(cfg, conf.get("client_secret_secret"))
    if not conf.get("register"):
        raise OAuthError(f"no OAuth client configured for {resource!r} (dynamic registration is opt-in)")
    cached = _vault(cfg, "clients", resource + ".json")
    if cached.exists():
        c = json.loads(cached.read_text())
        return c["client_id"], c.get("client_secret")
    if not meta.get("registration_endpoint"):
        raise OAuthError("the authorization server offers no dynamic registration")
    r = httpx.post(meta["registration_endpoint"], timeout=10, json={
        "redirect_uris": [conf["redirect_uri"]], "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"], "token_endpoint_auth_method": "none", "client_name": "entelia"})
    r.raise_for_status()
    c = r.json()
    _write(cached, {"client_id": c["client_id"], "client_secret": c.get("client_secret")})
    return c["client_id"], c.get("client_secret")


def begin(cfg: dict[str, Any], resource: str, principal: str) -> str:
    conf = configured(cfg, resource)
    if conf is None:
        raise OAuthError(f"{resource!r} is not an OAuth resource here")
    try:
        meta = _metadata(conf)
        client_id, _ = _client(cfg, resource, conf, meta)
    except (httpx.HTTPError, KeyError, ValueError, IndexError) as e:
        raise OAuthError(f"discovery or registration failed: {type(e).__name__}") from None
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    _write(_vault(cfg, "pending", state + ".json"), {
        "verifier": verifier, "principal": principal, "resource": resource, "at": time.time(),
        "token_endpoint": meta["token_endpoint"]})
    query = {"response_type": "code", "client_id": client_id, "redirect_uri": conf["redirect_uri"],
             "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
             "resource": conf["resource_url"], **({"scope": conf["scope"]} if conf.get("scope") else {})}
    return meta["authorization_endpoint"] + "?" + urllib.parse.urlencode(query)


def _store(cfg: dict[str, Any], principal: str, resource: str, tok: dict, old: dict | None = None) -> dict:
    value = {"access_token": tok["access_token"],
             "refresh_token": tok.get("refresh_token") or (old or {}).get("refresh_token"),
             "expires_at": time.time() + float(tok.get("expires_in", 3600)) - 30,
             "token_endpoint": (old or {}).get("token_endpoint") or tok.get("_token_endpoint")}
    _write(_vault(cfg, "tokens", principal, resource + ".json"), value)
    return value


def complete(cfg: dict[str, Any], state: str, code: str) -> str:
    """The callback: the pending authorization ``state`` completed with ``code``; its principal."""
    if not isinstance(state, str) or not NAME.match(state) or not isinstance(code, str) or not code:
        raise OAuthError("bad callback")
    path = _vault(cfg, "pending", state + ".json")
    try:
        pending = json.loads(path.read_text())
    except OSError:
        raise OAuthError("no such authorization") from None
    finally:
        path.unlink(missing_ok=True)  # one use, whatever happens
    if time.time() - pending["at"] > PENDING_S:
        raise OAuthError("the authorization expired")
    conf = configured(cfg, pending["resource"])
    if conf is None:
        raise OAuthError("not an OAuth resource here")
    meta = {"token_endpoint": pending["token_endpoint"], "registration_endpoint": None}
    client_id, client_secret = _client(cfg, pending["resource"], conf, meta)
    r = httpx.post(pending["token_endpoint"], timeout=10, data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": conf["redirect_uri"],
        "client_id": client_id, "code_verifier": pending["verifier"], "resource": conf["resource_url"],
        **({"client_secret": client_secret} if client_secret else {})})
    if r.status_code != 200:
        raise OAuthError(f"the token exchange failed: HTTP {r.status_code}")
    _store(cfg, pending["principal"], pending["resource"], {**r.json(), "_token_endpoint": pending["token_endpoint"]})
    return pending["principal"]


def token(cfg: dict[str, Any], resource: str, principal: str) -> str | None:
    """The principal's access token for ``resource``, refreshed if it has expired."""
    conf = configured(cfg, resource)
    if conf is None:
        return None
    path = _vault(cfg, "tokens", principal, resource + ".json")
    try:
        tok = json.loads(path.read_text())
    except OSError:
        return None
    if time.time() < tok["expires_at"]:
        return tok["access_token"]
    if not tok.get("refresh_token") or not tok.get("token_endpoint"):
        path.unlink(missing_ok=True)
        return None
    client_id, client_secret = _client(cfg, resource, conf, {})
    try:
        r = httpx.post(tok["token_endpoint"], timeout=10, data={
            "grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id,
            "resource": conf["resource_url"], **({"client_secret": client_secret} if client_secret else {})})
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        path.unlink(missing_ok=True)  # refused: a new authorization is needed
        return None
    return _store(cfg, principal, resource, r.json(), old=tok)["access_token"]


def forget(cfg: dict[str, Any], resource: str, principal: str) -> None:
    """Revocation here: the principal's tokens for ``resource`` are deleted."""
    _vault(cfg, "tokens", principal, resource + ".json").unlink(missing_ok=True)
