"""The Sandbox's runtimes wrapped for fault injection (``backends.started``)."""

from __future__ import annotations

from typing import Any

from entelia_std import effects
from entelia_sandbox.runtimes import BwrapRuntime, ContainerRuntime, LocalRuntime

from .backends import started


class Held:
    """Logs and holds every start of a command, before the runtime's own (placed first)."""

    def run_in(self, bid: str, argv: list[str], rel: str, env: dict, timeout_s: float, policy: dict) -> dict:
        started(self.cfg, "sandbox", {"argv": argv, "runtime": bid, "call_id": effects.current_call_id()})
        return super().run_in(bid, argv, rel, env, timeout_s, policy)


class HeldLocal(Held, LocalRuntime):
    pass


class HeldBwrap(Held, BwrapRuntime):
    pass


class HeldContainer(Held, ContainerRuntime):
    pass
