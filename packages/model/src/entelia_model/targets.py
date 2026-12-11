"""Model targets (sel-target.md §6.0; programs.md §1.3): the executor selects its backend, the
Worker connects to it.

A Model executor's ``target`` is one of

- ``{"driver": d, "service": name}``: a named service of the Worker's configuration;
- ``{"driver": d, "endpoint": url}``: a direct address, served only if the Worker's configuration
  allows its prefix (``model_endpoints``);
- ``{"driver": d}``: a driver that needs no address (``scripted``).

Worker configuration (physical, never in a state)::

    model_drivers:  {driver: "module:Class"}       # adapters beyond the package's own (DRIVERS)
    model_services: {name: {endpoint, secret?}}    # secret: a name in resource_secrets_file
    model_endpoints: [prefix…]                     # direct endpoints this Worker may reach

An adapter is ``Class(cfg, connection)`` with ``connection = {"endpoint", "secret"}`` and
``infer(model, request) -> result``. **No fallback:** a target this Worker cannot resolve — an
unknown driver, an unknown service, an endpoint outside its allowed prefixes — raises
``Unresolvable``. The call is then neither answered nor recorded: the activation fails and is
released with a growing retry hint, the reason in the Worker's log, and another Worker (or this one,
reconfigured) serves it. Another backend is never used in its place.
"""

from __future__ import annotations

import importlib
import json
import threading
from pathlib import Path
from typing import Any

DRIVERS = {
    "scripted": "entelia_model.scripted:ScriptedBackend",
    "anthropic": "entelia_model.claude:ClaudeBackend",
    "openai-compatible": "entelia_model.chat_completions:ChatCompletions",
}

TARGET_SCHEMA = {  # the public initialization parameter (a provider's policy narrows it)
    "type": "object",
    "properties": {"driver": {"type": "string", "maxLength": 64},
                   "service": {"type": "string", "maxLength": 128},
                   "endpoint": {"type": "string", "maxLength": 512, "pattern": "^https?://"}},
    "required": ["driver"],
    "additionalProperties": False,
}

_lock = threading.Lock()
_adapters: dict[tuple, Any] = {}


class Unresolvable(RuntimeError):
    """This Worker cannot reach the target the executor selected."""


def connection(target: dict, cfg: dict[str, Any]) -> dict[str, Any]:
    """The physical connection for ``target`` under this Worker's configuration."""
    if "service" in target and "endpoint" in target:
        raise Unresolvable("a target names a service or an endpoint, not both")
    if "service" in target:
        svc = (cfg.get("model_services") or {}).get(target["service"])
        if not isinstance(svc, dict):
            raise Unresolvable(f"this Worker has no model service {target['service']!r}")
        return {"endpoint": svc.get("endpoint"), "secret": _secret(svc.get("secret"), cfg)}
    if "endpoint" in target:
        url = target["endpoint"]
        if not any(url.startswith(p) for p in cfg.get("model_endpoints") or []):
            raise Unresolvable(f"this Worker may not reach {url!r}")
        return {"endpoint": url, "secret": None}
    return {"endpoint": None, "secret": None}


def resolve(target: dict, cfg: dict[str, Any]) -> Any:
    """The adapter serving ``target`` here, made once per configuration and connection."""
    driver = target.get("driver") if isinstance(target, dict) else None
    spec = {**DRIVERS, **(cfg.get("model_drivers") or {})}.get(driver)
    if spec is None:
        raise Unresolvable(f"this Worker has no model driver {driver!r}")
    conn = connection(target, cfg)
    key = (id(cfg), driver, json.dumps(conn, sort_keys=True))
    with _lock:
        adapter = _adapters.get(key)
        if adapter is None:
            module, _, name = spec.partition(":")
            adapter = _adapters[key] = getattr(importlib.import_module(module), name)(cfg, conn)
    return adapter


def _secret(name: str | None, cfg: dict[str, Any]) -> str | None:
    """A secret by its name in the Worker's ``resource_secrets_file``; never in a state."""
    if name is None:
        return None
    path = cfg.get("resource_secrets_file")
    secrets = json.loads(Path(path).read_text()) if path else {}
    if name not in secrets:
        raise Unresolvable(f"this Worker cannot resolve the secret {name!r}")
    return secrets[name]
