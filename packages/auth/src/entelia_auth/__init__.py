"""Auth (SEL9): principal-bound ends and credential references."""

from __future__ import annotations

import logging

from entelia import Endpoint
from entelia.standard import State, TransitionContext
from entelia_std import authz, credentials, oauth
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.tool import ToolService, ToolState

log = logging.getLogger("entelia_auth")


class Bound(State):
    end: Endpoint  # ours; whoever has the other end is the principal's
    principal: str
    resources: list[str] | None = None  # it may be used for these only; None: for all that ``Allow`` gives


class AuthState(ToolState):
    format: int = 4
    # The trust domain (M2-E): its issuer, policy and credential store, as the Worker's
    # configuration names them (``trust_domains``); "" is the Worker's own. Fixed at initialization.
    domain: str = ""
    admins: list[Endpoint] = []
    bound: list[Bound] = []


class Auth(ToolService[AuthState]):
    """Credential mediation (SEL9): ends bound to a principal, made only by the service
    (``session`` through an admin end, ``derive`` through a bound end); ``acquireCredential``
    answers a credential reference ι, never the secret (H_cred), under ``Allow``."""

    type = "std.auth"
    effect = "idempotent"
    OPS = frozenset({"session", "derive", "acquireCredential"})
    LOCAL = frozenset({"session", "derive"})
    INIT = ("domain", "admins", "bound")
    HISTORY = (*ToolService.HISTORY, "bound")  # a binding goes with its channel

    # Its effects (external-effects.md): a reference issued and never handed out is unguessable and
    # expires, so acquiring again is harmless. The ledger keeps no answer: it holds the reference.
    retain_results = False

    def target(self, s: AuthState, job: Job) -> dict:
        b = self.binding(s, job.via)
        return {"domain": s.domain, "principal": b and b.principal}

    def reachable(self, s: AuthState, job: Job) -> None:
        credentials.domain(s.domain)  # UnknownDomain: no intent, no answer, never another domain

    @staticmethod
    def binding(s: AuthState, via: Endpoint) -> Bound | None:
        return next((b for b in s.bound if b.end == via), None)

    def local(self, ctx: TransitionContext[AuthState], job: Job) -> dict:
        """``session`` (through an admin end) or ``derive`` (through a bound end: the same principal, and at most its
        resources): a new end bound to the principal."""
        s, req, by = ctx.state, job.req, self.binding(ctx.state, job.via)
        if req["op"] == "session":
            principal, within = req.get("principal") if job.via in s.admins else None, None
        else:
            principal, within = (by.principal, by.resources) if by else (None, None)
            asked = req.get("resources")
            if asked is not None:
                if not isinstance(asked, list) or not all(isinstance(r, str) for r in asked):
                    return P.refused("bad_request")
                within = sorted(set(asked) if within is None else set(asked) & set(within))
        if not isinstance(principal, str) or not self.there(ctx, job.via):
            return P.refused("not_allowed")
        mine = ctx.duplicate(job.via)
        s.bound.append(Bound(mine, principal, within))
        return P.ok({"ep": P.ref(mine.dual)})

    def closed(self, s: AuthState, ends: set) -> None:
        super().closed(s, ends)
        s.bound = [b for b in s.bound if b.end not in ends]

    def invoke(self, s: AuthState, job: Job) -> dict:
        b, resource = self.binding(s, job.via), job.req.get("resource")
        if b is None or not isinstance(resource, str):
            return P.refused("unbound")
        if b.resources is not None and resource not in b.resources:
            return P.refused("denied")  # outside what the end was derived for
        cfg = credentials.domain(s.domain)
        if not authz.allow(b.principal, "credential:" + resource, cfg):
            return P.refused("denied")
        try:
            return P.ok({"cred": credentials.issue(resource, b.principal, cfg)})
        except KeyError:
            return P.refused("unknown_resource")
        except oauth.AuthorizationRequired as e:  # the user must consent first (mcp-oauth.md)
            return P.ok({"authorize": e.url})
        except (oauth.OAuthError, OSError) as e:
            log.warning("oauth: %s: %s", resource, e)
            return P.refused("authorization_unavailable")
        except credentials.StoreUnavailable as e:  # a grant not written, or written and never handed out
            log.warning("credential store: %s", e)
            return P.refused("store_unavailable")
