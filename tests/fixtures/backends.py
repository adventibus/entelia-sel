"""Backends wrapped for fault injection (bound by the tests' Worker configuration): each logs every
start (``<kind>_log``) and holds while a file exists (``<kind>_hold_file``), so a test can kill a
Worker at a chosen boundary and count how often the external effect started."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from entelia_model.scripted import ScriptedBackend
from entelia_sandbox.runtimes import BwrapRuntime, ContainerRuntime, LocalRuntime
from entelia_std import runtime


def started(cfg: dict, kind: str, entry: dict, limit_s: float = 60.0) -> None:
    if cfg.get(f"{kind}_log"):
        with open(cfg[f"{kind}_log"], "a") as f:
            f.write(json.dumps({**entry, "right": runtime.current_right()}) + "\n")
    hold, deadline = cfg.get(f"{kind}_hold_file"), time.monotonic() + limit_s
    while hold and Path(hold).exists() and time.monotonic() < deadline:
        time.sleep(0.05)


class HeldModel(ScriptedBackend):
    def __init__(self, cfg: dict[str, Any], conn: dict[str, Any] | None = None) -> None:
        super().__init__(cfg, conn)
        self.cfg = cfg

    def infer(self, model: str, request: dict) -> dict:
        started(self.cfg, "model", {"steps": len(request["messages"])})
        return super().infer(model, request)


class Held:
    """Logs and holds every start of a command, before the runtime's own (placed first)."""

    def run(self, argv: list[str], attached: dict | None, tag: Any = None) -> dict:
        started(self.cfg, "sandbox", {"argv": argv, "tag": tag})
        return super().run(argv, attached, tag)

    def run_in(self, rid: str, argv: list[str], rel: str, tag: Any = None) -> dict:
        started(self.cfg, "sandbox", {"argv": argv, "tag": tag, "runtime": rid})
        return super().run_in(rid, argv, rel, tag)


class HeldLocal(Held, LocalRuntime):
    pass


class HeldBwrap(Held, BwrapRuntime):
    pass


class HeldContainer(Held, ContainerRuntime):
    pass
