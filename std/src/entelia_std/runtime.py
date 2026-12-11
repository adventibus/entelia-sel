"""Running the standard programs on a Worker (docs/spec/programs.md §1).

``serve(engine, token, programs, config)`` runs an SDK Worker hosting the programs with two
Worker-side obligations the programs rely on:

- **the current right** (H_NR, programs.md §6.2): the identity ``x`` of the right an activation runs
  under, from the SDK's activation context (``current_right()``). A non-repeatable invocation is
  made only under the right that recorded its intent;
- **exposure of run-time executors** (user-api.md §2.2): a program whose state names an alias
  (``alias_of``) is bound to it with the exposure credential, under the executor's current right,
  before it runs (the SDK's ``on_activation`` hook). Identities of spawned
  executors are the Engine's (``at(η, record, step)``), known to the Worker that holds their right.

- **backends** (``backend(kind, default)``): each package names the interface it needs; the Worker's
  configuration binds an implementation and the external resources it uses.

The configuration is per Worker, a JSON file (``config``); secrets stay there or in files it names,
never in committed data.
"""

from __future__ import annotations

import contextvars
import importlib
import json
import logging
import threading
from pathlib import Path
from typing import Any, Sequence

from entelia.client import ExposureClient
from entelia.codec import decode_typed
from entelia.worker import Backoff, Worker, current

log = logging.getLogger("entelia_std")

_default: dict[str, Any] = {}  # outside any Worker's activation (tools, tests)
_worker_config: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("entelia_std_config", default=None)
_backends: dict[tuple[int, str], Any] = {}  # (configuration, kind) → backend
_invoked: dict[tuple, Any] = {}  # (x, key) → result, for the rights of running activations only
_lock = threading.Lock()


def current_right() -> int | None:
    """The identity ``x`` of the right the calling activation runs under (the SDK's context)."""
    ctx = current()
    return ctx.right if ctx is not None else None


def config() -> dict[str, Any]:
    """The configuration of the Worker the calling activation runs on, else the default."""
    cfg = _worker_config.get()
    return cfg if cfg is not None else _default


def setting(name: str) -> Any:
    """A required key of the Worker's configuration."""
    value = config().get(name)
    if value is None:
        raise RuntimeError(f"entelia_std: the Worker configuration has no {name!r}")
    return value


def configure(values: dict[str, Any]) -> None:
    """The default configuration, used outside any Worker (tools and tests)."""
    _default.clear()
    _default.update(values)
    with _lock:
        for k in [k for k in _backends if k[0] == id(_default)]:
            del _backends[k]


def backend(kind: str, default: str) -> Any:
    """The backend the calling Worker binds for ``kind``: its configuration's
    ``backends: {kind: "module:Class"}``, else ``default``; made once per configuration, from it.
    A program names only the interface it needs; which implementation runs, and over which
    external resources, is the Worker's (docs/spec/programs.md §1.3)."""
    cfg = config()
    spec = (cfg.get("backends") or {}).get(kind, default)
    with _lock:
        b = _backends.get((id(cfg), kind))
        if b is None:
            module, _, name = spec.partition(":")
            b = _backends[(id(cfg), kind)] = getattr(importlib.import_module(module), name)(cfg)
    return b


def once(x: int, key: Any, invoke: Any) -> Any:
    """``invoke()`` at most once for ``(x, key)``: a transition computed again under the same right,
    in the same activation, sees the first result (H_NR). Entries go when the activation ends: a
    later activation runs under another right, for which the intent is no longer invocable."""
    k = (x, json.dumps(key, sort_keys=True))
    with _lock:
        if k in _invoked:
            return _invoked[k]
    result = invoke()
    with _lock:
        return _invoked.setdefault(k, result)


def _forget(x: int) -> None:
    with _lock:
        for k in [k for k in _invoked if k[0] == x]:
            del _invoked[k]


class StdWorker(Worker):
    """An SDK Worker with the standard runtime, through the SDK's lifecycle hooks: its own
    configuration for the activations it runs, exposure of run-time executors before their program
    runs (a failure is the activation's: the right is released with the failure hint), and the
    per-right invocation cache dropped when the activation ends."""

    def __init__(self, engine: str, programs: Sequence[Any], cfg: dict[str, Any] | None = None, **kw: Any) -> None:
        super().__init__(engine, programs, **kw)
        self.cfg = dict(cfg or {})
        self._bound: set[str] = set()
        token_file = self.cfg.get("exposure_token_file")
        self._exposure = ExposureClient(engine, Path(token_file).read_text().strip()) if token_file else None

    def on_activation(self, program: Any, data: Any) -> None:
        _worker_config.set(self.cfg)
        alias_of = getattr(program, "alias_of", None)
        decoded = decode_typed(data)
        alias = alias_of(decoded[1]) if alias_of is not None and decoded else None
        if not alias or alias in self._bound or self._exposure is None:
            return
        ctx = current()
        self._exposure.claim(alias, ctx.executor, ctx.worker, ctx.right)
        self._bound.add(alias)
        log.info("bound alias %s to %s", alias, ctx.executor)

    def on_activation_end(self) -> None:
        _forget(current().right)
        _worker_config.set(None)


def serve(engine: str, token: str, programs: Sequence[Any], cfg: dict[str, Any] | None = None,
          **kw: Any) -> StdWorker:
    """A Worker for ``programs`` with the standard runtime; call ``run()`` or ``start()``."""
    kw.setdefault("lease_ms", 3000)
    kw.setdefault("wait_ms", 500)
    kw.setdefault("max_activations", 8)
    kw.setdefault("backoff", Backoff(0.02, 0.5))
    kw.setdefault("idle_retry_ms", 300)
    kw.setdefault("error_retry_ms", 300)
    return StdWorker(engine, programs, cfg, token=token, **kw)
