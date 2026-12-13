"""Auth (SEL9): principal-bound ends and credential references."""

from __future__ import annotations

from typing import Any

from entelia import Endpoint
from entelia_std import authz, credentials
from entelia_std import protocol as P
from entelia import ABSENT, transition
from entelia_std.tool import ToolService, ToolState, first


class AuthState(ToolState):
    admins: list[Endpoint] = []
    bound: list[list] = []  # [end, principal]


class Auth(ToolService):
    KEPT = ("bound",)  # a binding stays when its end comes back and the channel closes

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

    @transition(moves={"work": [("accepted", ABSENT)], "record": [(ABSENT, "done")]},
                when=lambda g: first(g, "accepted") is not None)
    def bind_end(self, tx: Any) -> None:
        """``session`` (through an admin end) or ``derive`` (through a bound end): a new end bound
        to the principal, made by the service and recorded with it."""
        job = first(tx, "accepted")
        tx.state.work.remove(job)
        job = {k: job[k] for k in ("via", "key", "req")}
        req = job["req"]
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
