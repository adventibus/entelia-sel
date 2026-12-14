"""The gateway's OpenID Connect identity provider (production.md C5): a user presents an ID token
(or a JWT access token) issued by the configured issuer; the gateway verifies it and names the
principal. Nothing of it is committed: the principal is what the ingress assertion carries.

Configuration ``oidc``: ``issuer`` (exact ``iss``), ``audience`` (the client id the token must be
for), optionally ``principal_claim`` (default ``sub``; ``email`` is accepted only with
``email_verified``), ``algorithms`` (default RS256, ES256) and ``leeway_s`` (clock skew, default
30). The issuer's signing keys come from its discovery document's ``jwks_uri``; an unknown key id
fetches them again, at most once a minute.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import httpx
import jwt

REFETCH_S = 60


class Oidc:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.issuer = cfg["issuer"].rstrip("/")
        self.audience = cfg["audience"]
        self.claim = cfg.get("principal_claim", "sub")
        self.algorithms = list(cfg.get("algorithms", ["RS256", "ES256"]))
        self.leeway = float(cfg.get("leeway_s", 30))
        self.keys: dict[str, Any] = {}
        self.fetched = 0.0
        self.tried = 0.0
        self.lock = threading.Lock()

    def _refresh(self) -> None:
        meta = httpx.get(f"{self.issuer}/.well-known/openid-configuration", timeout=10).raise_for_status().json()
        if meta.get("issuer", "").rstrip("/") != self.issuer:  # OIDC Discovery §4.3
            raise ValueError("the discovery document names another issuer")
        jwks = httpx.get(meta["jwks_uri"], timeout=10).raise_for_status().json()
        self.keys = {k["kid"]: jwt.PyJWK(k).key for k in jwks.get("keys", []) if "kid" in k and k.get("use", "sig") == "sig"}
        self.fetched = time.monotonic()

    def _key(self, kid: str) -> Any:
        with self.lock:
            if kid not in self.keys and time.monotonic() - self.tried >= (REFETCH_S if self.tried else 0):
                # an attempt, answered or not, is the last for REFETCH_S: an issuer that is slow or
                # down is asked once a minute, not once for every request (F.3 audit)
                self.tried = time.monotonic()
                self._refresh()
            return self.keys.get(kid)

    def principal(self, token: str) -> str | None:
        """The principal ``token`` proves, or None: a bad signature, another issuer or audience,
        an expired or not yet valid token, or no usable claim."""
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in self.algorithms or not isinstance(header.get("kid"), str):
                return None
            key = self._key(header["kid"])
            if key is None:
                return None
            claims = jwt.decode(token, key, algorithms=self.algorithms, audience=self.audience, issuer=self.issuer,
                                leeway=self.leeway, options={"require": ["iss", "aud", "exp", "iat", "sub"]})
        except (jwt.PyJWTError, httpx.HTTPError, ValueError, KeyError):
            return None
        if self.claim == "email" and claims.get("email_verified") is not True:
            return None
        value = claims.get(self.claim)
        return value if isinstance(value, str) and value else None
