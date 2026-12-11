"""The scripted backend: deterministic models for tests and demonstrations. ``echo`` answers the
first user message; other scripts come from the modules the Worker's configuration names
(``model_scripts: [module…]``, each with ``SCRIPTS: {name: function(request) -> result}``). No
script ships here: what a script does is its owner's."""

from __future__ import annotations

import importlib
from typing import Any, Callable

from .protocol import result


def echo(request: dict) -> dict:
    return result(next((m["text"] for m in request["messages"] if m["role"] == "user"), ""))


class ScriptedBackend:
    def __init__(self, cfg: dict[str, Any], conn: dict[str, Any] | None = None) -> None:
        self.scripts: dict[str, Callable[[dict], dict]] = {"echo": echo}
        for module in cfg.get("model_scripts") or []:
            self.scripts.update(importlib.import_module(module).SCRIPTS)

    def infer(self, model: str, request: dict) -> dict:
        script = self.scripts.get(model)
        return script(request) if script else result(f"no model script {model!r}")
