"""What the Sandbox needs from a runtime (H_K, H_S; SEL12; sandbox-runtime-lifecycle.md). The
attachment is the Workspace's credential ``{driver, resource, prefix, mode}``; the runtime reaches the
storage through the same bindings as the Workspace's Workers. The executor selects the runtime's
driver; the Worker's configuration may add adapters (``sandbox_drivers: {driver: "module:Class"}``)."""

from __future__ import annotations

from typing import Any, Protocol


class SandboxBackend(Protocol):
    isolated: bool  # whether it is an isolation boundary (H_S)

    def ensure(self, rid: str, attached: dict) -> bool:
        """The persistent runtime ``rid``, created with the scope if absent (idempotent by id)."""
        ...

    def exec(self, rid: str, argv: list[str], rel: str, attached: dict, tag: Any = None) -> dict:
        """``{exit, stdout, stderr, pulled, conflicts, synced}``; ``NotAttachable`` before running."""
        ...

    def dispose(self, rid: str) -> bool:
        ...

    def launch(self, rid: str, run: str, argv: list[str], rel: str, attached: dict) -> bool:
        """Start ``run`` detached (idempotent by run id); ``NotAttachable`` before anything runs."""
        ...

    def poll(self, rid: str, run: str, attached: dict) -> dict:
        """``{status: running | exited | cancelled | lost | unknown, …}``; an ended run written back once."""
        ...

    def cancel(self, rid: str, run: str) -> bool:
        """True if ``run`` was running and is stopped now."""
        ...

    def ended(self, rid: str, call_id: str) -> bool | None:
        """Whether every process the call started is proven ended (by identity); None: not provable.
        Its processes carry ``ENTELIA_CALL=<call_id>`` in their environment."""
        ...

    def unwritten(self, rid: str) -> bool:
        """Whether the runtime holds changes a later command would write to the storage."""
        ...

    def run(self, argv: list[str], attached: dict | None, tag: Any = None) -> dict:
        """One-shot, nothing kept: ``{exit, stdout, stderr}``."""
        ...
