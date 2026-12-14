"""Workspace targets (the Model package's construction, for storage): the executor selects its
backend, the Worker connects to it.

A Workspace executor's state names its ``driver`` and its ``resource``. The resource is the
backend-neutral identity of the external storage: every Worker that serves the executor binds the
same name to the same storage, so a replacement Worker continues where another stopped. Worker
configuration (physical, never in a state)::

    storage:         {resource: directory}                 # driver "filesystem"
    s3:              {resource: {endpoint, bucket, root?, region?, access_key_env, secret_key_env}}
    storage_drivers: {driver: "module:Class"}              # adapters beyond the package's own

One Worker serves executors of several drivers and resources at once. An adapter is
``Class(cfg)`` with ``serves(resource)`` and the ``StorageBackend`` operations.

**No fallback:** a target this Worker cannot resolve (an unknown driver, or a resource its
configuration does not bind for that driver) raises ``Unresolvable``: the call is neither answered
nor recorded, the activation fails and is released, and another Worker (or this one, reconfigured)
serves it. Another backend or resource is never used in its place.
"""

from __future__ import annotations

import importlib
import json
import threading
from typing import Any

DRIVERS = {
    "filesystem": "entelia_workspace.storage:LocalStorage",
    "s3": "entelia_workspace.s3:S3Storage",
}

_lock = threading.Lock()
_adapters: dict[tuple, Any] = {}


class Unresolvable(RuntimeError):
    """This Worker cannot reach the storage the executor selected."""


def resolve(driver: str, resource: str, cfg: dict[str, Any]) -> Any:
    """The adapter serving ``(driver, resource)`` here, made once per configuration (its bindings) and driver."""
    spec = {**DRIVERS, **(cfg.get("storage_drivers") or {})}.get(driver)
    if spec is None:
        raise Unresolvable(f"this Worker has no storage driver {driver!r}")
    key = (id(cfg), driver, json.dumps([cfg.get("storage"), cfg.get("s3")], sort_keys=True, default=str))
    with _lock:
        adapter = _adapters.get(key)
        if adapter is None:
            module, _, name = spec.partition(":")
            adapter = _adapters[key] = getattr(importlib.import_module(module), name)(cfg)
    if not adapter.serves(resource):
        raise Unresolvable(f"this Worker binds no {driver} storage {resource!r}")
    return adapter
