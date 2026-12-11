"""External authorization (SEL2): the ingress assertion ``Auth(k)`` and the policy ``Allow``.
Shared by the executors that admit external principals (the Session Provider, the User executor,
the gateway that mints assertions) and those that decide on a principal's behalf (Auth). The
backend here — an HMAC assertion and a policy map from the Worker's configuration — is the local
one; a deployment replaces it with its identity provider (security.md §2)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any

from . import runtime


def _key(path: str | None = None) -> bytes:
    return Path(path or runtime.setting("assertion_key_file")).read_bytes().strip()


def mint_assertion(key: bytes, sub: str, aud: str, ttl_s: float = 60.0, **claims: Any) -> str:
    """A signed, short-lived ingress assertion (the gateway's side)."""
    body = {"iss": "entelia-sel-gateway", "sub": sub, "aud": aud, "exp": time.time() + ttl_s, **claims}
    raw = base64.urlsafe_b64encode(json.dumps(body, sort_keys=True).encode()).decode()
    sig = hmac.new(key, raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def verify_assertion(token: Any, aud: str) -> dict | None:
    """The verified principal and claims, or ``None``: bad signature, expired, wrong audience."""
    if not isinstance(token, str) or token.count(".") != 1:
        return None
    raw, sig = token.split(".")
    if not hmac.compare_digest(hmac.new(_key(), raw.encode(), hashlib.sha256).hexdigest(), sig):
        return None
    try:
        body = json.loads(base64.urlsafe_b64decode(raw.encode()))
    except ValueError:
        return None
    if body.get("aud") != aud or not isinstance(body.get("exp"), (int, float)) or body["exp"] < time.time():
        return None
    return {k: v for k, v in body.items() if k not in ("aud", "exp")}


def allow(principal: str, action: str) -> bool:
    """``Allow(principal, action)`` from the Worker's policy: ``{"allow": {principal: [action, …]}}``,
    ``"*"`` for every action."""
    rules = runtime.config().get("policy", {}).get("allow", {})
    granted = rules.get(principal, [])
    return "*" in granted or action in granted
