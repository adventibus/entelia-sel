"""Auth (SEL9; docs/spec/executors/auth.md): ends bound to a principal, and credential references for one resource and
one scope under the trust domain's policy; never the secret (H_cred).

Control states (``step``; auth.md §II.5), one responsibility each, its own on the library (``entelia_std.tool``).
``SERVE`` serves the local calls (``session``, ``derive``, ``grantAdmin``, ``describe``), repeats and the ledger-only
settlement calls (``record_resolution``, ``unsettled``, ``resolver``, the operator's ``resolve``) and routes every other
call to the state of its kind: ``ISSUE`` (``acquireCredential``, ``resolveAuthorization``), ``REFRESH``, ``REVOKE``
against the credential store (``store.py``), ``SETTLE`` (callers' ``reconcile`` and ``check_effect``, and after
``Stop`` the end's lookup rounds). ``RECOVER`` closes the intents a lost activation left; ``ADOPT`` adopts the
operator's resolutions for orphans. After ``Stop`` through an admin end (``stopping``): ``END_CHECK`` lists the
unsettled calls, ``SETTLE`` settles them by the store's evidence in rounds, ``END_OPERATOR`` keeps those the store
could not tell until each is settled, ``ENDING`` gives every end back, ``ENDED`` terminates. The timed duties (the
adoption, the end's back-off, the operator re-check) are each woken by a ``std.wait`` their own state keeps (timing.md
Pattern B); no state rests with a hint. Handlers decide refusals and record; the state functions act."""

from __future__ import annotations

import logging

from entelia import Endpoint
from entelia.standard import HandlerContext, State, TransitionContext, handle, state
from entelia_std import authz, credentials, effects, oauth, resolution, runtime, timing
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.record import Recorded, St
from entelia_std.tool import ADOPT, ADOPTION, RECOVER, SERVE, Resolver, ToolService, ToolState

from .store import AuthStore, Fenced, OutsideUnsupported, ScopeMismatch, ScopeUnsupported, Unknown

log = logging.getLogger("entelia_auth")

ADMINS = 8                  # live admin ends
MADE = 64                   # bound ends derived through one end
LOOKUPS_PER_ROUND = 16      # store lookups in one round of ``stopping``
TEXT = 256                  # the longest principal, resource, scope, reference or call_id
RECHECK_MAX_MS = 3_600_000  # the longest wait between two re-checks of the operator's decisions

SETTLEMENT = frozenset({"check_effect", "record_resolution", "reconcile", "unsettled", "resolver"})
SERVED_ENDING = (SETTLEMENT - {"resolver"}) | {"resolve"}       # A9: what is still served after ``Stop``
ADMIN_OPS = frozenset({"session", "revoke", "grantAdmin", "describe"}) | SETTLEMENT
BOUND_OPS = frozenset({"derive", "acquireCredential", "resolveAuthorization", "refreshCredential", "revoke", "describe"}) | SETTLEMENT
OPERATOR_OPS = SETTLEMENT | {"resolve", "describe"}                # the operator end: settlement only (A16, A17)

ISSUE, REFRESH, REVOKE, SETTLE = "ISSUE", "REFRESH", "REVOKE", "SETTLE"
END_CHECK, END_OPERATOR, ENDING, ENDED = "END_CHECK", "END_OPERATOR", "ENDING", "ENDED"
ENDING_STATES = (END_CHECK, END_OPERATOR, ENDING, ENDED)         # only with ``stopping``
# The state each call ``SERVE`` does not serve itself is served in (auth.md §II.5, routing).
ROUTED = {"acquireCredential": ISSUE, "resolveAuthorization": ISSUE, "refreshCredential": REFRESH, "revoke": REVOKE,
          "reconcile": SETTLE, "check_effect": SETTLE}
ROUND, RECHECK = "round", "recheck"     # the duties of the end's Waits: ``SETTLE``'s back-off, ``END_OPERATOR``'s re-check


class Grant(State):
    resource: str
    scopes: list[str] | None = None         # None: any scope the policy allows for the resource


class Bound(State):
    end: Endpoint                           # ours; whoever has the other end is the principal's
    principal: str
    grants: list[Grant] | None = None       # None: whatever the policy allows
    made: int = 0                           # ends derived through it


class PendingAuth(State):                   # a consent asked, not resolved
    id: str                                 # the store's name of the flow
    end: Endpoint
    principal: str
    resource: str
    scope: str
    url: str                                # where the principal consents (no secret: it is shown to them)


class EndCheck(State):                      # the unsettled calls at the end
    omit_defaults = ("wait_ms", "recheck_ms", "rechecks")
    todo: list[str] = []                    # still to be looked up in the store
    tries: int = 0                          # rounds that found the store unavailable
    operator: list[str] = []                # the store could not say: settled only by someone with the right
    wait_ms: int | None = None              # the due time of the next round (ms, Worker clock): only with ``todo``
    recheck_ms: int | None = None           # the due time of the next ledger re-check: only with ``operator``
    rechecks: int = 0                       # re-checks set so far (each wait doubles)


class AuthState(ToolState):
    omit_defaults = (*ToolState.omit_defaults, "step", "stopping", "operator")
    format: int = 8
    step: str = SERVE                       # the control state (auth.md §II.5)
    stopping: bool = False                  # ``Stop`` came through an admin end (A10)
    # The trust domain (M2-E): its issuer, policy and credential store, as the Worker's configuration names them
    # (``trust_domains``); "" is the Worker's own. Fixed at creation, like everything below that changes an answer.
    domain: str = ""
    credential_ttl_s: int = 3600
    effect: str = "idempotent"              # or "nonrepeatable": from what the store states (auth.md §6)
    admins: list[Endpoint] = []
    bound: list[Bound] = []
    pending: list[PendingAuth] = []
    # The settlement-only end (auth.md §2), given at creation: held in ``resolvers`` as a resolver over every call; it
    # leaves only with its channel.
    operator: Endpoint | None = None
    end_lookups: int = 5                    # rounds of store lookups at the end
    end_retry_ms: int | None = 30_000       # the wait after an unavailable round (doubling); None: one round only
    operator_recheck_ms: int | None = 60_000    # the first wait between ledger re-checks (doubling, at most 1 h); None: none
    ending_check: EndCheck | None = None


def text(x) -> bool:
    return isinstance(x, str) and 0 < len(x) <= TEXT


def grants_form(x) -> bool:
    """``[{resource, scopes?: [str] | null}]``, each resource once."""
    if not isinstance(x, list) or len(x) > MADE:
        return False
    for g in x:
        if not isinstance(g, dict) or not set(g) <= {"resource", "scopes"} or not text(g.get("resource")):
            return False
        sc = g.get("scopes")
        if sc is not None and not (isinstance(sc, list) and all(map(text, sc)) and len(set(sc)) == len(sc)):
            return False
    return len({g["resource"] for g in x}) == len(x)


def well_formed(op: str, req: dict, admin: bool) -> bool:
    """The fields of each request (auth.md §4); ``origin`` may come with any."""
    fields = {"session": ({"principal"}, set()), "derive": (set(), {"grants"}), "grantAdmin": (set(), set()),
              "describe": (set(), set()), "acquireCredential": ({"resource"}, {"scope"}),
              "resolveAuthorization": ({"pending"}, set()), "refreshCredential": ({"cred"}, set()),
              "resolve": ({"call_id"}, set()),
              "revoke": (({"principal"}, {"resource", "outside"}) if admin else ({"cred"}, {"outside"}))}
    if op not in fields:
        return True                         # the settlement operations: the shared Tool checks them
    must, may = fields[op]
    given = set(req) - {"op", "origin"}
    if not must <= given <= must | may or not isinstance(req.get("origin", ""), str):
        return False
    texts = must | (may & {"resource", "scope"})
    return all(text(req[f]) for f in texts if f in req) and isinstance(req.get("outside", False), bool) \
        and grants_form(req.get("grants", []))


def narrowed(asked: list[dict] | None, own: list[Grant] | None) -> list[Grant] | None:
    """``asked ∩ own``: an asked grant the caller does not have is left out; never wider."""
    if asked is None:
        return None if own is None else [Grant(g.resource, None if g.scopes is None else list(g.scopes)) for g in own]
    out = []
    for a in asked:
        mine = None if own is None else next((g for g in own if g.resource == a["resource"]), None)
        if own is not None and mine is None:
            continue
        a_sc, m_sc = a.get("scopes"), None if mine is None else mine.scopes
        scopes = a_sc if m_sc is None else m_sc if a_sc is None else [x for x in a_sc if x in m_sc]
        if scopes is None or scopes:
            out.append(Grant(a["resource"], None if scopes is None else sorted(scopes)))
    return sorted(out, key=lambda g: g.resource)


def covers(b: Bound, resource: str, scope: str) -> bool:
    return b.grants is None or any(g.resource == resource and (g.scopes is None or scope in g.scopes) for g in b.grants)


def allowed(principal: str, resource: str, scope: str, cfg: dict) -> bool:
    """``Allow(principal, credential:<resource>:<scope>)``; a policy's ``credential:<resource>`` grants every scope."""
    return authz.allow(principal, f"credential:{resource}:{scope}", cfg) or authz.allow(principal, f"credential:{resource}", cfg)


class Auth(ToolService[AuthState]):
    """Credential mediation (SEL9): ends bound to a principal, made only by the service (``session`` through an
    admin end, ``derive`` through a bound end); a credential reference for exactly ``(principal, resource, scope)``,
    never the secret (H_cred), under ``Allow``."""

    type = "std.auth"
    control_field = "step"
    effect = "idempotent"                   # the type's; each executor's is ``AuthState.effect``
    OPS = frozenset({"session", "derive", "grantAdmin", "acquireCredential", "resolveAuthorization", "refreshCredential",
                     "revoke", "resolve"})
    LOCAL = frozenset({"session", "derive", "grantAdmin", "resolve"})
    REPEAT_SAFE = frozenset({"acquireCredential", "resolveAuthorization"})  # and more by end and store: ``describe``
    EFFECT_FREE = frozenset({"session", "derive", "grantAdmin", "resolve"})  # never ``uncertain`` (auth.md §4.1)
    INIT = ("domain", "admins", "bound", "operator", "credential_ttl_s", "effect", "end_lookups", "end_retry_ms",
            "operator_recheck_ms")
    PARAM_SCHEMAS = {"effect": {"enum": ["idempotent", "nonrepeatable"]}, "credential_ttl_s": {"type": "integer", "minimum": 1},
                     "end_lookups": {"type": "integer", "minimum": 1},
                     "end_retry_ms": {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]},
                     "operator_recheck_ms": {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]}}
    HISTORY = (*ToolService.HISTORY, "bound", "pending", "admins")      # each goes with its channel

    # A reference issued and never handed out is unguessable and expires. The ledger keeps no answer: it holds the reference.
    retain_results = False

    # ---- its state ------------------------------------------------------------------------------------------------

    def check(self, before, after) -> bool:
        if not super().check(before, after):
            return False
        timed = all(v is None or type(v) is int and v > 0 for v in (after.end_retry_ms, after.operator_recheck_ms))
        one_operator = all(r.calls is not None or e == after.operator for e, r in after.resolvers.items())
        if before is None:
            return after.effect in ("idempotent", "nonrepeatable") and after.credential_ttl_s >= 1 \
                and after.end_lookups >= 1 and timed and len(after.admins) <= ADMINS and one_operator
        fixed = ("domain", "credential_ttl_s", "effect", "end_lookups", "end_retry_ms", "operator_recheck_ms")
        return all(getattr(before, f) == getattr(after, f) for f in fixed) and one_operator \
            and after.operator in (before.operator, None) \
            and (not before.stopping or after.stopping) and (after.stopping or after.step not in ENDING_STATES)

    def class_of(self, s: AuthState) -> str:
        return s.effect

    def target(self, s: AuthState, job: Job) -> dict:
        b = self.binding(s, job.via)
        return {"domain": s.domain, "principal": b and b.principal}

    def reachable(self, s: AuthState, job: Job) -> None:
        """Never another domain; and an ``idempotent`` Auth only where the store keeps every operation under its
        ``call_id`` (auth.md §6). Else another Worker serves."""
        store = self.store(s)
        if s.effect == "idempotent" and not store.capabilities()["dedup_all"]:
            raise runtime.NotHere(f"{self.type}: the credential store of {s.domain or 'this Worker'} does not keep every "
                                  "operation under its call_id, which an idempotent Auth needs")

    @staticmethod
    def store(s: AuthState) -> AuthStore:
        return AuthStore(credentials.domain(s.domain))      # UnknownDomain: no intent, no answer, never another domain

    @staticmethod
    def binding(s: AuthState, via: Endpoint) -> Bound | None:
        return next((b for b in s.bound if b.end == via), None)

    @staticmethod
    def seat(s: AuthState) -> None:
        """The operator end, as the library holds it: a resolver over every call of any end, with both rights (tool.md
        change 6). Made from ``init.operator`` when Auth first runs; it leaves only with its channel."""
        if s.operator is not None and s.operator not in s.resolvers:
            s.resolvers[s.operator] = Resolver(s.operator, s.operator, None, ["check", "settle"])

    def closed(self, s: AuthState, ends: set) -> None:
        super().closed(s, ends)
        s.bound = [b for b in s.bound if b.end not in ends]
        s.pending = [p for p in s.pending if p.end not in ends]
        s.admins = [a for a in s.admins if a not in ends]
        if s.operator in ends:
            s.operator = None

    def adopt(self, s: AuthState, call_id: str, resolution: dict) -> None:
        """The library's adoption; a call settled so also leaves the end's lists (and the re-check once none is left)."""
        super().adopt(s, call_id, resolution)
        check = s.ending_check
        if check is not None and not any(k.call_id == call_id and k.st is St.UNCERTAIN for k in s.record):
            check.todo = [c for c in check.todo if c != call_id]
            check.operator = [c for c in check.operator if c != call_id]
            check.wait_ms = check.wait_ms if check.todo else None
            check.recheck_ms = check.recheck_ms if check.operator else None

    # ---- what arrives (auth.md §II.3) -----------------------------------------------------------------------------

    def asked(self, ctx: HandlerContext[AuthState], job: Job):
        s, op = ctx.state, job.req["op"]
        self.seat(s)
        if s.operator is not None and job.via == s.operator:
            return self.operator_asked(ctx, job)
        if s.stopping and self.entry(s, job) is None and op not in SERVED_ENDING:
            return self.answer_later(ctx, job, P.refused("ending"))          # A9b
        if job.via not in s.resolvers and (why := self.refusal(s, job)):
            return self.answer_later(ctx, job, P.refused(why))              # A8
        super().asked(ctx, job)             # H6 (a resolver's rights), H7, then ``work``: A1–A7, A9

    def operator_asked(self, ctx: HandlerContext[AuthState], job: Job):
        """A16, A17: through the operator end only the settlement operations (the library's resolver check), ``resolve``
        and ``describe``, at any time; everything else is ``not_permitted``."""
        s, op = ctx.state, job.req["op"]
        if op not in OPERATOR_OPS:
            return self.answer_later(ctx, job, P.refused("not_permitted"))  # A17
        if s.stopping and self.entry(s, job) is None and op not in SERVED_ENDING:
            return self.answer_later(ctx, job, P.refused("ending"))          # A9b: ``describe`` after ``Stop``
        if op in SETTLEMENT:
            return super().asked(ctx, job)  # A7: a resolver over every call
        if not well_formed(op, job.req, False):
            return self.answer_later(ctx, job, P.refused("bad_request"))
        Recorded.asked(self, ctx, job)      # A16, A6: ``work``; ``unknown_call`` and ``unresolved`` are decided when served

    def refusal(self, s: AuthState, job: Job) -> str | None:
        """Why the end may not ask this (A8): the end's kind, then the request's fields."""
        op, admin = job.req["op"], job.via in s.admins
        if admin or self.binding(s, job.via) is not None:
            if op not in (ADMIN_OPS if admin else BOUND_OPS):
                return "not_permitted"
        elif op != "describe":
            return "unbound"
        return None if well_formed(op, job.req, admin) else "bad_request"

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[AuthState], m: P.Stop):
        """A10 through an admin end while open; A11 otherwise (the operator end too): read, no effect."""
        if ctx.via in ctx.state.admins and not ctx.state.stopping:
            ctx.state.stopping = True
        else:
            ctx.state.strays += 1

    # ---- local steps ----------------------------------------------------------------------------------------------

    def act_local(self, ctx: TransitionContext[AuthState], job: Job):
        op = job.req["op"]
        if op == "describe":
            return P.ok(self.describe(ctx.state, job.via))
        if op == "resolve":
            return self.resolve(ctx.state, job)
        return super().act_local(ctx, job)

    def local(self, ctx: TransitionContext[AuthState], job: Job) -> dict:
        """A new end, its record and the ``ok`` that lends it: one commit."""
        s, req, via = ctx.state, job.req, job.via
        if not self.there(ctx, via):
            return P.refused("not_permitted")          # nobody to lend it to
        if req["op"] == "grantAdmin":
            if len(s.admins) >= ADMINS:
                return P.refused("too_many_ends")
            mine = ctx.duplicate(via)
            s.admins.append(mine)
            return P.ok({"ep": P.ref(mine.dual)})
        if req["op"] == "session":
            mine = ctx.duplicate(via)
            s.bound.append(Bound(mine, req["principal"]))
            return P.ok({"ep": P.ref(mine.dual)})
        b = self.binding(s, via)
        if b is None:
            return P.refused("unbound")
        if b.made >= MADE:
            return P.refused("too_many_ends")
        mine = ctx.duplicate(via)
        b.made += 1
        s.bound.append(Bound(mine, b.principal, narrowed(req.get("grants"), b.grants)))
        return P.ok({"ep": P.ref(mine.dual)})

    def describe(self, s: AuthState, via: Endpoint) -> dict:
        """What this end carries, and the scopes the store can enforce within its grants (auth.md §4)."""
        b, admin, operator, store = self.binding(s, via), via in s.admins, s.operator is not None and via == s.operator, self.store(s)
        b = None if admin or operator else b
        caps, base = store.capabilities(), self.described(s)
        carried = ADMIN_OPS if admin else OPERATOR_OPS if operator else BOUND_OPS if b else frozenset({"describe"})
        safe = {*self.REPEAT_SAFE, *(["revoke"] if b else []), *(["refreshCredential"] if caps["refresh_reuse_tolerated"] else [])}
        scopes = []
        for r in store.resources() if b else ():
            enforced, default = store.scopes(r)
            within = [x for x in enforced if covers(b, r, x)]
            if within:
                scopes.append({"resource": r, "scopes": within, "default": default})
        return {"bound": b is not None, "principal": b.principal if b else None,
                "grants": None if b is None or b.grants is None else [{"resource": g.resource, "scopes": g.scopes} for g in b.grants],
                "admin": admin, "operator": operator, "credential_ttl_s": s.credential_ttl_s, "scopes": scopes,
                "revokes_outside": caps["revokes_outside"], "effects": {**base["effects"], "repeat_safe": sorted(safe)},
                "timed": {**base["timed"], "end_retry_ms": s.end_retry_ms, "operator_recheck_ms": s.operator_recheck_ms},
                "ops": {op: r for op, r in base["ops"].items() if op in carried}}

    def resolve(self, s: AuthState, job: Job) -> dict:
        """``resolve {call_id}`` through the operator end (auth.md §II.5): the operator's decision, written in the
        ledger outside Auth, found there and adopted now; a call already settled so answers the same."""
        cid = job.req["call_id"]
        k = next((k for k in s.record if k.call_id == cid), None)
        if k is None:
            return P.refused("unknown_call")
        with effects.reported():            # a ledger that cannot be used: nothing answered, served again later
            row = effects.ledger().row(cid)
        decided = None if row is None else row["resolution"]
        if decided is None:
            return P.refused("unresolved" if k.st is not St.DONE else "unknown_call")
        self.adopt(s, cid, decided)
        return P.ok({"call_id": cid, "disposition": decided["disposition"]})

    # ---- outside steps --------------------------------------------------------------------------------------------

    def invoke(self, s: AuthState, job: Job) -> dict:
        """One outside operation against the store, kept there under the call's ``call_id``; each failure is one
        refusal (auth.md §5), and an unknown outcome after a write is ``uncertain``."""
        req, via, store = job.req, job.via, self.store(s)
        call_id = effects.current_call_id()
        assert call_id is not None          # invoked inside the ledger's call
        op = req["op"]
        try:
            if op == "revoke":
                return self.revoke(s, store, job, call_id)
            b = self.binding(s, via)
            if b is None:
                return P.refused("unbound")
            if op == "refreshCredential":
                return self.refresh(s, store, b, job, call_id)
            if op == "resolveAuthorization":
                return self.resolve_authorization(s, store, b, job, call_id)
            return self.acquire(s, store, b, job, call_id)
        except KeyError:
            return P.refused("unknown_credential" if op in ("revoke", "refreshCredential") else "unknown_resource")
        except ScopeUnsupported:
            return P.refused("scope_unsupported")
        except OutsideUnsupported:
            return P.refused("outside_unsupported")
        except credentials.StoreUnavailable as e:   # nothing handed out
            log.warning("credential store: %s", e)
            return P.refused("store_unavailable")
        except (oauth.OAuthError, OSError) as e:
            log.warning("oauth: %s: %s", req.get("resource"), e)
            return P.refused("authorization_unavailable")
        except (Unknown, Fenced) as e:
            log.warning("credential store: %s: %s", type(e).__name__, e)
            return P.UNCERTAIN

    def revoke(self, s: AuthState, store: AuthStore, job: Job, call_id: str) -> dict:
        """One reference of the end's principal, or (through an admin end) every one of a principal up to the
        generation the first execution recorded under ``call_id`` (auth.md §6)."""
        req, via = job.req, job.via
        if via in s.admins:
            return P.ok(store.revoke_principal(call_id, req["principal"], req.get("resource"), req.get("outside", False)))
        b = self.binding(s, via)
        if b is None:
            return P.refused("unbound")
        return P.ok(store.revoke(call_id, req["cred"], b.principal, req.get("outside", False)))

    def acquire(self, s: AuthState, store: AuthStore, b: Bound, job: Job, call_id: str) -> dict:
        resource = job.req["resource"]
        scope = job.req.get("scope") or store.scopes(resource)[1]
        if not covers(b, resource, scope) or not allowed(b.principal, resource, scope, store.cfg):
            return P.refused("not_allowed")
        asked = next((p for p in s.pending if (p.end, p.resource, p.scope) == (job.via, resource, scope)), None)
        if asked is not None and store.flow(asked.id) == "waiting":
            return P.ok({"authorize": asked.url, "pending": asked.id})      # one pending per end, resource and scope
        try:
            cred = store.issue(call_id, resource, b.principal, scope, s.credential_ttl_s)
        except ScopeMismatch:
            return P.refused("scope_unsupported")
        except oauth.AuthorizationRequired as e:
            return self.consent(s, store, b, job.via, resource, scope, e.url)
        self.drop_pending(s, job.via, resource, scope)
        return P.ok(cred)

    def consent(self, s: AuthState, store: AuthStore, b: Bound, via: Endpoint, resource: str, scope: str, url: str) -> dict:
        p = PendingAuth(store.flow_of(url), via, b.principal, resource, scope, url)
        self.drop_pending(s, via, resource, scope)
        s.pending.append(p)
        return P.ok({"authorize": url, "pending": p.id})

    @staticmethod
    def drop_pending(s: AuthState, via: Endpoint, resource: str, scope: str) -> None:
        s.pending = [p for p in s.pending if (p.end, p.resource, p.scope) != (via, resource, scope)]

    def resolve_authorization(self, s: AuthState, store: AuthStore, b: Bound, job: Job, call_id: str) -> dict:
        """A reference for exactly the recorded ``(principal, resource, scope)``, once the consent has completed."""
        p = next((p for p in s.pending if p.id == job.req["pending"] and p.end == job.via), None)
        if p is None:
            return P.refused("unknown_pending")
        if not covers(b, p.resource, p.scope) or not allowed(p.principal, p.resource, p.scope, store.cfg):
            return P.refused("not_allowed")
        flow = store.flow(p.id)
        if flow == "waiting":
            return P.refused("authorization_pending")
        why = "authorization_expired" if flow == "expired" else None
        if why is None:
            try:
                cred = store.issue(call_id, p.resource, p.principal, p.scope, s.credential_ttl_s, consent=False)
            except KeyError:                # the flow is gone, and no token came of it
                why = "authorization_expired"
            except ScopeMismatch:           # narrower or wider than asked: no reference
                why = "scope_mismatch"
        s.pending.remove(p)
        return P.refused(why) if why else P.ok(cred)

    def refresh(self, s: AuthState, store: AuthStore, b: Bound, job: Job, call_id: str) -> dict:
        """A new reference for the same ``(principal, resource, scope)`` as ``cred``; never wider, re-checked now."""
        was = store.held(job.req["cred"], b.principal)
        if was is None:
            return P.refused("unknown_credential")
        if was["revoked"]:
            return P.refused("revoked")
        if not covers(b, was["resource"], was["scope"]) or not allowed(b.principal, was["resource"], was["scope"], store.cfg):
            return P.refused("not_allowed")
        try:
            return P.ok(store.refresh(call_id, job.req["cred"], b.principal, s.credential_ttl_s))
        except ScopeMismatch:
            return P.refused("scope_unsupported")
        except oauth.AuthorizationRequired as e:
            return self.consent(s, store, b, job.via, was["resource"], was["scope"], e.url)

    def reconcile(self, s: AuthState, call_id: str, row: dict) -> str:
        """The store's evidence about the call (``lookup``): it fences a call that never ran, and ends a grant written
        under one that did, which nobody holds."""
        try:
            found = self.store(s).lookup(call_id)
        except credentials.StoreUnavailable:        # never read as ``none``
            return "unknown"
        return {"done": "happened", "none": "not_happened"}.get(found, "unknown")

    # ---- pure lookups the states read ----------------------------------------------------------------------------

    def next_call(self, s: AuthState) -> Job | None:
        """The oldest call ``SERVE`` serves itself: a repeat, or one no other state is for (auth.md §II.5)."""
        return next((j for j in s.work if j.req["op"] not in ROUTED or self.entry(s, j) is not None), None)

    def routed(self, s: AuthState, name: str) -> Job | None:
        """The oldest call the routed state ``name`` serves."""
        return next((j for j in s.work if ROUTED.get(j.req["op"]) == name and self.entry(s, j) is None), None)

    def select(self, ctx: TransitionContext[AuthState]) -> str | None:
        """``SERVE`` (d), a pure lookup: the state of the oldest call it leaves; then ``ADOPT`` under its entry
        condition; with ``stopping`` and nothing left, the first ending state that applies; else None (rest, no hint)."""
        s = ctx.state
        then = next((ROUTED[j.req["op"]] for j in s.work if j.req["op"] in ROUTED), None)
        if then is not None:
            return then
        if self.adopt_wanted(ctx):
            return ADOPT
        if not s.stopping:
            return None
        check, now = s.ending_check, timing.clock()
        if check is None:
            return END_CHECK
        if check.todo and (check.wait_ms is None or now >= check.wait_ms or self.end_plan(ctx, ROUND, now) != timing.NOTHING):
            return SETTLE
        if check.operator and (check.recheck_ms is None or now >= check.recheck_ms
                               or self.end_plan(ctx, RECHECK, now) != timing.NOTHING):
            return END_OPERATOR
        return None if check.todo or check.operator else ENDING

    def end_plan(self, ctx: TransitionContext[AuthState], duty: str, now: int):
        """``wait_plan`` for one of the end's duties: ``round`` keeps ``wait_ms`` while ``todo`` is left, ``recheck``
        keeps ``recheck_ms`` while ``operator`` is. Pure."""
        check = ctx.state.ending_check
        due = None if check is None else check.wait_ms if duty == ROUND and check.todo else \
            check.recheck_ms if duty == RECHECK and check.operator else None
        return self.wait_plan(ctx, duty, [due], now)

    def left_to_serve(self, s: AuthState) -> bool:
        """Guard (0) of every ending state: something read is still to be served, or an answer is owed."""
        return bool(s.answers or s.work or self.lost_intents(s))

    # ---- Waits: spawned and given back by the state that owns the duty (timing.md rules B2, B6) ---------------------

    def keep_waits(self, ctx: TransitionContext[AuthState], duty: str, plan: tuple, now: int) -> None:
        until, back, earlier = plan
        s = ctx.state
        for w in back:                      # cancelled: its end back (one already back with its ``woke`` is only dropped)
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            self.untrack(s, w)
        if until is not None:
            wid = self.next_wait_id(s, duty)
            self.track(s, wid, ctx.spawn("std.wait", {"until_ms": until, "id": wid}), until, now)
        if earlier is not None:             # B3: the newest tracked Wait moved to an earlier due, no new Wait
            self.retime(ctx, *earlier)

    # ---- its own states on the library (tool.md §II.12 items 1–3) ------------------------------------------------

    @state(SERVE)
    def serving(self, ctx: TransitionContext[AuthState]):
        """Serve the local calls, repeats and the ledger-only settlement calls, one commit per call (tool.md §II.3.1).
        Waits for: calls, answers owed, a Wait's ``woke``. Sends: each call's reply; a new end or a resolver end with its
        ``ok``. Next: ``RECOVER`` when a lost activation left an intent; what ``select`` names; else rests, no hint."""
        s = ctx.state
        self.seat(s)
        if self.lost_intents(s):            # (a) no activation of SERVE leaves one committed: a lost Worker's
            return ctx.enter(RECOVER)
        self.upkeep(ctx)                    # (b)
        self.keep_what_came(ctx)
        while (job := self.next_call(s)) is not None:      # (c) one commit per call
            s.work.remove(job)
            self.serve_call(ctx, job)
            ctx.commit()
        self.upkeep(ctx)                    # (d)
        if (then := self.select(ctx)) is not None:
            return ctx.enter(then)

    @state(RECOVER)
    def recovering(self, ctx: TransitionContext[AuthState]):
        """Answer ``uncertain`` once for each intent a lost activation left (tool.md §II.3.1, recovery).
        Waits for: nothing. Sends: ``uncertain {call_id}`` per intent (a local operation's answer). Next: ``SERVE``."""
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        lost = self.lost_intents(ctx.state)
        for k in lost:                      # one commit per intent; the last holds the step
            self.recover(ctx, k)
            if k is not lost[-1]:
                ctx.commit()
        ctx.enter(SERVE)

    @state(ADOPT)
    def adopting(self, ctx: TransitionContext[AuthState]):
        """Adopt the operator's ledger resolutions for orphans, and keep the Wait for the next look (timing.md
        Pattern B). Waits for: ``adopt_next``. Sends: nothing to a caller; spawns a ``std.wait``, or gives a tracked
        one's end back. Next: ``SERVE``."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        if self.adopt_due(ctx, now):        # an unusable ledger: NotHere, nothing committed; another activation looks
            self.adopt_found(ctx)
            s.adopt_next = now + s.adopt_ms
        self.keep_waits(ctx, ADOPTION, self.adopt_plan(ctx, now), now)
        ctx.enter(SERVE)

    def serve_routed(self, ctx: TransitionContext[AuthState], name: str, more: bool = False) -> None:
        """Every waiting call of the routed state ``name``, oldest first, one commit per call; the last one's commit is
        the state's own (``enter``), unless ``more`` is still to be done in this activation."""
        s = ctx.state
        while (job := self.routed(s, name)) is not None:
            s.work.remove(job)
            self.serve_call(ctx, job)
            if more or self.routed(s, name) is not None:
                ctx.commit()

    def entered_routed(self, ctx: TransitionContext[AuthState]) -> bool:
        """The start of each routed state: a lost activation's intent goes to ``SERVE`` (then ``RECOVER``) first."""
        if self.lost_intents(ctx.state):
            ctx.enter(SERVE)
            return False
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        return True

    @state(ISSUE)
    def issuing(self, ctx: TransitionContext[AuthState]):
        """Make references: ``acquireCredential`` (policy and grant check; a still-waiting ``pending`` reused; else
        ``store.issue`` or the flow started) and ``resolveAuthorization`` (the flow read; on completion ``store.issue``
        without consent). Waits for: nothing. Sends: each call's reply. Next: ``SERVE``."""
        if self.entered_routed(ctx):
            self.serve_routed(ctx, ISSUE)
            ctx.enter(SERVE)

    @state(REFRESH)
    def refreshing(self, ctx: TransitionContext[AuthState]):
        """Renew references for the same ``(u, r, σ)``, re-checked now; an OAuth refresh kept ``started`` at the store
        before it is sent, never sent twice. Waits for: nothing. Sends: each call's reply. Next: ``SERVE``."""
        if self.entered_routed(ctx):
            self.serve_routed(ctx, REFRESH)
            ctx.enter(SERVE)

    @state(REVOKE)
    def revoking(self, ctx: TransitionContext[AuthState]):
        """End references: one of the end's principal, or every one of a principal up to ``upto``. Waits for: nothing.
        Sends: each call's reply. Next: ``SERVE``."""
        if self.entered_routed(ctx):
            self.serve_routed(ctx, REVOKE)
            ctx.enter(SERVE)

    @state(SETTLE)
    def settling(self, ctx: TransitionContext[AuthState]):
        """Settle unsettled calls by the store's evidence: callers' ``reconcile`` and ``check_effect`` (the library's
        settlement with Auth's ``reconcile`` hook); after ``Stop``, one round over ``ending_check.todo`` once
        ``wait_ms`` is null or past, and the ``round`` Wait kept for the next. Waits for: ``wait_ms``. Sends: each
        call's reply; store ``lookup``, the ledger's resolution; spawns or gives back a ``std.wait``. Next: ``SERVE``."""
        s = ctx.state
        if not self.entered_routed(ctx):
            return
        check, now = s.ending_check, timing.clock()
        round_due = s.stopping and check is not None and bool(check.todo) and (check.wait_ms is None or now >= check.wait_ms)
        self.serve_routed(ctx, SETTLE, more=round_due)
        if round_due and self.next_call(s) is None:
            self.end_round(s, now)
        self.keep_waits(ctx, ROUND, self.end_plan(ctx, ROUND, now), now)
        ctx.enter(SERVE)

    def end_round(self, s: AuthState, now: int) -> None:
        """One round of the end (auth.md §II.5, ``SETTLE``): each listed call the ledger has not settled meanwhile is
        looked up in the store, as ``reconcile`` does; a store that cannot be asked is never read as ``none``. After a
        round that reached it nothing, the next is due ``end_retry_ms · 2^(tries−1)`` later, or at ``end_lookups``
        rounds (or with ``end_retry_ms`` null) every call left goes to the operator."""
        check, held, store = s.ending_check, effects.ledger(), self.store(s)
        assert check is not None            # entered only with a list
        asked = reached = 0
        for cid in check.todo[:LOOKUPS_PER_ROUND]:
            with effects.reported():
                row = held.row(cid)
            if row is not None and row["resolution"] is not None:           # a caller or the operator decided
                self.adopt(s, cid, row["resolution"])
                check.todo = [c for c in check.todo if c != cid]
                continue
            asked += 1
            try:
                found = store.lookup(cid)
            except credentials.StoreUnavailable as e:
                log.warning("%s: the store at the end: %s", self.type, e)
                continue
            reached += 1
            check.todo = [c for c in check.todo if c != cid]
            if found == "unknown":
                check.operator.append(cid)
                continue
            said = "happened" if found == "done" else "not_happened"
            with effects.reported():
                kept = held.resolve(cid, {"resolution_id": "reconcile:" + cid, "call_id": cid, "disposition": said,
                                          "by": runtime.executor() or "local", "at": effects.now_ms(), "basis": "reconciled",
                                          "retry": resolution.RETRY[said]})
            self.adopt(s, cid, kept)
        check.wait_ms = None
        if asked > 0 and reached == 0:      # the store could not be asked at all
            check.tries += 1
            if check.tries >= s.end_lookups or s.end_retry_ms is None:
                check.operator += check.todo
                check.todo = []
            else:
                check.wait_ms = now + s.end_retry_ms * 2 ** (check.tries - 1)

    @state(END_CHECK)
    def end_check(self, ctx: TransitionContext[AuthState]):
        """List the unsettled calls ending must settle. Waits for: nothing. Sends: nothing. Next: ``SERVE``."""
        s = ctx.state
        if self.left_to_serve(s):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        s.ending_check = EndCheck(todo=[k.call_id for k in s.record if k.st is St.UNCERTAIN and k.call_id])
        ctx.enter(SERVE)

    @state(END_OPERATOR)
    def end_operator(self, ctx: TransitionContext[AuthState]):
        """Re-check the ledger for the operator's decisions on the calls handed over, and keep the ``recheck`` Wait
        (``operator_recheck_ms``, doubling, at most 1 h). Waits for: ``recheck_ms``, a settlement call, ``resolve``.
        Sends: nothing; spawns or gives back a ``std.wait``. Next: ``SERVE``; with no re-check set, it rests here until
        Auth runs for a message."""
        s = ctx.state
        if self.left_to_serve(s):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        check, now = s.ending_check, timing.clock()
        assert check is not None
        for cid in list(check.operator):
            k = next((k for k in s.record if k.call_id == cid), None)
            if k is not None and k.st is St.UNCERTAIN:
                with effects.reported():
                    row = effects.ledger().row(cid)
                if row is None or row["resolution"] is None:
                    continue
                self.adopt(s, cid, row["resolution"])
            check.operator = [c for c in check.operator if c != cid]
        if not check.operator:
            check.recheck_ms = None
        elif s.operator_recheck_ms is not None and (check.recheck_ms is None or now >= check.recheck_ms):
            check.recheck_ms = now + min(s.operator_recheck_ms * 2 ** check.rechecks, RECHECK_MAX_MS)
            check.rechecks += 1
        self.keep_waits(ctx, RECHECK, self.end_plan(ctx, RECHECK, now), now)
        if check.operator:
            log.warning("%s: unsettled calls, for the operator: %s", self.type, check.operator)
            if check.recheck_ms is None:
                return                      # no re-check: the ledger is read again when Auth runs for a message
        ctx.enter(SERVE)

    @state(ENDING)
    def ending(self, ctx: TransitionContext[AuthState]):
        """Give every end back (admin, bound, plain, resolver and operator ends, and every tracked Wait's: a cancel,
        timing.md rule B7). Waits for: nothing owed. Next: ``ENDED``."""
        s = ctx.state
        if self.left_to_serve(s):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        for e in list(ctx.view.endpoints):
            if not ctx.owns(e):             # closed with its other end just before
                continue
            if not ctx.owns(e.dual):
                ctx.transfer(e, via=e)
            elif e.sign == "+" and not ctx.view.unread(e) and not ctx.view.unread(e.dual):
                ctx.close(e)                # a channel given back, with nothing unread
                self.closed(s, {e, e.dual})
        s.waits = []
        ctx.enter(ENDED)

    @state(ENDED)
    def ended(self, ctx: TransitionContext[AuthState]):
        """Terminate in the first commit of an activation with no end in view; else rest."""
        if not ctx.view.endpoints:
            ctx.terminate()
