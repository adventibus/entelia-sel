"""Model (SEL16): inference as a read-only Tool. The request and result are the inference contract
(``protocol``), the same for every backend. The executor selects its backend: its state names the
``target`` (driver and service or endpoint), the ``model`` and its ``options``; the Worker running it
connects (``targets``: its configuration's services, adapters and secrets; no fallback). One Model
Worker serves executors on different backends."""

from __future__ import annotations

from typing import Protocol

from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std.tool import ToolService, ToolState

from . import targets
from .protocol import STOPS, request_error


class ModelBackend(Protocol):
    def infer(self, model: str, request: dict) -> dict: ...


class ModelState(ToolState):
    target: dict = {"driver": "scripted"}  # which backend: driver, and service or endpoint (targets)
    model: str = "echo"  # the model, by its backend's name for it
    options: dict = {}  # e.g. maxTokens


class Model(ToolService):
    """Inference (SEL16): read-only, invoked in the reading commit."""

    type = "std.model"
    State = ModelState
    EFFECT = "read"
    OPS = {"infer": "invoke"}
    PARAMS = {"model": {"type": "string", "maxLength": 64}, "target": targets.TARGET_SCHEMA,
              "options": {"type": "object", "additionalProperties": False,
                          "properties": {"maxTokens": {"type": "integer", "minimum": 1, "maximum": 200000}}}}

    def invoke(self, s: ModelState, job: dict) -> dict:
        req = job["req"]
        why = request_error(req)
        if why is not None:
            return P.refused(why)
        backend: ModelBackend = targets.resolve(s.target, runtime.config())  # Unresolvable: no answer
        try:
            out = backend.infer(s.model, {"system": req.get("system", ""), "messages": req["messages"],
                                          "tools": req.get("tools", []), "options": s.options})
        except targets.BackendError:
            return P.refused("backend_error")
        if not isinstance(out, dict) or out.get("stop") not in STOPS:
            return P.refused("backend_error")
        return P.ok(out)
