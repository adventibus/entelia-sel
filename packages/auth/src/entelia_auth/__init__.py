"""Auth (SEL9): principal-bound ends and credential references."""

from __future__ import annotations

from typing import Any

from entelia import Endpoint
from entelia_std import authz, credentials
from entelia_std import protocol as P
from entelia_std.tool import ToolService, ToolState


class AuthState(ToolState):
    admins: list[Endpoint] = []
    bound: list[list] = []  # [end, principal]


class Auth(ToolService):
    """Credential mediation (SEL9): ends bound to a principal, made only by the service
    (``session`` through an admin end, ``derive`` through a bound end); ``acquireCredential``
    answers a credential reference ι, never the secret (H_cred), under ``Allow``."""

    type = "std.auth"
    State = AuthState
    EFFECT = "idempotent"
    OPS = {"session": "local", "derive": "local", "acquireCredential": "invoke"}

    @staticmethod
    def principal(s: AuthState, via: P.Ref) -> str | None:
        return next((b[1] for b in s.bound if b[0] == via), None)

    def serve(self, tx: Any, job: dict) -> None:
        req = job["req"]
        if self.OPS[req["op"]] != "local" or self.recorded(tx.state, job) is not None:
            return super().serve(tx, job)
        via = P.ep(job["via"])
        if req["op"] == "session":
            principal = req.get("principal") if via in tx.state.admins else None
        else:
            principal = self.principal(tx.state, job["via"])
        if not isinstance(principal, str) or not tx.owns(via):
            return self.answer(tx, job, P.refused("not_allowed"))
        self.issue_end(tx, job, tx.state.bound, [principal])

    def invoke(self, s: AuthState, job: dict) -> dict:
        principal = self.principal(s, job["via"])
        resource = job["req"].get("resource")
        if principal is None or not isinstance(resource, str):
            return P.refused("unbound")
        if not authz.allow(principal, "credential:" + resource):
            return P.refused("denied")
        try:
            return P.ok({"cred": credentials.issue(resource, principal)})
        except KeyError:
            return P.refused("unknown_resource")
