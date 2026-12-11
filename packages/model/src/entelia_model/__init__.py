"""Model (SEL16): inference as a read-only Tool. The request and result are the inference contract
(``protocol``), the same for every backend; the state names the ``model`` the backend runs; the
Worker binds the backend (``backends: {model: "entelia_model.claude:ClaudeBackend"}``, default the
scripted one)."""

from __future__ import annotations

from typing import Protocol

from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std.tool import ToolService, ToolState

from .protocol import STOPS, request_error


class ModelBackend(Protocol):
    def infer(self, model: str, request: dict) -> dict: ...


class ModelState(ToolState):
    model: str = "echo"  # the model, by its backend's name for it


class Model(ToolService):
    """Inference (SEL16): read-only, invoked in the reading commit."""

    type = "std.model"
    State = ModelState
    EFFECT = "read"
    OPS = {"infer": "invoke"}
    PARAMS = {"model": {"type": "string", "maxLength": 64}}

    def invoke(self, s: ModelState, job: dict) -> dict:
        req = job["req"]
        why = request_error(req)
        if why is not None:
            return P.refused(why)
        backend: ModelBackend = runtime.backend("model", "entelia_model.scripted:ScriptedBackend")
        out = backend.infer(s.model, {"system": req.get("system", ""), "messages": req["messages"],
                                      "tools": req.get("tools", [])})
        if not isinstance(out, dict) or out.get("stop") not in STOPS:
            return P.refused("backend_error")
        return P.ok(out)
