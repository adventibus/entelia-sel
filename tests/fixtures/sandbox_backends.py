"""The Sandbox's runtimes wrapped for fault injection (``backends.started``)."""

from __future__ import annotations

from typing import Any

from entelia_std import effects
from entelia_sandbox.runtimes import BwrapRuntime, ContainerRuntime, LocalRuntime

from .backends import started


class Held:
    """Logs and holds every start of a command, before the runtime's own (placed first)."""

    def run(self, argv: list[str], attached: dict | None, tag: Any = None) -> dict:
        started(self.cfg, "sandbox", {"argv": argv, "tag": tag, "call_id": effects.current_call_id()})
        return super().run(argv, attached, tag)

    def run_in(self, rid: str, argv: list[str], rel: str, tag: Any = None) -> dict:
        started(self.cfg, "sandbox", {"argv": argv, "tag": tag, "runtime": rid, "call_id": effects.current_call_id()})
        return super().run_in(rid, argv, rel, tag)


class HeldLocal(Held, LocalRuntime):
    pass


class HeldBwrap(Held, BwrapRuntime):
    pass


class HeldContainer(Held, ContainerRuntime):
    pass
