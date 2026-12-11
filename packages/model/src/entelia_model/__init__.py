"""Model (SEL16): inference as a read-only Tool; its backend is an adapter (scripted or Claude)."""

from __future__ import annotations

from entelia_sel import adapters as A
from entelia_sel import protocol as P
from entelia_sel.tool import ToolService, ToolState

from . import scripts  # noqa: F401  (registers the demonstration scripts)


class ModelState(ToolState):
    script: str = "echo"


class Model(ToolService):
    """Inference (SEL16): read-only, invoked in the reading commit."""

    type = "std.model"
    State = ModelState
    EFFECTS = {"infer": "read"}
    PARAMS = {"script": {"type": "string", "maxLength": 64}}

    def invoke(self, s: ModelState, job: dict) -> dict:
        transcript = job["req"].get("transcript")
        if not isinstance(transcript, list):
            return P.refused("bad_request")
        if s.script == "claude":
            return P.ok(A.claude_model(transcript))
        return P.ok(A.scripted_model(s.script, transcript))
