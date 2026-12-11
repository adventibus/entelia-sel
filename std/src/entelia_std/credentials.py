"""Credential mediation (SEL9, H_cred): a credential is a reference ι, never the secret. The Auth
service issues ι for a resource and principal; the service that uses the resource resolves ι to its
secret at its own boundary, as late as possible. Secrets stay in files the Workers' configuration
names, never in committed data. The local vault here is a directory; a deployment replaces it."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

from . import runtime


def _vault() -> Path:
    d = Path(runtime.setting("vault_dir"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def issue(resource: str, principal: str) -> str:
    """A credential reference ι for ``resource``; the secret stays in the vault."""
    secrets_file = json.loads(Path(runtime.setting("resource_secrets_file")).read_text())
    if resource not in secrets_file:
        raise KeyError(resource)
    iota = "cred-" + secrets.token_hex(12)
    (_vault() / iota).write_text(json.dumps({"resource": resource, "principal": principal}))
    return iota


def resolve(iota: Any, resource: str) -> str | None:
    """The secret ι grants for ``resource``, or ``None`` (unknown, revoked, another resource)."""
    if not isinstance(iota, str) or not iota.startswith("cred-") or "/" in iota:
        return None
    try:
        grant = json.loads((_vault() / iota).read_text())
    except (OSError, ValueError):
        return None
    if grant.get("resource") != resource:
        return None
    return json.loads(Path(runtime.setting("resource_secrets_file")).read_text()).get(resource)
