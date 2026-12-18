"""Model (SEL16): inference as a Tool. The request and result are the inference contract
(``protocol``), the same for every backend. The executor selects its backend: its state names the
``target`` (driver and service or endpoint), the ``model`` and its ``options``; the Worker running it
connects (``targets``: its configuration's services, adapters and secrets; no fallback). One Model
Worker serves executors on different backends."""

from __future__ import annotations

import logging
from typing import Any, Protocol

from entelia.standard import TransitionContext

from entelia_std import decimals, runtime
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.tool import CLASSES, ToolService, ToolState, stricter

from . import targets
from .protocol import STOPS, request_error

log = logging.getLogger("entelia_model")


class ModelBackend(Protocol):
    effect: str  # what a request sent again may do (``targets.Promise``)

    def __init__(self, cfg: dict[str, Any], conn: dict[str, Any]) -> None: ...  # as ``targets.resolve`` makes one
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
    format: int = 3
    target: dict = {"driver": "scripted"}  # which backend: driver, and service or endpoint (targets)
    model: str = "echo"  # the model, by its backend's name for it
    options: dict = {}  # maxTokens, temperature (a backend without one refuses it)
    effect: str = "read"  # what a request sent again may do (``Model.serve_call``); a creator may ask for a stricter class


class Model(ToolService[ModelState]):
    """Inference (SEL16). What a repeated request does, only the driver knows: it says so
    (``targets.Promise``), and nothing is assumed of one that does not.

    The executor keeps the strictest class it has had: its creator's, or any its driver promised before a call.
    So what was promised when a call was made holds for it, on every Worker and with every later driver."""

    type = "std.model"
    effect = "nonrepeatable"  # of the type: the most any driver may need; an executor's own is in its state
    OPS = frozenset({"infer"})
    INIT = ("target", "model", "options", "effect")
    PARAM_SCHEMAS = {"effect": {"type": "string", "enum": list(CLASSES)}}
    PARAMS = {"model": {"type": "string", "maxLength": 64}, "target": targets.TARGET_SCHEMA,
              "options": {"type": "object", "additionalProperties": False,
                          "properties": {"maxTokens": {"type": "integer", "minimum": 1, "maximum": 200000},
                                         "temperature": decimals.SCHEMA}}}

    def check_worker(self, worker: runtime.StdWorker) -> None:
        if any(promise.effect != "read" for promise in targets.promises(worker.cfg)):
            super().check_worker(worker)

    def check(self, before: ModelState | None, after: ModelState) -> bool:
        return super().check(before, after) and after.effect in CLASSES \
            and (before is None or stricter(before.effect, after.effect) == after.effect)

    def class_of(self, s: ModelState) -> str:
        return s.effect

    def serve_call(self, ctx: TransitionContext[ModelState], job: Job) -> None:
        s = ctx.state
        if job.req["op"] == "infer" and self.entry(s, job) is None:
            s.effect = stricter(s.effect, targets.promise(s.target, runtime.config()).effect)
        super().serve_call(ctx, job)

    def dedup_ttl_ms(self, s: ModelState) -> int | None:
        return targets.promise(s.target, runtime.config()).dedup_ttl_ms

    def target(self, s: ModelState, job: Job) -> dict:
        return {"target": s.target, "model": s.model}

    def identified(self, req: dict) -> dict:
        return {k: v for k, v in req.items() if k != "stream"}  # where its text is shown as it comes

    def shown(self, req: dict) -> dict:
        return {"op": req["op"]}  # a conversation is not kept a second time

    retain_results = False

    def reachable(self, s: ModelState, job: Job) -> None:
        targets.resolve(s.target, runtime.config())  # Unresolvable: no intent, no answer

    def invoke(self, s: ModelState, job: Job) -> dict:
        req = job.req
        why = request_error(req)
        if why is not None:
            return P.refused(why)
        backend: ModelBackend = targets.resolve(s.target, runtime.config())
        body = {"system": req.get("system", ""), "messages": req["messages"], "tools": req.get("tools", []),
                "options": s.options}
        stream = getattr(backend, "infer_stream", None)  # optional (``ModelBackend``)
        live = poster(req.get("stream")) if stream is not None else None
        try:
            out = stream(s.model, body, live.delta) if stream is not None and live else backend.infer(s.model, body)
        except targets.BackendError as e:
            log.warning("backend error (%s): %s", s.model, str(e)[:500])
            return P.refused("backend_error")
        finally:
            if live:
                live.end()
        if not isinstance(out, dict) or out.get("stop") not in STOPS:
            log.warning("unusable answer (%s): stop %r", s.model, out.get("stop") if isinstance(out, dict) else None)
            return P.refused("backend_error")
        return P.ok(out)
