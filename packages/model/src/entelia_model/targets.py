"""Model targets (sel-target.md §6.0; programs.md §1.3): the executor selects its backend, the
Worker connects to it.

A Model executor's ``target`` is one of

- ``{"driver": d, "service": name}``: a named service of the Worker's configuration;
- ``{"driver": d, "endpoint": url}``: a direct address, served only if the Worker's configuration
  allows it (``model_endpoints``: an allowed URL matches on scheme, host and port exactly, and on
  its path as a whole-segment prefix);
- ``{"driver": d}``: a driver that needs no address (``scripted``).

Worker configuration (physical, never in a state)::

    model_drivers:  {driver: "module:Class"}       # adapters beyond the package's own (DRIVERS)
    model_services: {name: {endpoint, secret?, ambient?}}
                    # secret: a name in resource_secrets_file; ambient: true lets the adapter use
                    # its SDK's own credential (environment, profile) — only when named here
    model_endpoints: [prefix…]                     # direct endpoints this Worker may reach

An adapter is ``Class(cfg, connection)`` with ``connection = {"endpoint", "secret", "ambient"}``
and ``infer(model, request) -> result``; a response it cannot map to the contract, or an error
status, raises ``BackendError`` (answered ``backend_error``, never repaired); a service it cannot
reach or that does not answer in time raises ``Unavailable`` (answered ``unavailable``). A credential is used only as the
connection names it: an endpoint target has none. **No fallback:** a target this Worker cannot resolve — an
unknown driver, an unknown service, an endpoint outside its allowed prefixes — raises
``Unresolvable``. The call is then neither answered nor recorded: the activation fails and is
released with a growing retry hint, the reason in the Worker's log, and another Worker (or this one,
reconfigured) serves it. Another backend is never used in its place.
"""

from __future__ import annotations

from entelia_std.runtime import NotHere

import importlib
import json
import threading
import urllib.parse
from typing import Any

from entelia_std import credentials

DRIVERS = {
    "scripted": "entelia_model.scripted:ScriptedBackend",
    "anthropic": "entelia_model.claude:ClaudeBackend",
    "openai-compatible": "entelia_model.chat_completions:ChatCompletions",
}

_DRIVER = {"type": "string", "maxLength": 64}
TARGET_SCHEMA = {  # the public initialization parameter (a provider's policy narrows it): one form
    "oneOf": [
        {"type": "object", "required": ["driver", "service"], "additionalProperties": False,
         "properties": {"driver": _DRIVER, "service": {"type": "string", "maxLength": 128}}},
        {"type": "object", "required": ["driver", "endpoint"], "additionalProperties": False,
         "properties": {"driver": _DRIVER, "endpoint": {"type": "string", "maxLength": 512, "pattern": "^https?://"}}},
        {"type": "object", "required": ["driver"], "additionalProperties": False, "properties": {"driver": _DRIVER}},
    ],
}

_lock = threading.Lock()
_adapters: dict[tuple, Any] = {}


class Unresolvable(NotHere):
    """This Worker cannot reach the target the executor selected."""


class BackendError(RuntimeError):
    """The backend answered something the inference contract cannot represent, or an error status."""


class Unavailable(BackendError):
    """The inference service could not be reached or did not answer in time (refused, reset, timed
    out): answered ``unavailable``. Inference only reads, so the answer repeats no effect; the
    caller decides whether to ask again. Without it the call would be retried forever while its
    process is gone."""


def allowed(url: str, prefixes: list[str]) -> bool:
    """``url`` is under one of ``prefixes``: the same scheme, host and port, and a path equal to the
    prefix's or below it at a segment boundary (``https://a.example/v1`` does not allow
    ``https://a.example.evil/…`` or ``https://a.example/v10``)."""
    u = urllib.parse.urlsplit(url)
    if u.username or u.password or u.query or u.fragment or ".." in u.path.split("/"):
        return False
    for prefix in prefixes:
        p = urllib.parse.urlsplit(prefix)
        if (u.scheme, u.hostname, u.port) != (p.scheme, p.hostname, p.port):
            continue
        base = p.path.rstrip("/")
        if u.path.rstrip("/") == base or u.path.startswith(base + "/"):
            return True
    return False


def connection(target: dict, cfg: dict[str, Any]) -> dict[str, Any]:
    """The physical connection for ``target`` under this Worker's configuration."""
    if "service" in target and "endpoint" in target:
        raise Unresolvable("a target names a service or an endpoint, not both")
    if "service" in target:
        svc = (cfg.get("model_services") or {}).get(target["service"])
        if not isinstance(svc, dict):
            raise Unresolvable(f"this Worker has no model service {target['service']!r}")
        return {"endpoint": svc.get("endpoint"), "secret": _secret(svc.get("secret"), cfg),
                "ambient": svc.get("ambient") is True}
    if "endpoint" in target:
        url = target["endpoint"]
        if not isinstance(url, str) or not allowed(url, cfg.get("model_endpoints") or []):
            raise Unresolvable(f"this Worker may not reach {url!r}")
        return {"endpoint": url, "secret": None, "ambient": False}
    return {"endpoint": None, "secret": None, "ambient": False}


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
    """A secret by its name in the Worker's credential store; never in a state."""
    if name is None:
        return None
    value = credentials.secret(name, cfg)
    if value is None:
        raise Unresolvable(f"this Worker cannot resolve the secret {name!r}")
    return value
