"""Credential mediation (SEL9, H_cred): a credential is a reference ι, never the secret. The Auth
service issues ι for a resource and principal under ``Allow``; the service that uses the resource
resolves ι to its secret at its own boundary, as late as possible. Secrets stay in the store the
Worker binds (``backends: {credentials: …}``): files (``LocalVault``, the default) or OpenBao
(``BaoVault``); never in committed data.

**Threat model of the local vault.** ι is a bearer reference: unguessable (96 random bits), valid
for one resource only, recorded with its issuer, principal, scope and expiry, and revocable. Whoever
holds ι can have that resource's service use the secret, but never learn it; ι travels only inside
the system (committed data), so holding it means having been given it by an executor that held
it. For an OAuth resource ι resolves to its own principal's token only."""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Protocol

from . import runtime


class StoreUnavailable(RuntimeError):
    """The credential store did not answer: not a missing secret, and nothing was used."""


class UnknownDomain(runtime.NotHere):
    """The Worker's configuration has no such trust domain: unresolvable, never another one."""


def domain(name: str, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """The configuration of trust domain ``name``: its issuer (``credential_issuer``) and its own
    stores (``backends``, ``vault_dir``, ``resource_secrets_file``, ``bao``, a policy file). The
    empty name is the Worker's own configuration; any other must be one of its ``trust_domains``."""
    cfg = runtime.config() if cfg is None else cfg
    if not name:
        return cfg
    d = (cfg.get("trust_domains") or {}).get(name)
    if not isinstance(d, dict):
        raise UnknownDomain(name)
    return d


def issuer(cfg: dict[str, Any]) -> str:
    return cfg.get("credential_issuer", "entelia-auth")


class CredentialBackend(Protocol):
    def issue(self, resource: str, principal: str) -> str:
        """A reference ι for ``resource``; ``KeyError`` if the resource is unknown."""
        ...

    def resolve(self, reference: Any, resource: str) -> str | None:
        """The secret ι grants for ``resource``, or ``None``."""
        ...

    def grant(self, reference: Any, resource: str) -> dict | None:
        """``{principal, scope}`` that ι stands for at ``resource``, never the secret; ``None`` if it names no grant
        of this issuer for ``resource``."""
        ...

    def revoke(self, reference: Any) -> None:
        """ι resolves no more."""
        ...

    def secret(self, name: str) -> str | None:
        """A secret of the Worker's own by name (a model service's key, an MCP connection's or an
        OAuth client's secret), or ``None``."""
        ...


KEPT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def _reference(reference: Any) -> bool:
    return isinstance(reference, str) and reference.startswith("cred-") and len(reference) == 29 \
        and all(c in "0123456789abcdef" for c in reference[5:])


class Vault:
    """Grants and their rules; where grants and secrets are kept is the subclass's."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg

    # the store
    def secret(self, name: str) -> str | None: raise NotImplementedError
    def _create(self, iota: str, grant: dict) -> None: raise NotImplementedError
    def _read(self, iota: str) -> dict | None: raise NotImplementedError
    def _delete(self, iota: str) -> None: raise NotImplementedError

    def issue(self, resource: str, principal: str) -> str:
        """For an OAuth resource (``oauth``), ι only once the principal has a token; else
        ``oauth.AuthorizationRequired`` with the URL that starts the authorization."""
        from . import oauth
        if oauth.configured(self.cfg, resource) is not None:
            if oauth.token(self.cfg, resource, principal) is None:
                raise oauth.AuthorizationRequired(oauth.begin(self.cfg, resource, principal))
        elif self.secret(resource) is None:
            raise KeyError(resource)
        iota = "cred-" + secrets.token_hex(12)
        now = time.time()
        self._create(iota, {"issuer": issuer(self.cfg), "resource": resource,
                            "principal": principal, "scope": "use", "issued_at": now,
                            "expires_at": now + float(self.cfg.get("credential_ttl_s", 3600))})
        return iota

    def resolve(self, reference: Any, resource: str) -> str | None:
        if not _reference(reference):
            return None
        grant = self._read(reference)
        # issuer-bound: a reference made in another trust domain resolves to nothing, store shared or not
        if grant is None or grant.get("resource") != resource or grant.get("issuer") != issuer(self.cfg):
            return None
        if time.time() >= float(grant.get("expires_at", 0)):  # scoped in time: a new one is asked for
            return None
        from . import oauth
        if oauth.configured(self.cfg, resource) is not None:  # the principal's own token, never another's
            return oauth.token(self.cfg, resource, grant["principal"])
        return self.secret(resource)

    def grant(self, reference: Any, resource: str) -> dict | None:
        """``{principal, scope}`` that ι stands for at ``resource`` in this trust domain: never the secret. ``None``
        if ι is not a reference, or names no grant of this issuer for ``resource``."""
        if not _reference(reference):
            return None
        grant = self._read(reference)
        if grant is None or grant.get("resource") != resource or grant.get("issuer") != issuer(self.cfg):
            return None
        return {"principal": grant.get("principal"), "scope": grant.get("scope")}

    def revoke(self, reference: Any) -> None:
        if _reference(reference):
            self._delete(reference)

    # Kept values: the store's own entries of a kind (the OAuth flows' pending authorizations,
    # tokens and registered clients), by a name the caller makes (a digest, never a path).
    def kept_get(self, kind: str, name: str) -> dict | None: raise NotImplementedError
    def kept_put(self, kind: str, name: str, value: dict) -> None: raise NotImplementedError
    def kept_delete(self, kind: str, name: str) -> None: raise NotImplementedError

    def kept_take(self, kind: str, name: str) -> dict | None:
        """Read and removed, by one caller only: of two at once, one gets it, the other None."""
        raise NotImplementedError


class LocalVault(Vault):
    """References in a directory (``vault_dir``, owner-only files), secrets in a file
    (``resource_secrets_file``)."""

    def _vault(self) -> Path:
        if not self.cfg.get("vault_dir"):
            raise RuntimeError("entelia_std: the configuration has no 'vault_dir'")
        d = Path(self.cfg["vault_dir"])
        d.mkdir(parents=True, exist_ok=True)
        return d

    def secret(self, name: str) -> str | None:
        path = self.cfg.get("resource_secrets_file")
        value = json.loads(Path(path).read_text()).get(name) if path else None
        return value if isinstance(value, str) else None

    def _create(self, iota: str, grant: dict) -> None:
        fd = os.open(self._vault() / iota, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(grant, f)

    def _read(self, iota: str) -> dict | None:
        try:
            return json.loads((self._vault() / iota).read_text())
        except (OSError, ValueError):
            return None

    def _delete(self, iota: str) -> None:
        (self._vault() / iota).unlink(missing_ok=True)

    def _kept(self, kind: str, name: str) -> Path:
        if not KEPT_NAME.match(kind) or not KEPT_NAME.match(name):
            raise ValueError("not a kept name")
        d = self._vault() / "kept" / kind
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        return d / f"{name}.json"

    def kept_get(self, kind: str, name: str) -> dict | None:
        try:
            return json.loads(self._kept(kind, name).read_text())
        except (OSError, ValueError):
            return None

    def kept_put(self, kind: str, name: str, value: dict) -> None:
        path = self._kept(kind, name)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.part")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(value, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def kept_delete(self, kind: str, name: str) -> None:
        self._kept(kind, name).unlink(missing_ok=True)

    def kept_take(self, kind: str, name: str) -> dict | None:
        path = self._kept(kind, name)
        claimed = path.with_name(f".{path.name}.{secrets.token_hex(8)}.taken")
        try:
            os.rename(path, claimed)  # atomic: one renamer wins
        except OSError:
            return None
        try:
            return json.loads(claimed.read_text())
        except ValueError:
            return None
        finally:
            claimed.unlink(missing_ok=True)


class BaoVault(Vault):
    """Grants and secrets in OpenBao or Vault (``bao``: see ``bao.py``)."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__(cfg)
        from .bao import Bao
        self.bao = Bao(cfg["bao"])

    def secret(self, name: str) -> str | None:
        value = (self.bao.read("secrets", name) or {}).get("value")
        return value if isinstance(value, str) else None

    def _create(self, iota: str, grant: dict) -> None:
        self.bao.create("grants", iota, grant)

    def _read(self, iota: str) -> dict | None:
        return self.bao.read("grants", iota)

    def _delete(self, iota: str) -> None:
        self.bao.delete("grants", iota)

    def kept_get(self, kind: str, name: str) -> dict | None:
        got = self.bao.read(kind, name)
        return None if got is None or got.get("taken") else got

    def kept_put(self, kind: str, name: str, value: dict) -> None:
        self.bao.write(kind, name, value)

    def kept_delete(self, kind: str, name: str) -> None:
        self.bao.delete(kind, name)

    def kept_take(self, kind: str, name: str) -> dict | None:
        got = self.bao.read_versioned(kind, name)
        if got is None or got[0].get("taken"):
            return None
        value, version = got
        if not self.bao.write(kind, name, {"taken": True}, cas=version):  # another took it first
            return None
        self.bao.delete(kind, name)
        return value


def store(cfg: dict[str, Any] | None = None) -> CredentialBackend:
    return runtime.backend("credentials", "entelia_std.credentials:LocalVault", cfg)


def issue(resource: str, principal: str, cfg: dict[str, Any] | None = None) -> str:
    return store(cfg).issue(resource, principal)


def resolve(reference: Any, resource: str, cfg: dict[str, Any] | None = None) -> str | None:
    return store(cfg).resolve(reference, resource)


def grant(reference: Any, resource: str, cfg: dict[str, Any] | None = None) -> dict | None:
    """``{principal, scope}`` of the grant ι stands for at ``resource`` (issuer-bound, never the secret), or ``None``;
    ``StoreUnavailable`` if the store cannot be read."""
    return store(cfg).grant(reference, resource)


def revoke(reference: Any) -> None:
    store().revoke(reference)


def secret(name: str, cfg: dict[str, Any] | None = None) -> str | None:
    """A secret of the Worker's own, from the store it binds; never in a state."""
    return store(cfg).secret(name)
