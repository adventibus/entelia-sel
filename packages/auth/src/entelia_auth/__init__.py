"""Auth (SEL9): principal-bound ends and credential references."""

from __future__ import annotations

from typing import Any

from entelia import Endpoint
import logging

from entelia_std import authz, credentials

runtime_log = logging.getLogger("entelia_auth").warning
from entelia_std import protocol as P
from entelia import ABSENT, transition
from entelia_std.tool import ToolService, ToolState, first


class AuthState(ToolState):
    format: int = 3
    # The trust domain (M2-E): its issuer, policy and credential store, as the Worker's
    # configuration names them (``trust_domains``); "" is the Worker's own. Fixed at initialization.
    domain: str = ""
    admins: list[Endpoint] = []
    bound: list[list] = []  # [end, principal] or [end, principal, resources]: a derived end may be restricted


class Auth(ToolService):
    KEPT = ("bound",)  # a binding stays while its end comes back and the channel closes
    BINDINGS = ("bound",)  # then it is forgotten: nothing can arrive through a closed end

    """Credential mediation (SEL9): ends bound to a principal, made only by the service
    (``session`` through an admin end, ``derive`` through a bound end); ``acquireCredential``
    answers a credential reference ι, never the secret (H_cred), under ``Allow``."""

    type = "std.auth"
    State = AuthState
    EFFECT = "idempotent"
    OPS = {"session": "local", "derive": "local", "acquireCredential": "invoke"}

    # Its effects (external-effects.md): a reference issued and never handed out is unguessable and
    # expires, so acquiring again is harmless. The ledger keeps no answer: it holds the reference.
    retain_results = False

    def target(self, s: AuthState, job: dict) -> dict:
        return {"domain": s.domain, "principal": self.principal(s, job["via"])}

    def reachable(self, s: AuthState, job: dict) -> None:
        credentials.domain(s.domain)  # UnknownDomain: no intent, no answer, never another domain

    @staticmethod
    def principal(s: AuthState, via: P.Ref) -> str | None:
        return next((b[1] for b in s.bound if b[0] == via), None)

    @staticmethod
    def resources(s: AuthState, via: P.Ref) -> list[str] | None:
        """The resources an end may acquire credentials for: ``None`` is every one ``Allow`` gives."""
        return next((b[2] if len(b) > 2 else None for b in s.bound if b[0] == via), None)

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
            within = None
        else:  # derive: the same principal, and at most the resources of the deriving end
            principal = self.principal(tx.state, job["via"])
            within = self.resources(tx.state, job["via"])
            asked = req.get("resources")
            if asked is not None:
                if not isinstance(asked, list) or not all(isinstance(r, str) for r in asked):
                    return self.answer(tx, job, P.refused("bad_request"))
                within = sorted(set(asked) if within is None else set(asked) & set(within))
        if not isinstance(principal, str) or not tx.owns(via):
            return self.answer(tx, job, P.refused("not_allowed"))
        self.issue_end(tx, job, tx.state.bound, [principal] if within is None else [principal, within])

    def invoke(self, s: AuthState, job: dict) -> dict:
        principal = self.principal(s, job["via"])
        resource = job["req"].get("resource")
        if principal is None or not isinstance(resource, str):
            return P.refused("unbound")
        within = self.resources(s, job["via"])
        if within is not None and resource not in within:
            return P.refused("denied")  # outside what the end was derived for
        cfg = credentials.domain(s.domain)
        if not authz.allow(principal, "credential:" + resource, cfg):
            return P.refused("denied")
        from entelia_std import oauth
        try:
            return P.ok({"cred": credentials.issue(resource, principal, cfg)})
        except KeyError:
            return P.refused("unknown_resource")
        except oauth.AuthorizationRequired as e:  # the user must consent first (mcp-oauth.md)
            return P.ok({"authorize": e.url})
        except (oauth.OAuthError, OSError) as e:
            runtime_log(f"oauth: {resource}: {e}")
            return P.refused("authorization_unavailable")
        except credentials.StoreUnavailable as e:  # a grant not written, or written and never handed out
            runtime_log(f"credential store: {e}")
            return P.refused("store_unavailable")
