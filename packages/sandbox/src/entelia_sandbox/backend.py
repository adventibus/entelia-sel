"""What the Sandbox needs from a runtime backend (sandbox.md II §8, version 3).

A backend runs commands in one runtime per Sandbox, named by the Sandbox's **creation ID** (``cid``), fixed and
committed before any outside call; every operation is idempotent by it, so a retry or a replacement Worker reaches
the same runtime and never makes a second one. A physical runtime has a **backend ID** (``bid``): a new one each time
the runtime is made again. An operation given a ``bid`` that is not the runtime there raises ``Gone``.

Each backend operation kind is one call, and the Sandbox performs each in its own state: ``ensure`` makes, resumes or
finds the runtime; ``refresh`` pulls the storage's changes into the copy; ``exec`` and ``launch`` run a command (no
pull, no write-back); ``poll`` only reads; ``write_back`` writes the copy's changes back; ``dispose`` removes the
runtime and returns two facts found apart, whether every process is proven ended and what became of the home.

How it fails (README §3): ``NotSent`` (nothing reached it), ``Rejected(kind)`` / ``NotAttachable`` (it did nothing),
``NotWritten`` (a write-back that is known to have written nothing), ``Unknown`` or any other exception (sent, no
usable answer). A backend never decides the control state, an answer
beyond its result and failure kind, a retry, any message or end, the role of an end, or when Entelia commits.

The executor selects the driver; a Worker's configuration may add adapters (``sandbox_drivers: {driver:
"module:Class"}``). A driver's ``describe()`` is the same on every Worker (it is the class's, not the Worker's); a
Worker whose installation gives less raises ``NotHere`` from ``installed()``."""

from __future__ import annotations

from typing import Any, Protocol

from .attachment import NotAttachable

ISOLATION = ("none", "namespaces", "container", "vm")  # least to most
POLICY = ("isolation", "cpu", "memory_mb", "disk_mb", "processes", "command_s", "background_s", "parallel",
          "output_bytes", "copy_bytes", "network")
TIMED = ("idle_ms", "lifetime_ms", "release_retry_ms")    # the Sandbox's own timed settings, never a backend's (§8)


class Gone(NotAttachable):
    """The runtime asked for is not there (or another one is): nothing ran."""

    def __init__(self, message: str) -> None:
        super().__init__(message, "runtime")


class UnknownRun(Exception):
    """No such background run on this runtime (never started here, or pruned)."""


class Unsupported(Exception):
    """The driver does not offer the operation."""


class NotWritten(Exception):
    """A write-back that failed before writing anything: the command's changes stay in the copy, all of them."""


class SandboxBackend(Protocol):
    @classmethod
    def describe(cls) -> dict:
        """``{isolation, connections, modes, proves_ended, background, suspend, release, network, enforces, mount,
        defaults}``: the truth; a limit not in ``enforces`` is not enforced. ``release`` says what ``dispose`` can
        prove: ``home`` (never the processes), ``per_command`` (each command's processes), ``confirmed`` (the whole
        runtime observed absent)."""
        ...

    def installed(self) -> None:
        """Raises ``NotHere`` if this Worker's installation cannot give what ``describe`` says."""
        ...

    def lookup(self, cid: str) -> str | None:
        """The runtime's backend ID; None only when sure that none exists; otherwise raises."""
        ...

    def ensure(self, cid: str, generation: int, attachment: dict | None, policy: dict, create: bool) -> dict | None:
        """``{backend_id, found: created | reused | resumed}``; None if absent and not ``create``. Never two
        runtimes for one ``cid``; a suspended one is resumed."""
        ...

    def refresh(self, bid: str, attachment: dict, policy: dict) -> dict:
        """``{pulled, conflicts, complete}``: the storage's changes pulled into the copy; ``NotAttachable``."""
        ...

    def exec(self, bid: str, argv: list[str], rel: str, env: dict, timeout_s: float, policy: dict) -> dict:
        """``{exit, timed_out, stdout, stderr}``: the command runs at most once, with no pull and no write-back;
        ``NotAttachable`` before it runs; ``Unknown`` once it may have run and its end is not known."""
        ...

    def launch(self, bid: str, run: str, argv: list[str], rel: str, env: dict, timeout_s: float, policy: dict) -> bool:
        """Starts ``run`` detached; idempotent by run ID (False: it was started before)."""
        ...

    def poll(self, bid: str, run: str) -> dict:
        """A read: ``{status: running | lost}`` or ``{status: exited | cancelled, exit, timed_out, stdout, stderr}``,
        or the result kept by ``keep_result``; ``UnknownRun``. It never writes back."""
        ...

    def write_back(self, bid: str, attachment: dict, tag: str | None) -> dict | None:
        """``{written, deleted, not_deleted, conflicts, complete}`` (``rw``, ``copy``; else None), conditional and
        convergent; ``NotWritten`` when nothing was written; ``Unknown`` (or any other exception) when a write may
        have landed."""
        ...

    def keep_result(self, bid: str, run: str, result: dict) -> None:
        """Keeps a background run's synced result beside it."""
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
        """Stops the runtime's processes, its files kept; returns only once the stop is checked (else ``Unknown``);
        ``Unsupported``."""
        ...

    def dispose(self, cid: str, keep_data: bool, call_ids: list[str]) -> dict:
        """Kills the known runs, removes the runtime and its home (``keep_data``: its files moved aside first):
        ``{processes: ended | unconfirmed, home: deleted | kept | None, data: str | None}``, each fact found on its
        own. A runtime whose absence cannot be observed raises ``Unknown`` with its home untouched."""
        ...

    def unwritten(self, bid: str, attachment: dict | None) -> bool:
        """Whether the runtime's copy holds changes a later write-back would make."""
        ...


def effective(described: dict, policy: dict) -> dict:
    """The policy in force: each field the creator left null is the driver's stated default."""
    return {**described["defaults"], **{k: v for k, v in policy.items() if v is not None}}


def unenforceable(described: dict, policy: dict, mode: str, connection: str | None, timed: dict | None = None,
                  data: str | None = None) -> str | None:
    """The name of the first committed choice the driver's published capabilities can never meet, else None
    (sandbox.md §9: ``unsupported_policy {name}``). The timed settings are the Sandbox's, but suspending is the
    backend's: ``idle_ms``, and a ``lifetime_ms`` of a standalone runtime whose data is kept, need ``suspend``."""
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
    timed = timed or {}
    if timed.get("idle_ms") is not None and not described.get("suspend"):
        return "idle_ms"
    if timed.get("lifetime_ms") is not None and mode == "standalone" and data != "disposable" and not described.get("suspend"):
        return "lifetime_ms"
    return None


def check_policy(policy: Any) -> dict:
    """The policy as a plain dict of its fields."""
    return {name: getattr(policy, name, None) for name in POLICY}
