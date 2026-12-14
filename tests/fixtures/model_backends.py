"""The Model's backend wrapped for fault injection (``backends.started``)."""

from __future__ import annotations

from typing import Any

from entelia_model.scripted import ScriptedBackend

from .backends import started


class HeldModel(ScriptedBackend):
    def __init__(self, cfg: dict[str, Any], conn: dict[str, Any] | None = None) -> None:
        super().__init__(cfg, conn)
        self.cfg = cfg

    def infer(self, model: str, request: dict) -> dict:
        started(self.cfg, "model", {"steps": len(request["messages"])})
        return super().infer(model, request)
