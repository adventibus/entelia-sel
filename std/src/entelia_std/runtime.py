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

from entelia.budget import Budget
from entelia.client import ExposureClient
from entelia.codec import decode_typed
from entelia.errors import EnteliaError, StopWorker, Transient
from entelia.worker import ActivationOver, Backoff, BudgetSpent, Worker, current

from . import bounds, lock

log = logging.getLogger("entelia_std")

_default: dict[str, Any] = {}  # outside any Worker's activation (tools, tests)
_worker_config: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("entelia_std_config", default=None)
# (configuration, kind) → (that configuration, its backend): the entry keeps the configuration alive, so its id is never
# another's while the entry lasts, and a hit is checked to be the very same object (a reused id never gets a stale one)
_backends: dict[tuple[int, str], tuple[dict, Any]] = {}
_lock = threading.Lock()
_configured = 0  # how often ``configure`` changed the default configuration in place


def current_right() -> int | None:
    """The identity ``x`` of the right the calling activation runs under (the SDK's context)."""
    ctx = current()
    return ctx.right if ctx is not None else None


def current_commit() -> tuple[int | None, int | None]:
    """``(x, n)``: the commit the calling computation is for."""
    ctx = current()
    return (ctx.right, getattr(ctx, "n", None)) if ctx is not None else (None, None)


def own_commit(made: Sequence | None) -> tuple[int | None, int | None]:
    """The commit of this activation's own right to read an invocation's generation from (the Engine answers only for
    those): ``made``, the intent's commit, when this activation made it; else this activation's last commit, made after
    the intent (a state that invokes what an earlier activation intended, as the Sandbox's ``EXECUTE`` after its C7a):
    a restore that removed the intent removed that commit too. ``(None, None)`` when this activation has committed
    nothing yet: a restore then ends it (``activation_live``), and the effect tools take the generation from the
    ledger's intents (``effects_admin.reconcile``)."""
    x, n = current_commit()
    if x is None or n is None:
        return None, None
    if made and made[0] == x:
        return made[0], made[1]
    return (x, n - 1) if n > 0 else (None, None)


def committed_generation(x: int | None, n: int | None) -> int | None:
    """The generation the applied commit ``(x, n)`` of this activation's own right was made in (``own_commit``). A
    restore that removed it has ended this activation (``ActivationOver``). None if the Engine does not say now."""
    ctx = current()
    if ctx is None or x is None or n is None:
        return None
    try:
        o = ctx.outcome(x, n)
    except EnteliaError:
        return None
    if o.status == "rolled_back":
        raise ActivationOver("a restore removed the commit this invocation was intended by, or one made after it")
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
    global _configured
    _default.clear()
    _default.update(values)
    with _lock:
        _configured += 1
        for k in [k for k in _backends if k[0] == id(_default)]:
            del _backends[k]


def generation() -> int:
    """Changes whenever ``configure`` changes the default configuration in place: a cache keyed on a configuration's
    identity includes it, so that an object made from the old values is never given for the new ones."""
    return _configured


def backend(kind: str, default: str, cfg: dict[str, Any] | None = None) -> Any:
    """The backend the calling Worker binds for ``kind``: its configuration's (``cfg``, else the
    Worker's) ``backends: {kind: "module:Class"}``, else ``default``; made once per configuration,
    from it. A program names only the interface it needs; which implementation runs, and over
    which external resources, is the Worker's (docs/spec/programs.md §1.3)."""
    cfg = config() if cfg is None else cfg
    spec = (cfg.get("backends") or {}).get(kind, default)
    with _lock:
        got = _backends.get((id(cfg), kind))
        if got is not None and got[0] is cfg:
            return got[1]
        module, _, name = spec.partition(":")
        b = getattr(importlib.import_module(module), name)(cfg)
        _backends[(id(cfg), kind)] = (cfg, b)
    return b


class NotHere(Transient):
    """This Worker cannot serve the call: the backend its executor selected is not reachable or not
    resolvable here. No answer and nothing recorded; another Worker (or this one, reconfigured)
    serves it. Every package's ``Unresolvable`` is one."""


TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504, 529}  # 529: overloaded (Anthropic)


def transient(error: BaseException) -> bool:
    """Whether ``error`` is a transient backend failure (``entelia.errors.Transient``, a timeout, a lost or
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


FAILURES = 3  # attempts of one repeatable call, one after the other, before it is answered refused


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


def commits_left(n: int) -> None:
    """Returns if the calling activation can still make ``n`` commits, else ends it here, as one that has used
    up its budget: the next activation goes on from the last commit."""
    ctx = current()
    if ctx is None or ctx.n == 0:  # the budget never ends an activation before its first commit
        return
    left = ctx.budget_left
    if left["commits"] < n or left["activation_messages"] < 8 * n or left["activation_bytes"] < bounds.commit_bytes():
        raise BudgetSpent(f"fewer than {n} commits left")


class StdWorker(Worker):
    """An SDK Worker with the standard runtime, through the SDK's lifecycle hooks: its own
    configuration for the activations it runs, exposure of run-time executors before their program
    runs (a failure is the activation's: the right is released with the failure hint), and its
    health report in a file for the operator.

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
        self._told_to_stop, self._reporting = threading.Event(), threading.Lock()

    def stop(self) -> None:
        self._told_to_stop.set()
        super().stop()

    def run(self) -> None:
        super().run()
        if self.stopped_by is not None:
            self._told_to_stop.wait()

    def report(self, part: str, trouble: dict[str, Any] | None) -> None:
        """Also in ``<health_dir>/<worker>.json``, if the configuration names a directory (a ``/`` of the name,
        as a per-version credential's Workers have, is a ``_`` there)."""
        with self._reporting:
            same = part in self.reports and self.reports[part] == trouble
            super().report(part, trouble)
            if same or not self.cfg.get("health_dir"):
                return
            d, name = Path(self.cfg["health_dir"]), self.worker_id.replace("/", "_")
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / f".{name}.part"
            tmp.write_text(json.dumps({"worker": self.worker_id, "ok": not any(self.reports.values()), **self.reports}))
            tmp.replace(d / f"{name}.json")

    def _hold_to_format(self, type_: str, state: Any) -> None:
        why, ctx = lock.unreadable(type_, state), current()
        assert ctx is not None              # called in on_activation, where the SDK has set it
        if why is None:
            ctx.report("state_format", None)
            return
        ctx.report("state_format", {**why, "executor": ctx.executor, "detail": lock.told(why)})
        raise StopWorker(lock.told(why))

    def on_activation(self, program: Any, data: Any) -> None:
        _worker_config.set(self.cfg)
        decoded = decode_typed(data)
        if decoded:
            self._hold_to_format(*decoded)
        alias_of = getattr(program, "alias_of", None)
        alias = alias_of(decoded[1]) if alias_of is not None and decoded else None
        if not alias or alias in self._bound or self._exposure is None:
            return
        ctx = current()
        assert ctx is not None              # the SDK sets it for on_activation
        self._exposure.claim(alias, ctx.executor, ctx.worker, ctx.right)
        self._bound.add(alias)
        log.info("bound alias %s to %s", alias, ctx.executor)

    def on_activation_end(self) -> None:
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
    commit = Budget(bytes=bounds.commit_bytes(cfg or {}))  # one commit as large as the Engine takes: ``bounds`` counts on it
    given = kw.pop("budgets", None) or {}
    kw["budgets"] = {t: given.get(t, Budget()).over(commit) for t in {*given, *(p.type for p in programs)}}
    worker = StdWorker(engine, programs, cfg, token=token, **kw)
    if worker.cfg.get("package_lock"):  # the system's lock (proposals/package-lifecycle.md §1)
        _hold_to_lock(worker, programs)
    for p in programs:  # what a Tool needs and this Worker lacks is said at once, not at the first call
        if callable(check := getattr(p, "check_worker", None)):
            check(worker)
    return worker


def _hold_to_lock(worker: StdWorker, programs: Sequence[Any]) -> None:
    """A Worker hosts only locked packages: refused at start, and it exits once the lock no longer
    holds its packages (an upgrade moved it). Its executors then go to Workers of the locked
    version, as after any Worker's loss (their states are committed; nothing is lost)."""
    import os
    import sys

    from entelia import packages as pk

    path, every_s = worker.cfg["package_lock"], float(worker.cfg.get("package_lock_check_s", 2.0))
    types = {getattr(p, "type", None) for p in programs}
    mine = [p for p in pk.installed().values() if p.code and types & set(p.programs)]

    def problems() -> list[str]:
        try:
            return lock.hosting_problems(json.loads(Path(path).read_text()), mine)
        except (OSError, ValueError) as e:
            return [f"the package lock {path}: {e}"]
    bad = problems()
    worker.report("package_lock", {"detail": "; ".join(bad)} if bad else None)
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
