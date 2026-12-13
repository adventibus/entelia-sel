"""Model (SEL16): inference as a read-only Tool. The request and result are the inference contract
(``protocol``), the same for every backend. The executor selects its backend: its state names the
``target`` (driver and service or endpoint), the ``model`` and its ``options``; the Worker running it
connects (``targets``: its configuration's services, adapters and secrets; no fallback). One Model
Worker serves executors on different backends."""

from __future__ import annotations

import hashlib
import json
from typing import Protocol

from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std import scope as S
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
        if "ref" in req:  # a request by reference (agent.md §5.5a): read, scoped and digest-checked
            req = staged(req["ref"])
            if "refused" in req:
                return req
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


def staged(ref: object) -> dict:
    """The request a reference names: ``{cred: {resource, prefix, mode}, path, digest}``, read
    through the Worker's storage backend within the attachment credential (W3, H_K), the content's
    digest checked. A refusal, or the request."""
    if not isinstance(ref, dict) or not isinstance(ref.get("cred"), dict) or not isinstance(ref.get("digest"), str):
        return P.refused("bad_request")
    cred, path = ref["cred"], S.norm(ref.get("path"))
    prefix = S.norm(cred.get("prefix"))
    if path is None or prefix is None or not isinstance(cred.get("resource"), str) or not S.within(path, prefix):
        return P.refused("out_of_scope")
    try:  # the storage backend the Worker binds (its configuration names the resource, H_K)
        store = runtime.backend("storage", "entelia_workspace.storage:LocalStorage")
    except ImportError:
        return P.refused("no_storage")
    try:
        text = store.read(cred["resource"], prefix, path)
    except Exception as e:  # noqa: BLE001 — the backend's refusal of a path (its OutOfScope)
        if type(e).__name__ != "OutOfScope":
            raise
        return P.refused("out_of_scope")
    if text is None:
        return P.refused("not_found")
    if hashlib.sha256(text.encode()).hexdigest()[:16] != ref["digest"]:
        return P.refused("digest_mismatch")
    try:
        req = json.loads(text)
    except ValueError:
        return P.refused("bad_request")
    return req if isinstance(req, dict) else P.refused("bad_request")
