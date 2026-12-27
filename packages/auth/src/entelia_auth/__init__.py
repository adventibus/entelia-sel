"""Auth (SEL9; docs/spec/executors/auth.md): ends bound to a principal, and credential references for one resource and
one scope under the trust domain's policy; never the secret (H_cred).

Control states (``step``; auth.md §II.5), one responsibility each, its own on the library (``entelia_std.tool``).
``SERVE`` serves Auth's local steps (``session``, ``derive``, ``grantAdmin``, ``describe``) and outside steps
(``acquireCredential``, ``resolveAuthorization``, ``refreshCredential``, ``revoke``) against the credential store
(``store.py``); ``RECOVER`` closes the intents a lost activation left; ``ADOPT`` adopts the operator's resolutions. After ``Stop`` through an admin end (``stopping``): ``END_CHECK`` lists the
unsettled calls, ``END_LOOKUP`` settles them by the store's evidence with bounded retries, ``END_OPERATOR`` keeps those
the store could not tell until each is settled, ``ENDING`` gives every end back, ``ENDED`` terminates. Handlers decide
refusals and record; the state functions act."""

from __future__ import annotations

import logging

from entelia import Endpoint
from entelia.standard import HandlerContext, RetryLater, State, TransitionContext, handle, state
from entelia_std import authz, credentials, effects, oauth, resolution, runtime, timing
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.record import St
from entelia_std.tool import ADOPT, ADOPTION, PAGE, RECOVER, SERVE, ToolService, ToolState, is_page

from .store import AuthStore, Fenced, OutsideUnsupported, ScopeMismatch, ScopeUnsupported, Unknown

log = logging.getLogger("entelia_auth")

ADMINS = 8                  # live admin ends
MADE = 64                   # bound ends derived through one end
LOOKUPS_PER_ROUND = 16      # store lookups in one round of ``stopping``
TEXT = 256                  # the longest principal, resource, scope or reference

SETTLE = frozenset({"check_effect", "record_resolution", "reconcile", "unsettled", "resolver"})
SERVED_ENDING = SETTLE - {"resolver"}       # A9: what is still served after ``Stop``
ADMIN_OPS = frozenset({"session", "revoke", "grantAdmin", "describe"}) | SETTLE
BOUND_OPS = frozenset({"derive", "acquireCredential", "resolveAuthorization", "refreshCredential", "revoke", "describe"}) | SETTLE


END_CHECK, END_LOOKUP, END_OPERATOR, ENDING, ENDED = "END_CHECK", "END_LOOKUP", "END_OPERATOR", "ENDING", "ENDED"
ENDING_STATES = (END_CHECK, END_LOOKUP, END_OPERATOR, ENDING, ENDED)     # only with ``stopping``
TICK_MS = 5_000             # TODO(auth.md change 3): the longest rest before the next end round, until SETTLE keeps a Wait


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


class EndCheck(State):                      # the unsettled calls at the end (B1)
    omit_defaults = ("next",)
    todo: list[str] = []                    # still to be looked up in the store
    tries: int = 0                          # rounds that found the store unavailable
    next: int = 0                           # after such a round, the earliest time of the next (ms, Worker clock)
    operator: list[str] = []                # the store could not say: settled only by someone with the right


class AuthState(ToolState):
    omit_defaults = (*ToolState.omit_defaults, "step", "stopping")
    format: int = 7
    step: str = SERVE                       # the control state: SERVE, RECOVER, ADOPT, or one of ENDING_STATES
    stopping: bool = False                  # ``Stop`` came through an admin end (A10)
    # The trust domain (M2-E): its issuer, policy and credential store, as the Worker's configuration names them
    # (``trust_domains``); "" is the Worker's own. Fixed at creation, like everything below that changes an answer.
    domain: str = ""
    credential_ttl_s: int = 3600
    effect: str = "idempotent"              # or "nonrepeatable": from what the store states (auth.md §6)
    admins: list[Endpoint] = []
    bound: list[Bound] = []
    pending: list[PendingAuth] = []
    end_lookups: int = 5                    # rounds of store lookups at the end
    end_wait_s: int = 30                    # the first wait between them; each next one doubles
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
    OPS = frozenset({"session", "derive", "grantAdmin", "acquireCredential", "resolveAuthorization", "refreshCredential", "revoke"})
    LOCAL = frozenset({"session", "derive", "grantAdmin"})
    REPEAT_SAFE = frozenset({"acquireCredential", "resolveAuthorization"})  # and more by end and store: ``describe``
    INIT = ("domain", "admins", "bound", "credential_ttl_s", "effect", "end_lookups", "end_wait_s")
    PARAM_SCHEMAS = {"effect": {"enum": ["idempotent", "nonrepeatable"]}, "credential_ttl_s": {"type": "integer", "minimum": 1},
                     "end_lookups": {"type": "integer", "minimum": 1}, "end_wait_s": {"type": "integer", "minimum": 0}}
    HISTORY = (*ToolService.HISTORY, "bound", "pending", "admins")      # each goes with its channel

    # A reference issued and never handed out is unguessable and expires. The ledger keeps no answer: it holds the reference.
    retain_results = False

    # ---- its state ------------------------------------------------------------------------------------------------

    def check(self, before, after) -> bool:
        if not super().check(before, after):
            return False
        fixed = ("domain", "credential_ttl_s", "effect", "end_lookups", "end_wait_s")
        if before is None:
            return after.effect in ("idempotent", "nonrepeatable") and after.credential_ttl_s >= 1 \
                and after.end_lookups >= 1 and after.end_wait_s >= 0 and len(after.admins) <= ADMINS
        return all(getattr(before, f) == getattr(after, f) for f in fixed) \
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

    def closed(self, s: AuthState, ends: set) -> None:
        super().closed(s, ends)
        s.bound = [b for b in s.bound if b.end not in ends]
        s.pending = [p for p in s.pending if p.end not in ends]
        s.admins = [a for a in s.admins if a not in ends]

    # ---- what arrives (auth.md §II.4) -----------------------------------------------------------------------------

    def asked(self, ctx: HandlerContext[AuthState], job: Job):
        s, op = ctx.state, job.req["op"]
        if s.stopping and self.entry(s, job) is None and op not in SERVED_ENDING:
            return self.answer_later(ctx, job, P.refused("ending"))          # A9b
        if job.via not in s.resolvers and (why := self.refusal(s, job)):
            return self.answer_later(ctx, job, P.refused(why))              # A8
        super().asked(ctx, job)             # H6 (a resolver's rights), H7, then ``work``: A1–A7, A9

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
        """A10 through an admin end while open; A11 otherwise: read, no effect."""
        if ctx.via in ctx.state.admins and not ctx.state.stopping:
            ctx.state.stopping = True
        else:
            ctx.state.strays += 1

    # ---- local steps ----------------------------------------------------------------------------------------------

    def act_local(self, ctx: TransitionContext[AuthState], job: Job):
        s, op = ctx.state, job.req["op"]
        if op == "describe":
            return P.ok(self.describe(s, job.via))
        if s.ending_check is not None and job.via in s.admins and op in ("unsettled", "record_resolution"):
            return self.for_the_operator(s, job) or super().act_local(ctx, job)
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
        b, admin, store = self.binding(s, via), via in s.admins, self.store(s)
        b = None if admin else b
        caps, base = store.capabilities(), self.described(s)
        carried = ADMIN_OPS if admin else BOUND_OPS if b else frozenset({"describe"})
        safe = {*self.REPEAT_SAFE, *(["revoke"] if b else []), *(["refreshCredential"] if caps["refresh_reuse_tolerated"] else [])}
        scopes = []
        for r in store.resources() if b else ():
            enforced, default = store.scopes(r)
            within = [x for x in enforced if covers(b, r, x)]
            if within:
                scopes.append({"resource": r, "scopes": within, "default": default})
        return {"bound": b is not None, "principal": b.principal if b else None,
                "grants": None if b is None or b.grants is None else [{"resource": g.resource, "scopes": g.scopes} for g in b.grants],
                "admin": admin, "credential_ttl_s": s.credential_ttl_s, "scopes": scopes, "revokes_outside": caps["revokes_outside"],
                "effects": {**base["effects"], "repeat_safe": sorted(safe)},
                "ops": {op: r for op, r in base["ops"].items() if op in carried}}

    def for_the_operator(self, s: AuthState, job: Job) -> dict | None:
        """After ``Stop``, through an admin end: ``unsettled`` lists its own unsettled calls and those handed to the
        operator; ``record_resolution`` settles any of the latter as of the end it was made through. None: the
        shared Tool's own answer."""
        req, handed = job.req, set(s.ending_check.operator if s.ending_check else ())
        if req["op"] == "record_resolution":
            k = next((k for k in s.record if k.call_id == req.get("call_id") and k.call_id in handed), None)
            if k is None:
                return None
            with effects.reported():
                out, kept = effects.serve(self, s, Job(k.job.via, job.key, req))
            if kept is not None:
                self.adopt(s, req["call_id"], kept)
            return out
        if not is_page(req):
            return P.refused("bad_request")
        limit, after = req.get("limit", PAGE), int(req.get("cursor") or 0)
        held, found = effects.ledger(), []
        with effects.reported():
            held.usable(s.ledger_id, s.ledger_seq, fenced=False)
            for k in s.record:
                if k.st is not St.DONE and k.call_id and (k.job.via == job.via or k.call_id in handed):
                    row = held.row(k.call_id)
                    if row is not None and row["seq"] > after:
                        found.append((row["seq"], row["reserved_at"], k))
        found.sort(key=lambda x: x[0])
        page = found[:limit]
        out: dict = {"calls": [{"call_id": k.call_id, "key": k.job.key, "op": k.job.req["op"], "since": at} for _, at, k in page]}
        if len(found) > limit:
            out["next"] = str(page[-1][0])
        return P.ok(out)

    # ---- outside steps --------------------------------------------------------------------------------------------

    def invoke(self, s: AuthState, job: Job) -> dict:
        """One outside operation against the store, kept there under the call's ``call_id``; each failure is one
        refusal (auth.md §5), and an unknown outcome after a write is ``uncertain``."""
        req, via, store = job.req, job.via, self.store(s)
        call_id = effects.current_call_id()
        assert call_id is not None          # invoked inside the ledger's call
        op = req["op"]
        try:
            if op == "revoke" and via in s.admins:
                return P.ok(store.revoke_principal(call_id, req["principal"], req.get("resource"), req.get("outside", False)))
            b = self.binding(s, via)
            if b is None:
                return P.refused("unbound")
            if op == "revoke":
                return P.ok(store.revoke(call_id, req["cred"], b.principal, req.get("outside", False)))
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

    # ---- what it does (auth.md §II.5) -----------------------------------------------------------------------------

    # ---- its own states on the library (tool.md §II.12 items 1–3): SERVE, RECOVER, ADOPT ------------------------

    @state(SERVE)
    def serving(self, ctx: TransitionContext[AuthState]):
        """Serve each call in ``work``, one commit per call (tool.md §II.3.1).
        Waits for: calls, answers owed, a Wait's ``woke``. Sends: each call's reply; a resolver end with its ``ok``.
        Next: ``RECOVER`` when a lost activation left an intent; what ``select`` names; else rests."""
        s = ctx.state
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
        self.rest_round(ctx)                  # TODO(auth.md change 3)

    def select(self, ctx: TransitionContext[AuthState]) -> str | None:
        """``SERVE`` (d), a pure lookup: with ``stopping`` and nothing left to serve, the first ending state that applies;
        else the adoption due → ``ADOPT``."""
        s = ctx.state
        if not s.stopping:
            return ADOPT if self.adopt_wanted(ctx) else None
        check = s.ending_check
        return END_CHECK if check is None else END_LOOKUP if check.todo else END_OPERATOR if check.operator else ENDING

    def rest_round(self, ctx: TransitionContext[AuthState]) -> None:
        """TODO(auth.md change 3): the end's back-off is to be woken by a Wait (Pattern B). Until then, after a round
        that found the store unavailable, the rest carries ``RetryLater(min(time until the next round, TICK_MS))`` as
        before (README §8a of d0172a4); with none due, it rests with no hint."""
        check = ctx.state.ending_check
        if check is not None and check.todo and check.next:
            left = check.next - timing.clock()
            ctx.commit()
            raise RetryLater(TICK_MS if left <= 0 else max(1, min(left, TICK_MS)), "the next end round is pending")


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
        until, back = self.adopt_plan(ctx, now)
        for w in back:                      # cancelled: its end back (one already back with its ``woke`` is only dropped)
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            self.untrack(s, w)
        if until is not None:
            wid = self.next_wait_id(s, ADOPTION)
            self.track(s, wid, ctx.spawn("std.wait", {"until_ms": until, "id": wid}), until, now)
        ctx.enter(SERVE)

    @staticmethod
    def left_to_serve(s: AuthState, ctx: TransitionContext[AuthState]) -> bool:
        """Guard (0) of every ending state: something read is still to be served (``SERVE``'s)."""
        return bool(s.answers or s.work or [k for k in s.record if k.st is St.INTENT])

    @state(END_CHECK)
    def end_check(self, ctx: TransitionContext[AuthState]):
        """List the unsettled calls ending must settle (B1). Waits for: nothing. Sends: nothing. Next: ``SERVE``."""
        s = ctx.state
        if self.left_to_serve(s, ctx):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        s.ending_check = EndCheck(todo=[k.call_id for k in s.record if k.st is St.UNCERTAIN and k.call_id])
        ctx.enter(SERVE)

    @state(END_LOOKUP)
    def end_lookup(self, ctx: TransitionContext[AuthState]):
        """One round: each listed call the ledger has not settled meanwhile is looked up in the store, as ``reconcile``
        does; a store that cannot be asked is never read as ``none``. Waits for: the store; after a round that found it
        unavailable, ``next`` (it rests until then, woken by that time or a tick: README §8a). Sends: store ``lookup``,
        the ledger's resolution. Next: ``SERVE``, or stays."""
        s = ctx.state
        if self.left_to_serve(s, ctx):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        check, held, store = s.ending_check, effects.ledger(), self.store(s)
        assert check is not None            # entered only with a list
        if check.next > timing.clock():     # the wait after an unavailable round
            return self.rest_round(ctx)     # TODO(auth.md change 3)
        asked = reached = 0
        for cid in check.todo[:LOOKUPS_PER_ROUND]:
            with effects.reported():
                row = held.row(cid)
            if row is not None and row["resolution"] is not None:           # a caller or the operator decided
                self.adopt(s, cid, row["resolution"])
                check.todo.remove(cid)
                continue
            asked += 1
            try:
                found = store.lookup(cid)
            except credentials.StoreUnavailable as e:
                log.warning("%s: the store at the end: %s", self.type, e)
                continue
            reached += 1
            check.todo.remove(cid)
            if found == "unknown":
                check.operator.append(cid)
                continue
            said = "happened" if found == "done" else "not_happened"
            with effects.reported():
                kept = held.resolve(cid, {"resolution_id": "reconcile:" + cid, "call_id": cid, "disposition": said,
                                          "by": runtime.executor() or "local", "at": effects.now_ms(), "basis": "reconciled",
                                          "retry": resolution.RETRY[said]})
            self.adopt(s, cid, kept)
        unavailable = asked > 0 and reached == 0
        check.next = 0
        if unavailable:
            check.tries += 1
            if check.tries >= s.end_lookups:
                check.operator += check.todo
                check.todo = []
            elif wait := s.end_wait_s * 1000 * 2 ** (check.tries - 1):
                check.next = timing.clock() + wait
        if not check.todo:
            return ctx.enter(SERVE)
        ctx.commit()                        # a lookup is still due: at once, or at ``next``
        self.rest_round(ctx)                # TODO(auth.md change 3)

    @state(END_OPERATOR)
    def end_operator(self, ctx: TransitionContext[AuthState]):
        """Keep the calls the store could not settle until each is settled through the protocol or by the operator's
        ledger decision. Waits for: a settlement call, the ledger. Sends: nothing. Next: ``SERVE`` once none is left,
        or rests (listed by ``unsettled`` through an admin end)."""
        s = ctx.state
        if self.left_to_serve(s, ctx):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        check, held = s.ending_check, effects.ledger()
        assert check is not None
        for cid in list(check.operator):
            k = next((k for k in s.record if k.call_id == cid), None)
            if k is not None and k.st is St.UNCERTAIN:
                with effects.reported():
                    row = held.row(cid)
                if row is None or row["resolution"] is None:
                    continue
                self.adopt(s, cid, row["resolution"])
            check.operator.remove(cid)
        if not check.operator:
            return ctx.enter(SERVE)
        log.warning("%s: unsettled calls, for the operator: %s", self.type, check.operator)

    @state(ENDING)
    def ending(self, ctx: TransitionContext[AuthState]):
        """Give every end back (admin, bound, plain and resolver ends). Waits for: nothing owed. Next: ``ENDED``."""
        s = ctx.state
        if self.left_to_serve(s, ctx):
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        for e in list(ctx.view.endpoints):
            if not ctx.owns(e.dual):
                ctx.transfer(e, via=e)
            elif e.sign == "+" and not ctx.view.unread(e) and not ctx.view.unread(e.dual):
                ctx.close(e)                # a channel given back, with nothing unread
                self.closed(s, {e, e.dual})
        ctx.enter(ENDED)

    @state(ENDED)
    def ended(self, ctx: TransitionContext[AuthState]):
        """Terminate in the first commit of an activation with no end in view; else rest."""
        if not ctx.view.endpoints:
            ctx.terminate()
