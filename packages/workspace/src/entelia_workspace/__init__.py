"""Workspace (SEL11): scoped file storage; new scoped ends only by the service. The state names the
storage ``resource``; the Worker binds the storage backend (``backend.StorageBackend``)."""

from __future__ import annotations

from typing import Any

from entelia_std import protocol as P
from entelia_std import scope as S
from entelia_std.tool import ToolService, ToolState

from entelia_std import runtime

from .backend import OutOfScope, StorageBackend


class WorkspaceState(ToolState):
    resource: str = ""  # the storage resource, bound to a backend by the Worker
    scopes: list[list] = []  # [end, prefix, mode]


class Workspace(ToolService):
    """Scoped file storage (SEL11). Every end the service reads through has a recorded scope
    ``[end, prefix, mode]`` or none (fail-closed: nothing is done for it). New scoped ends are made
    only by the service itself (``narrow``, ``derive``)."""

    type = "std.workspace"
    State = WorkspaceState
    EFFECT = "idempotent"  # writes and deletes are idempotent; reads take the Tool's one class (SEL4)
    OPS = {"read": "invoke", "list": "invoke", "stat": "invoke", "attach": "invoke", "write": "invoke",
           "delete": "invoke", "narrow": "local", "derive": "local"}
    PARAMS: dict = {}  # the resource and scopes are the provider's, never a caller's

    @staticmethod
    def scope(s: WorkspaceState, via: P.Ref) -> list | None:
        return next((k for k in s.scopes if k[0] == via), None)

    def serve(self, tx: Any, job: dict) -> None:
        req = job["req"]
        if self.OPS[req["op"]] != "local" or self.recorded(tx.state, job) is not None:
            return super().serve(tx, job)
        s = self.scope(tx.state, job["via"])
        if s is None:
            return self.answer(tx, job, P.refused("no_scope"))
        prefix, mode = s[1], s[2]
        if req["op"] == "narrow":
            prefix = S.norm(req.get("prefix"))
            mode = req.get("mode", s[2])
            if prefix is None or not S.within(prefix, s[1]) or mode not in ("r", "rw") \
                    or (mode == "rw" and s[2] != "rw"):
                return self.answer(tx, job, P.refused("beyond_scope"))
        if tx.owns(P.ep(job["via"])):
            self.issue_end(tx, job, tx.state.scopes, [prefix, mode])

    def invoke(self, s: WorkspaceState, job: dict) -> dict:
        req = job["req"]
        scope = self.scope(s, job["via"])
        if scope is None:
            return P.refused("no_scope")
        _, prefix, mode = scope
        if req["op"] == "attach":  # a credential within the scope (H_K, SEL12)
            return P.ok({"resource": s.resource, "prefix": prefix, "mode": mode})
        path = S.norm(req.get("path"))
        if path is None or not S.within(path, prefix):
            return P.refused("out_of_scope")
        store: StorageBackend = runtime.backend("storage", "entelia_workspace.storage:LocalStorage")
        try:
            return self.operate(store, s.resource, prefix, mode, path, req)
        except OutOfScope:
            return P.refused("out_of_scope")

    @staticmethod
    def operate(store: StorageBackend, resource: str, prefix: str, mode: str, path: str, req: dict) -> dict:
        op = req["op"]
        if op == "read":
            text = store.read(resource, prefix, path)
            return P.ok({"text": text}) if text is not None else P.refused("not_found")
        if op == "list":
            return P.ok({"names": store.list(resource, prefix, path)})
        if op == "stat":
            st = store.stat(resource, prefix, path)
            return P.ok(st) if st is not None else P.refused("not_found")
        if mode != "rw":
            return P.refused("read_only")
        if op == "delete":
            return P.ok({"deleted": store.delete(resource, prefix, path)})
        text = req.get("text")
        if not isinstance(text, str):
            return P.refused("bad_request")
        store.write(resource, prefix, path, text)
        return P.ok()
