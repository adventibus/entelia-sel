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
import time
from pathlib import Path
from typing import Any, Sequence

from entelia.client import ExposureClient
from entelia.codec import decode_typed
from entelia.errors import EnteliaError
from entelia.worker import ActivationOver, Backoff, Worker, current

from . import lock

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


def current_commit() -> tuple[int | None, int | None]:
    """``(x, n)``: the commit the calling computation is for."""
    ctx = current()
    return (ctx.right, getattr(ctx, "n", None)) if ctx is not None else (None, None)


_client: contextvars.ContextVar[Any] = contextvars.ContextVar("entelia_std_client", default=None)


def committed_generation(x: int | None, n: int | None) -> int | None:
    """The generation the applied commit ``(x, n)`` was made in. A restore that removed it has ended
    this activation (``ActivationOver``). None if the Engine does not say now."""
    client = _client.get()
    if client is None or x is None or n is None:
        return None
    try:
        o = client.outcome(x, n)
    except EnteliaError:
        return None
    if o.status == "rolled_back":
        raise ActivationOver("a restore removed the commit this invocation was intended by")
    return o.generation


def executor() -> str | None:
    """The executor the calling activation runs, else ``None`` (outside any Worker)."""
    ctx = current()
    return ctx.executor if ctx is not None else None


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


def backend(kind: str, default: str, cfg: dict[str, Any] | None = None) -> Any:
    """The backend the calling Worker binds for ``kind``: its configuration's (``cfg``, else the
    Worker's) ``backends: {kind: "module:Class"}``, else ``default``; made once per configuration,
    from it. A program names only the interface it needs; which implementation runs, and over
    which external resources, is the Worker's (docs/spec/programs.md §1.3)."""
    cfg = config() if cfg is None else cfg
    spec = (cfg.get("backends") or {}).get(kind, default)
    with _lock:
        b = _backends.get((id(cfg), kind))
        if b is None:
            module, _, name = spec.partition(":")
            b = _backends[(id(cfg), kind)] = getattr(importlib.import_module(module), name)(cfg)
    return b


class InvocationFailed(Exception):
    """An invocation started and raised: its external effect is unknown."""


class NotHere(RuntimeError):
    """This Worker cannot serve the call: the backend its executor selected is not reachable or not
    resolvable here. No answer and nothing recorded; another Worker (or this one, reconfigured)
    serves it. Every package's ``Unresolvable`` is one."""


class Transient(RuntimeError):
    """A backend failure expected to pass (rate limits, overload, timeouts, lost connections):
    the call is tried again later, never answered for it and never counted as a defect. A package
    may raise it; ``transient`` also recognizes the standard library's and httpx's forms."""


TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504, 529}  # 529: overloaded (Anthropic)


def transient(error: BaseException) -> bool:
    """Whether ``error`` is a transient backend failure (``Transient``, a timeout, a lost or
    refused connection, or an HTTP status in ``TRANSIENT_STATUS``)."""
    import urllib.error
    if isinstance(error, (Transient, TimeoutError, ConnectionError)):
        return True
    if isinstance(error, urllib.error.HTTPError):
        return error.code in TRANSIENT_STATUS
    if isinstance(error, urllib.error.URLError):
        return True
    try:
        import httpx
    except ImportError:  # pragma: no cover - httpx is a dependency of every Worker
        return False
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in TRANSIENT_STATUS
    return isinstance(error, httpx.TransportError)


_transients: dict[str, int] = {}


def wait_transient(key: Any, error: BaseException) -> None:
    """Backs off before a transient failure of ``key`` is tried again (doubling, at most 30 s
    on this Worker), and logs it. Nothing is counted toward ``FAILURES``."""
    k = json.dumps(key, sort_keys=True, default=str)
    with _lock:
        n = _transients[k] = min(_transients.get(k, 0) + 1, 16)
        if len(_transients) > 4096:  # bounded: the oldest marks go first
            for old in list(_transients)[:1024]:
                _transients.pop(old, None)
    _log.warning("transient failure (attempt %d), tried again: %s: %s", n, type(error).__name__, error)
    time.sleep(min(0.5 * 2 ** (n - 1), 30.0))


def succeeded(key: Any) -> None:
    """Clears the failure counts of ``key`` once it succeeded."""
    k = json.dumps(key, sort_keys=True, default=str)
    with _lock:
        _transients.pop(k, None)
        _failures.pop(k, None)


FAILURES = 3  # failed attempts of one repeatable call on this Worker before it is answered refused
_failures: dict[str, int] = {}
_log = logging.getLogger("entelia_std.runtime")


def failed_again(key: Any, error: BaseException) -> bool:
    """Counts a repeatable invocation that raised (not ``NotHere``) on this Worker: True while it
    may be tried again, False once it has failed ``FAILURES`` times. The defect is then logged with
    its traceback for the operator, and the caller answers it refused, so that one bad request
    never holds its executor's later calls behind it for good. Repeating, or not repeating, such a
    call loses nothing: it is read, idempotent or deduplicated."""
    k = json.dumps(key, sort_keys=True, default=str)
    with _lock:
        n = _failures[k] = _failures.get(k, 0) + 1
        if n >= FAILURES:
            _failures.pop(k, None)
        if len(_failures) > 4096:  # bounded: the oldest marks go first
            for old in list(_failures)[:1024]:
                _failures.pop(old, None)
    if n < FAILURES:
        _log.warning("invocation failed (%d of %d): %s: %s", n, FAILURES, type(error).__name__, error)
        time.sleep(min(0.2 * 2 ** n, 2.0))  # backoff before the activation is given up
        return True
    _log.error("invocation failed %d times, answered refused(program_error): %s", n, key,
               exc_info=(type(error), error, error.__traceback__))
    return False


_health: dict[str, dict] = {}  # worker → its last report


def report_health(worker: str, cfg: dict[str, Any], part: str, trouble: dict | None) -> None:
    """The Worker's health report: for each ``part`` the trouble it has, or None. Logged when it
    changes, and written to ``<health_dir>/<worker>.json`` if the configuration names a directory (a
    ``/`` of the name, as a per-version credential's Workers have, is a ``_`` there)."""
    with _lock:
        report = _health.setdefault(worker, {})
        if part in report and report[part] == trouble:
            return
        report[part] = trouble
        text = json.dumps({"worker": worker, "ok": not any(report.values()), **report})
    if trouble:
        log.error("%s: %s", part, trouble)
    if cfg.get("health_dir"):
        d = Path(cfg["health_dir"])
        d.mkdir(parents=True, exist_ok=True)
        name = worker.replace("/", "_")
        tmp = d / f".{name}.part"
        tmp.write_text(text)
        tmp.replace(d / f"{name}.json")


_STARTED = object()


class OtherFormat(Exception):
    """A state this code does not read: its system is not touched."""


def activation_live() -> None:
    """Returns if the calling activation still holds its right with enough of its lease left,
    else raises the SDK's ``ActivationOver``: an ended activation starts no invocation (H_NR 3).

    The supported path (docs/verification/conformance.md, H_NR): a leased right, and an invocation
    started only while at least ``nr_lease_margin_ms`` (default: a third of the lease, one renewal
    period) of the lease is surely left at the Engine. A right whose renewals have failed for that
    long starts nothing: the Engine may already have expired it and offered the executor to another
    Worker. What remains is a start racing an operator's revoke or restore, excluded by the
    operating condition, and the two hosts' clock rates."""
    ctx = current()
    if ctx is None:
        return
    if ctx.ended:
        raise ActivationOver("the activation has ended: no invocation")
    margin = config().get("nr_lease_margin_ms", ctx.lease_ms / 3)
    left = ctx.lease_left_ms
    if left < margin:
        raise ActivationOver(f"{left:.0f} ms of the lease surely left, under {margin:.0f}: no invocation")


def started(x: int | None, key: Any) -> bool:
    """Whether ``once(x, key, …)`` was entered on this Worker under the right ``x``."""
    with _lock:
        return (x, json.dumps(key, sort_keys=True)) in _invoked


def once(x: int, key: Any, invoke: Any) -> Any:
    """``invoke()`` at most once for ``(x, key)`` (H_NR 2). The start is marked before it runs, so a
    computation of the same transition again under the same right — after a rejected commit, or
    concurrently — never invokes a second time: it gets the result, or ``InvocationFailed`` if the
    invocation raised or is still running. Entries go when the activation ends: a later activation
    runs under another right, for which the intent is no longer invocable."""
    k = (x, json.dumps(key, sort_keys=True))
    with _lock:
        prior = _invoked.get(k)
        if prior is None:
            _invoked[k] = _STARTED
    if prior is _STARTED or isinstance(prior, InvocationFailed):
        raise prior if isinstance(prior, InvocationFailed) else InvocationFailed("already started")
    if prior is not None:
        return prior[0]
    try:
        result = invoke()
    except Exception as e:  # noqa: BLE001 — any failure after the start leaves the effect unknown
        failed = InvocationFailed(repr(e))
        with _lock:
            _invoked[k] = failed
        raise failed from e
    with _lock:
        _invoked[k] = (result,)
    return result


def _forget(x: int) -> None:
    with _lock:
        for k in [k for k in _invoked if k[0] == x]:
            del _invoked[k]


class StdWorker(Worker):
    """An SDK Worker with the standard runtime, through the SDK's lifecycle hooks: its own
    configuration for the activations it runs, exposure of run-time executors before their program
    runs (a failure is the activation's: the right is released with the failure hint), and the
    per-right invocation cache dropped when the activation ends.

    **Another format** (docs/operations/formats.md). The first state it is offered that this code does not
    read, or that says no format, ends its work: it takes no executor any more and commits nothing,
    says so in its log and health report, and waits to be stopped (a Worker that exited would be
    started again, and ask again, without end)."""

    def __init__(self, engine: str, programs: Sequence[Any], cfg: dict[str, Any] | None = None, **kw: Any) -> None:
        super().__init__(engine, programs, **kw)
        self.cfg = dict(cfg or {})
        self._bound: set[str] = set()
        token_file = self.cfg.get("exposure_token_file")
        self._exposure = ExposureClient(engine, Path(token_file).read_text().strip()) if token_file else None
        self._refused: str | None = None  # why it hosts nothing
        self._told_to_stop = threading.Event()

    def stop(self) -> None:
        self._told_to_stop.set()
        super().stop()

    def run(self) -> None:
        super().run()
        if self._refused is not None:
            self._told_to_stop.wait()

    def _hold_to_format(self, type_: str, state: Any) -> None:
        if self._refused is not None:
            raise OtherFormat(self._refused)
        why = lock.unreadable(type_, state)
        if why is None:
            return report_health(self.worker_id, self.cfg, "state_format", None)
        self._refused = lock.told(why)
        report_health(self.worker_id, self.cfg, "state_format", {**why, "executor": current().executor, "detail": self._refused})
        super().stop()
        raise OtherFormat(self._refused)

    def on_activation(self, program: Any, data: Any) -> None:
        _worker_config.set(self.cfg)
        _client.set(self.client)
        decoded = decode_typed(data)
        if decoded:
            self._hold_to_format(*decoded)
        alias_of = getattr(program, "alias_of", None)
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
        _client.set(None)


def serve(engine: str, token: str, programs: Sequence[Any], cfg: dict[str, Any] | None = None,
          **kw: Any) -> StdWorker:
    """A Worker for ``programs`` with the standard runtime; call ``run()`` or ``start()``."""
    kw.setdefault("lease_ms", 3000)
    kw.setdefault("wait_ms", 500)
    kw.setdefault("max_activations", 8)
    kw.setdefault("backoff", Backoff(0.02, 0.5))
    kw.setdefault("idle_retry_ms", 300)
    kw.setdefault("error_retry_ms", 300)
    if (cfg or {}).get("package_lock"):  # the system's lock (proposals/package-lifecycle.md §1)
        _hold_to_lock(cfg, programs, kw.get("worker_id") or "worker")
    worker = StdWorker(engine, programs, cfg, token=token, **kw)
    if any(getattr(f, "reserves", False) for p in programs for f in getattr(p, "fragments", ())):  # said at once, not at the first call
        from . import effects
        effects.check_configured(worker.worker_id, worker.cfg)
    return worker


def _hold_to_lock(cfg: dict[str, Any], programs: Sequence[Any], worker: str) -> None:
    """A Worker hosts only locked packages: refused at start, and it exits once the lock no longer
    holds its packages (an upgrade moved it). Its executors then go to Workers of the locked
    version, as after any Worker's loss (their states are committed; nothing is lost)."""
    import os
    import sys

    from entelia import packages as pk

    path, every_s = cfg["package_lock"], float(cfg.get("package_lock_check_s", 2.0))
    types = {getattr(p, "type", None) for p in programs}
    mine = [p for p in pk.installed().values() if p.code and types & set(p.programs)]

    def problems() -> list[str]:
        try:
            return lock.hosting_problems(json.loads(Path(path).read_text()), mine)
        except (OSError, ValueError) as e:
            return [f"the package lock {path}: {e}"]
    bad = problems()
    report_health(worker, cfg, "package_lock", {"detail": "; ".join(bad)} if bad else None)
    if bad:
        sys.exit("entelia-worker: not the system's locked packages: " + "; ".join(bad))

    def watch() -> None:
        while True:
            time.sleep(every_s)
            bad = problems()
            if bad:
                log.warning("leaving: the system's lock no longer holds this Worker's packages: %s", "; ".join(bad))
                os._exit(3)
    threading.Thread(target=watch, name="package-lock", daemon=True).start()
