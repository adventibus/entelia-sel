"""Credential mediation (SEL9, H_cred): a credential is a reference ι, never the secret. The Auth
service issues ι for a resource and principal under ``Allow``; the service that uses the resource
resolves ι to its secret at its own boundary, as late as possible. Secrets stay in files the
Workers' configuration names, never in committed data. The Worker binds the store
(``backends: {credentials: …}``).

**Threat model of the local vault.** ι is a bearer reference: unguessable (96 random bits), valid
for one resource only, and recorded with the principal it was issued to for audit. Whoever holds ι
can have that resource's service use the secret, but never learn it; ι travels only inside the
system (committed data), so holding it means having been given it by an executor that held it.
Binding resolution to the calling principal, expiry and revocation are the production store's
(M2-E)."""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Protocol

from . import runtime


class CredentialBackend(Protocol):
    def issue(self, resource: str, principal: str) -> str:
        """A reference ι for ``resource``; ``KeyError`` if the resource is unknown."""
        ...

    def resolve(self, reference: Any, resource: str) -> str | None:
        """The secret ι grants for ``resource``, or ``None``."""
        ...


class LocalVault:
    """References in a directory (``vault_dir``), secrets in a file (``resource_secrets_file``)."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.dir = cfg.get("vault_dir")
        self.secrets_file = cfg.get("resource_secrets_file")

    def _secrets(self) -> dict:
        if not self.secrets_file:
            raise RuntimeError("entelia_std: the configuration has no 'resource_secrets_file'")
        return json.loads(Path(self.secrets_file).read_text())

    def _vault(self) -> Path:
        if not self.dir:
            raise RuntimeError("entelia_std: the configuration has no 'vault_dir'")
        d = Path(self.dir)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def issue(self, resource: str, principal: str) -> str:
        """For an OAuth resource (``oauth``), ι only once the principal has a token; else
        ``oauth.AuthorizationRequired`` with the URL that starts the authorization."""
        from . import oauth
        if oauth.configured(self.cfg, resource) is not None:
            if oauth.token(self.cfg, resource, principal) is None:
                raise oauth.AuthorizationRequired(oauth.begin(self.cfg, resource, principal))
        elif resource not in self._secrets():
            raise KeyError(resource)
        iota = "cred-" + secrets.token_hex(12)
        now = time.time()
        grant = {"issuer": self.cfg.get("credential_issuer", "entelia-auth"), "resource": resource,
                 "principal": principal, "scope": "use", "issued_at": now,
                 "expires_at": now + float(self.cfg.get("credential_ttl_s", 3600))}
        fd = os.open(self._vault() / iota, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(grant, f)
        return iota

    def resolve(self, reference: Any, resource: str) -> str | None:
        if not isinstance(reference, str) or not reference.startswith("cred-") or "/" in reference:
            return None
        try:
            grant = json.loads((self._vault() / reference).read_text())
        except (OSError, ValueError):
            return None
        if grant.get("resource") != resource:
            return None
        if time.time() >= float(grant.get("expires_at", 0)):  # scoped in time: a new one is asked for
            return None
        from . import oauth
        if oauth.configured(self.cfg, resource) is not None:  # the principal's own token, never another's
            return oauth.token(self.cfg, resource, grant["principal"])
        return self._secrets().get(resource)


def store() -> CredentialBackend:
    return runtime.backend("credentials", "entelia_std.credentials:LocalVault")


def issue(resource: str, principal: str) -> str:
    return store().issue(resource, principal)


def resolve(reference: Any, resource: str) -> str | None:
    return store().resolve(reference, resource)
