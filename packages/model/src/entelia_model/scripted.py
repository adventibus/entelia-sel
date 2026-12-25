"""The scripted backend: deterministic models for tests and demonstrations. ``echo`` answers the
first user message; other scripts come from the modules the Worker's configuration names
(``model_scripts: [module…]``, each with ``SCRIPTS: {name: function(request) -> result}``). No
script ships here: what a script does is its owner's. A script gets and gives Python values. The answer names the
script that gave it as its ``model``, unless the script names one itself."""

from __future__ import annotations

import importlib
from typing import Any, Callable

from entelia_std import decimals

from .protocol import result, user_texts


def echo(request: dict) -> dict:
    return result(next(("".join(user_texts(m)) for m in request["messages"] if m["role"] == "user"), ""))


class ScriptedBackend:
    effect = "read"  # a script: nothing outside

    @staticmethod
    def limits(model: str) -> dict:
        return {"context_tokens": None, "output_tokens": None, "input_parts": ["text"], "tools": True, "streaming": True}

    def __init__(self, cfg: dict[str, Any], conn: dict[str, Any] | None = None) -> None:
        self.scripts: dict[str, Callable[[dict], dict]] = {"echo": echo}
        for module in cfg.get("model_scripts") or []:
            self.scripts.update(importlib.import_module(module).SCRIPTS)

    def infer(self, model: str, request: dict) -> dict:
        script = self.scripts.get(model)
        out = decimals.of(script(decimals.plain(request))) if script else result(f"no model script {model!r}")
        if isinstance(out, dict) and out.get("model") is None:
            out["model"] = model
        return out

    def infer_stream(self, model: str, request: dict, on_delta: Callable[[str], None]) -> dict:
        """The script's answer, its text given in pieces as a model's would be."""
        out = self.infer(model, request)
        text = out.get("text") or "" if isinstance(out, dict) else ""
        for i in range(0, len(text), 8):
            on_delta(text[i:i + 8])
        return out
