"""What the Sandbox needs from a runtime backend (sandbox.md II §6, version 2).

A backend runs commands in one runtime per Sandbox, named by the Sandbox's **creation ID** (``cid``), fixed and
committed before any outside call; every operation is idempotent by it, so a retry or a replacement Worker reaches
the same runtime and never makes a second one. A physical runtime has a **backend ID** (``bid``): a new one each time
the runtime is made again. An operation given a ``bid`` that is not the runtime there raises ``Gone``.

How it fails (README §3): ``NotSent`` (nothing reached it), ``Rejected(kind)`` / ``NotAttachable`` (it did nothing),
``Unknown`` or any other exception (sent, no usable answer). A backend never decides the control state, an answer
beyond its result and failure kind, a retry, any message or end, the role of an end, or when Entelia commits.

The executor selects the driver; a Worker's configuration may add adapters (``sandbox_drivers: {driver:
"module:Class"}``). A driver's ``describe()`` is the same on every Worker (it is the class's, not the Worker's); a
Worker whose installation gives less raises ``NotHere`` from ``installed()``."""

from __future__ import annotations

from typing import Any, Protocol

from .attachment import NotAttachable

ISOLATION = ("none", "namespaces", "container", "vm")  # least to most
POLICY = ("isolation", "cpu", "memory_mb", "disk_mb", "processes", "command_s", "background_s", "parallel",
          "output_bytes", "copy_bytes", "idle_s", "lifetime_s", "network")


class Gone(NotAttachable):
    """The runtime asked for is not there (or another one is): nothing ran."""

    def __init__(self, message: str) -> None:
        super().__init__(message, "runtime")


class UnknownRun(Exception):
    """No such background run on this runtime (never started here, or pruned)."""


class Unsupported(Exception):
    """The driver does not offer the operation."""


class SandboxBackend(Protocol):
    @classmethod
    def describe(cls) -> dict:
        """``{isolation, connections, modes, proves_ended, background, suspend, reclaim, network, enforces, mount,
        defaults}``: the truth; a limit not in ``enforces`` is not enforced."""
        ...

    def installed(self) -> None:
        """Raises ``NotHere`` if this Worker's installation cannot give what ``describe`` says."""
        ...

    def lookup(self, cid: str) -> str | None:
        """The runtime's backend ID; None only when sure that none exists; otherwise raises."""
        ...

    def ensure(self, cid: str, generation: int, attachment: dict | None, policy: dict, create: bool) -> dict | None:
        """``{backend_id, found: created | reused | resumed}``; None if absent and not ``create``. Never two
        runtimes for one ``cid``; a dormant one is resumed."""
        ...

    def exec(self, bid: str, argv: list[str], rel: str, env: dict, timeout_s: float, attachment: dict | None,
             policy: dict, tag: str | None = None) -> dict:
        """``{exit, timed_out, stdout, stderr, changes}``: the command runs at most once; ``NotAttachable`` before
        it runs; ``Unknown`` once it may have run and its outcome or write-back is not known."""
        ...

    def launch(self, bid: str, run: str, argv: list[str], rel: str, env: dict, timeout_s: float,
               attachment: dict | None, policy: dict) -> bool:
        """Starts ``run`` detached; idempotent by run ID (False: it was started before)."""
        ...

    def poll(self, bid: str, run: str, attachment: dict | None, policy: dict, tag: str | None = None) -> dict:
        """``{status: running | lost}`` or ``{status: exited | cancelled, exit, timed_out, stdout, stderr,
        changes}``, written back once (``rw``, ``copy``); ``UnknownRun``."""
        ...

    def alive(self, bid: str, run: str) -> bool:
        """Whether the run's process is still there (a read)."""
        ...

    def cancel(self, bid: str, run: str) -> bool:
        """True if ``run`` was running and is stopped now."""
        ...

    def run_ended(self, bid: str, run: str) -> bool | None:
        """True only with proof that nothing of the run runs any more; None: not provable."""
        ...

    def suspend(self, bid: str) -> None:
        """Stops the runtime's processes, its files kept; ``Unsupported``."""
        ...

    def dispose(self, cid: str) -> bool:
        """Ends every process, then removes the runtime; idempotent (False: nothing was there)."""
        ...

    def unwritten(self, bid: str, attachment: dict | None) -> bool:
        """Whether the runtime's copy holds changes a later write-back would make."""
        ...


def effective(described: dict, policy: dict) -> dict:
    """The policy in force: each field the creator left null is the driver's stated default."""
    return {**described["defaults"], **{k: v for k, v in policy.items() if v is not None}}


def unenforceable(described: dict, policy: dict, mode: str, connection: str | None) -> str | None:
    """The name of the first committed choice the driver's published abilities can never meet, else None
    (sandbox.md §9: ``unsupported_policy {name}``)."""
    if mode not in described["modes"]:
        return "mode"
    if connection is not None and connection not in described["connections"]:
        return "connection"
    if (mode == "standalone") != (connection is None):
        return "connection"
    wanted = policy.get("isolation")
    if wanted is not None and (wanted not in ISOLATION or ISOLATION.index(wanted) > ISOLATION.index(described["isolation"])):
        return "isolation"
    net = policy.get("network")
    if net is not None and net != described["network"]:
        return "network"
    for name in POLICY:
        if name not in ("isolation", "network") and policy.get(name) is not None and name not in described["enforces"]:
            return name
    return None


def check_policy(policy: Any) -> dict:
    """The policy as a plain dict of its fields."""
    return {name: getattr(policy, name, None) for name in POLICY}
