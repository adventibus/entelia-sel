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
    model_services: {name: {endpoint, secret?, ambient?, effect?}}
                    # effect: a stricter class than the driver promises (a backend that acts by itself)
                    # secret: a name in resource_secrets_file; ambient: true lets the adapter use
                    # its SDK's own credential (environment, profile) — only when named here
    model_endpoints: [prefix…]                     # direct endpoints this Worker may reach

**What a request sent again may do** is the adapter's to say, in its class: ``effect``, in SEL's words for Tools.
``read``: the service allows it, with no effect but the answer (it may cost again, and answer otherwise).
``idempotent``: it leaves the same effect as once. ``deduplicated``: the **service** makes the effect of equal
requests once; then the adapter also says ``dedup = {"ttl_ms", "equal", "failed"}``: how long it keeps a
key, what makes two requests equal (and what another body under one key gets), and what a failed answer means (whether
it may have had the effect, and what asking again returns); one of them missing is ``nonrepeatable``. The key is
``effects.current_call_id()``. ``nonrepeatable``: anything else. A driver that says nothing is not loaded.

An adapter is ``Class(cfg, connection)`` with ``connection = {"endpoint", "secret", "ambient"}``
and ``infer(model, request) -> result``. **How it failed** it says by one of three (README §3; model.md §II.6), and
the Model maps them, never guessing: ``NotSent`` (nothing reached the service: a refused connection, a name that
does not resolve), ``Rejected(kind)`` (the service answered that it did nothing: ``too_long``, ``rate_limited``,
``unauthorized``, ``unknown_model``, ``unsupported {what}``, ``rejected {status}``), or ``Unknown`` with its
reason: ``Lost`` (sent, then a timeout, a lost connection, 408 or 5xx) or ``Unreadable`` (status 200 with an answer
that cannot be read). Any other exception after sending counts as ``Unreadable``. Which of these are retried, and
for how long, is the executor's (its committed ``retry_s``), never the adapter's. A credential is used only as the
connection names it: an endpoint target has none. **No fallback:** a target this Worker cannot resolve — an
unknown driver, an unknown service, an endpoint outside its allowed prefixes — raises
``Unresolvable``. The call is then neither answered nor recorded: the activation fails and is
released with a growing retry hint, the reason in the Worker's log, and another Worker (or this one,
reconfigured) serves it. Another backend is never used in its place. A provider's own fallback is asked for
only where the executor's creator allowed it (``fallback``, in the request as the adapter gets it).

An adapter may say ``limits(model) -> {context_tokens, output_tokens, input_parts, tools, streaming}``: what a
creator copies into the executor's ``limits`` when it makes one (never read by the executor itself).
"""

from __future__ import annotations

from entelia_std.runtime import NotHere

import importlib
import json
import threading
import urllib.parse
from typing import TYPE_CHECKING, Any, NamedTuple

from entelia_std import credentials, runtime
from entelia_std.tool import CLASSES, NotSent, Rejected, Unknown, stricter

if TYPE_CHECKING:
    from . import ModelBackend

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

class Promise(NamedTuple):
    effect: str
    dedup_ttl_ms: int | None = None


_lock = threading.Lock()
_adapters: dict[tuple, Any] = {}


class Unresolvable(NotHere):
    """This Worker cannot reach the target the executor selected."""


class Lost(Unknown):
    """Sent, then a timeout, a lost connection, 408 or 5xx: the service may have acted, and the failure may pass."""


class Unreadable(Unknown):
    """Status 200 with an answer that cannot be read as a result: the service may have acted; asking again would
    not make it readable."""


__all__ = ["NotSent", "Rejected", "Unknown", "Lost", "Unreadable", "Unresolvable", "Promise"]


def rejected(status: int, said: str = "") -> Rejected:
    """The kind of an error status the service answered without acting (model.md §II.6)."""
    told = said.lower()
    if status == 429:
        return Rejected("rate_limited")
    if status in (401, 403):
        return Rejected("unauthorized")
    if status == 413 or status == 400 and any(w in told for w in ("too long", "context length", "context_length",
                                                                   "maximum context", "too many tokens")):
        return Rejected("too_long")
    if status == 404:
        return Rejected("unknown_model")
    return Rejected("rejected", status=status)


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


def load(driver: Any, cfg: dict[str, Any]) -> type[ModelBackend]:
    spec = {**DRIVERS, **(cfg.get("model_drivers") or {})}.get(driver)
    if spec is None:
        raise Unresolvable(f"this Worker has no model driver {driver!r}")
    module, _, name = spec.partition(":")
    adapter = getattr(importlib.import_module(module), name)
    if getattr(adapter, "effect", None) not in CLASSES:
        raise Unresolvable(f"the model driver {driver!r} ({spec}) does not say what a request sent again may do: effect, one of {CLASSES}")
    return adapter


def promise(target: dict, cfg: dict[str, Any]) -> Promise:
    """What this Worker's driver and its operator say of ``target``."""
    adapter = load(target.get("driver"), cfg)
    service = (cfg.get("model_services") or {}).get(target.get("service")) or {}
    said = getattr(adapter, "dedup", None) or {}
    known = isinstance(said.get("ttl_ms"), int) and all(isinstance(said.get(f), str) and said[f] for f in ("equal", "failed"))
    effect = "nonrepeatable" if adapter.effect == "deduplicated" and not known else adapter.effect
    asked = service.get("effect", "read")
    if asked not in CLASSES:
        raise Unresolvable(f"model_services.{target['service']}.effect is one of {CLASSES}, not {asked!r}")
    return Promise(stricter(effect, asked), said["ttl_ms"] if effect == "deduplicated" else None)


def promises(cfg: dict[str, Any]) -> list[Promise]:
    """Of every driver and service named in ``cfg``. Raises for a driver that promises nothing."""
    targets = [{"driver": d} for d in {**DRIVERS, **(cfg.get("model_drivers") or {})}]
    stated = [{"driver": "scripted", "service": n} for n, c in (cfg.get("model_services") or {}).items() if "effect" in (c or {})]
    return [promise(t, cfg) for t in targets + stated]


def resolve(target: dict, cfg: dict[str, Any]) -> Any:
    """The adapter serving ``target`` here, made once per configuration and connection."""
    driver = target.get("driver") if isinstance(target, dict) else None
    made = load(driver, cfg)
    conn = connection(target, cfg)
    key = (id(cfg), runtime.generation(), driver, json.dumps(conn, sort_keys=True))
    with _lock:
        got = _adapters.get(key)       # (the configuration, kept alive with its entry so that its id is no other's; the adapter)
        if got is not None and got[0] is cfg:
            return got[1]
        adapter = made(cfg, conn)
        _adapters[key] = (cfg, adapter)
    return adapter


def _secret(name: str | None, cfg: dict[str, Any]) -> str | None:
    """A secret by its name in the Worker's credential store; never in a state."""
    if name is None:
        return None
    value = credentials.secret(name, cfg)
    if value is None:
        raise Unresolvable(f"this Worker cannot resolve the secret {name!r}")
    return value
