"""Model (SEL16): inference as a read-only Tool. The request and result are the inference contract
(``protocol``), the same for every backend. The executor selects its backend: its state names the
``target`` (driver and service or endpoint), the ``model`` and its ``options``; the Worker running it
connects (``targets``: its configuration's services, adapters and secrets; no fallback). One Model
Worker serves executors on different backends."""

from __future__ import annotations

import logging

from typing import Any, Protocol

from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std.tool import ToolService, ToolState

from . import targets
from .protocol import STOPS, request_error


class ModelBackend(Protocol):
    def infer(self, model: str, request: dict) -> dict: ...
    # optional: the same result, its text given to ``on_delta`` as it is generated
    # def infer_stream(self, model: str, request: dict, on_delta: Callable[[str], None]) -> dict: ...


def poster(stream: Any) -> Any:
    """A request's stream (``{ref, turn}``) as a poster of deltas, if this Worker is configured to
    stream (``stream_url`` and the ``stream_key`` secret); else None. Never a failure."""
    from entelia_std import credentials
    from entelia_std import stream as S
    cfg = runtime.config()
    if not isinstance(stream, dict) or S.session_of(stream.get("ref")) is None or not cfg.get("stream_url"):
        return None
    try:
        key = credentials.secret("stream_key", cfg)
    except Exception:  # noqa: BLE001 — the store unreachable: no stream, the inference is the same
        return None
    return S.Poster(cfg["stream_url"], key, stream["ref"], stream.get("turn")) if key else None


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
        body = {"system": req.get("system", ""), "messages": req["messages"], "tools": req.get("tools", []),
                "options": s.options}
        live = poster(req.get("stream")) if hasattr(backend, "infer_stream") else None
        try:
            out = backend.infer_stream(s.model, body, live.delta) if live else backend.infer(s.model, body)
        except targets.Unavailable as e:
            logging.getLogger("entelia_model").warning("backend unavailable (%s): %s", s.model, str(e)[:500])
            return P.refused("unavailable")
        except targets.BackendError as e:
            logging.getLogger("entelia_model").warning("backend error (%s): %s", s.model, str(e)[:500])
            return P.refused("backend_error")
        finally:
            if live:
                live.end()
        if not isinstance(out, dict) or out.get("stop") not in STOPS:
            logging.getLogger("entelia_model").warning("unusable answer (%s): stop %r", s.model,
                                                       out.get("stop") if isinstance(out, dict) else None)
            return P.refused("backend_error")
        return P.ok(out)
