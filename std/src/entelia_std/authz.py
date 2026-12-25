"""External authorization (SEL2): who a request comes from (``Auth(k)``, an identity backend) and
what that principal may do (``Allow``, a policy backend). Shared by the executors that admit
external principals (the Session Provider, the User executor), the gateway that issues assertions,
and Auth. The Worker's configuration binds the backends (``backends: {identity: …, policy: …}``);
the local ones here are an HMAC assertion and a policy map. A deployment binds its identity provider
and policy engine (security.md §2).

**The policy denies by default**: a principal or action not granted is refused, including when no
policy is configured at all. Every component that asks ``Allow`` asks this one backend with its own
configuration, so the gateway and the executors cannot disagree on the default."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any, Protocol

from . import runtime


class IdentityBackend(Protocol):
    def verify(self, assertion: Any, audience: str) -> dict | None:
        """The verified claims (``sub`` is the principal; ``exp`` its expiry, seconds since the epoch), or ``None``."""
        ...


class PolicyBackend(Protocol):
    def allow(self, principal: str, action: str) -> bool: ...


class LocalIdentity:
    """Short-lived HMAC assertions with a shared key (``assertion_key_file``)."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.key_file = cfg.get("assertion_key_file")

    def key(self) -> bytes:
        if not self.key_file:
            raise RuntimeError("entelia_std: the configuration has no 'assertion_key_file'")
        return Path(self.key_file).read_bytes().strip()

    def mint(self, sub: str, aud: str, ttl_s: float = 60.0, **claims: Any) -> str:
        """An assertion for ``sub`` to ``aud`` (the issuer's side: the gateway)."""
        body = {"iss": "entelia-gateway", "sub": sub, "aud": aud, "exp": time.time() + ttl_s, **claims}
        raw = base64.urlsafe_b64encode(json.dumps(body, sort_keys=True).encode()).decode()
        return f"{raw}.{hmac.new(self.key(), raw.encode(), hashlib.sha256).hexdigest()}"

    def verify(self, assertion: Any, audience: str) -> dict | None:
        if not isinstance(assertion, str) or assertion.count(".") != 1:
            return None
        raw, sig = assertion.split(".")
        if not hmac.compare_digest(hmac.new(self.key(), raw.encode(), hashlib.sha256).hexdigest(), sig):
            return None
        try:
            body = json.loads(base64.urlsafe_b64decode(raw.encode()))
        except ValueError:
            return None
        if body.get("aud") != audience or not isinstance(body.get("exp"), (int, float)) or body["exp"] < time.time():
            return None
        return {k: v for k, v in body.items() if k != "aud"}


class LocalPolicy:
    """``{"policy": {"allow": {principal: [action, …]}, "tenants": {tenant: {"members": [principal, …],
    "allow": [action, …]}}}}``. A principal holds its own actions and those of every tenant it is a
    member of; ``"*"`` grants every action. Deny by default.

    ``delegate-to:<p>`` (asked before a session is delegated to ``p``) holds when it is granted, or
    when the two principals share a tenant: a delegation never crosses a tenant boundary unless the
    policy says so. A principal in no tenant delegates only where granted."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        policy = cfg.get("policy") or {}
        self.rules = policy.get("allow") or {}
        self.tenants = policy.get("tenants") or {}

    def _tenants(self, principal: str) -> list[dict]:
        return [t for t in self.tenants.values() if principal in (t.get("members") or [])]

    def allow(self, principal: str, action: str) -> bool:
        granted = [*self.rules.get(principal, []), *(a for t in self._tenants(principal) for a in t.get("allow") or [])]
        if "*" in granted or action in granted:
            return True
        if action.startswith("delegate-to:"):
            to = action[len("delegate-to:"):]
            return to != principal and any(to in (t.get("members") or []) for t in self._tenants(principal))
        return False


def identity() -> IdentityBackend:
    return runtime.backend("identity", "entelia_std.authz:LocalIdentity")


def policy(cfg: dict | None = None) -> PolicyBackend:
    return runtime.backend("policy", "entelia_std.authz:LocalPolicy", cfg)


def verify_assertion(assertion: Any, audience: str) -> dict | None:
    """The claims of an assertion to ``audience`` the Worker's identity backend verifies: ``sub`` (the principal),
    ``exp`` (its expiry, seconds since the epoch) and the others it carries; or ``None``."""
    return identity().verify(assertion, audience)


def allow(principal: str, action: str, cfg: dict | None = None) -> bool:
    """Under the Worker's policy, or under ``cfg``'s (a trust domain's)."""
    return policy(cfg).allow(principal, action)
