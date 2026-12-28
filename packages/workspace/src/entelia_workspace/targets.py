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

**The resource's own identity** (gate 42): a storage carries its name at its root, in
``.entelia-resource`` (``{"resource": name}``), written once by the deployment tool (``stamp``).
A Worker serves ``resource`` only from a storage that says it is ``resource``. Two Workers that
reach it by different addresses serve the same executor. A Worker whose binding reaches another
storage, or an unstamped one, refuses it: it never serves what is merely configured under the name.
The entry is the deployment's, not the users': the Workspace neither shows it nor lets it be
touched.

**No fallback:** a target this Worker cannot resolve (an unknown driver, or a resource its
configuration does not bind for that driver) raises ``Unresolvable``: the call is neither answered
nor recorded, the activation fails and is released, and another Worker (or this one, reconfigured)
serves it. Another backend or resource is never used in its place.
"""

from __future__ import annotations

from entelia_std import runtime
from entelia_std.runtime import NotHere

import importlib
import json
import threading
from typing import Any

from . import parts

DRIVERS = {
    "filesystem": "entelia_workspace.storage:LocalStorage",
    "s3": "entelia_workspace.s3:S3Storage",
}

_lock = threading.Lock()
_adapters: dict[tuple, Any] = {}
_proven: set[tuple] = set()

MARKER = ".entelia-resource"
OWN = "/" + parts.STAGE.strip("/").split("/")[0]       # ``/.entelia``: the Workspace's own place (staged parts inside)
HIDDEN = ("/" + MARKER, OWN)  # the deployment's own, never a user's path (workspace.md §9)


def hidden(path: str) -> bool:
    """The identity entry, the Workspace's own place (what is being written in parts is inside it), or below them:
    never a user's path, never listed."""
    return any(path == h or path.startswith(h + "/") for h in HIDDEN)


def identity(adapter: Any, resource: str) -> str | None:
    """The name the storage bound here as ``resource`` gives itself, or None (unstamped, unreadable)."""
    try:
        data = adapter.read_bytes(resource, "/", "/" + MARKER)
        found = json.loads(data).get("resource") if data is not None else None
    except ValueError:
        return None
    return found if isinstance(found, str) else None


def stamp(adapter: Any, resource: str) -> None:
    """The deployment tool's: gives the storage bound as ``resource`` that identity, once. A
    storage that already says it is another resource is never renamed."""
    adapter.create(resource, "/", "/" + MARKER, json.dumps({"resource": resource}))
    found = identity(adapter, resource)
    if found != resource:
        raise ValueError(f"the storage bound as {resource!r} is {found!r}")


class Unresolvable(NotHere):
    """This Worker cannot reach the storage the executor selected."""


def facts(driver: str) -> Any:
    """The class of the driver's backend, whose attributes are its declared facts (backend.py), the same on every
    Worker that has the package; None for a Worker's own driver, which declares nothing here."""
    spec = DRIVERS.get(driver)
    if spec is None:
        return None
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)


def resolve(driver: str, resource: str, cfg: dict[str, Any]) -> Any:
    """The adapter serving ``(driver, resource)`` here, made once per configuration (its bindings) and driver."""
    spec = {**DRIVERS, **(cfg.get("storage_drivers") or {})}.get(driver)
    if spec is None:
        raise Unresolvable(f"this Worker has no storage driver {driver!r}")
    key = (id(cfg), runtime.generation(), driver, json.dumps([cfg.get("storage"), cfg.get("s3")], sort_keys=True, default=str))
    with _lock:
        got = _adapters.get(key)       # (the configuration, kept alive with its entry so that its id is no other's; the adapter)
        if got is not None and got[0] is cfg:
            adapter = got[1]
        else:
            module, _, name = spec.partition(":")
            adapter = getattr(importlib.import_module(module), name)(cfg)
            _adapters[key] = (cfg, adapter)
    if not adapter.serves(resource):
        raise Unresolvable(f"this Worker binds no {driver} storage {resource!r}")
    if (key, resource) not in _proven:  # once per binding: the storage behind it says who it is
        found = identity(adapter, resource)
        if found != resource:
            raise Unresolvable(f"the {driver} storage this Worker binds as {resource!r} is "
                               f"{'unstamped' if found is None else repr(found)}")
        with _lock:
            _proven.add((key, resource))
    return adapter
