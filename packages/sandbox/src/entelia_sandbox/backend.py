"""What the Sandbox needs from a runtime (H_K, H_S; SEL12). The attachment is the Workspace's
credential ``{resource, prefix, mode}``; the runtime finds the resource through the same storage
binding as the Workspace's Workers (``storage: {resource: directory}``). The Worker's configuration
binds the runtime (``backends: {sandbox: …}``)."""

from __future__ import annotations

from typing import Any, Protocol


class SandboxBackend(Protocol):
    isolated: bool  # whether it is an isolation boundary (H_S)

    def run(self, argv: list[str], attached: dict | None, tag: Any = None) -> dict:
        """``{exit, stdout, stderr}``; the run's view of the files is the attached scope only."""
        ...
