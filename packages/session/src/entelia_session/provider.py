"""The Session Provider (SEL7, SEL9; docs/spec/programs.md §8), exposed as ``sessions``: it makes sessions.

A ``createSession`` input is recorded if its assertion verifies (VerifiedAuth) and ``Allow(principal,
createSession)`` holds. With it is recorded, once, which services the principal may use (``A(u, c, Λ)``, SEL7.2):
every later step reads that record and never the policy, so a policy changed meanwhile cannot change which ends
are waited for, or which names the table gets. That the decision still holds when the session is made is an
external hypothesis on the policy (C3.7).

Each service of the configuration (``services``; nothing about any service is written here) is one of:

- ``shared``: the session's table gets a new end to the service the Provider holds a grant for;
- ``scoped``: a keyed call to the grant (``call``, ``{principal}`` filled in) answers an end the
  service made for this principal (a Workspace scope, an Auth binding). It goes to ``U``, never to
  the table: scoped access is made by the service and passed on by its holder (SEL11, SEL18 item 9);
- ``provisioned``: a keyed call to a provider grant answers a new executor's handover end, the table
  entry. With ``bind``, a second call obtains an end from another grant and the handover end carries it to the
  new executor (``{op, <field>: end}``), so it is bound to that end alone;
- ``session``: a new executor of ``type`` made for this session, with ``init`` if given, whose ``parent`` is ``U``
  (``U`` keeps its spawn end; the table gets a new end to it). Made in the session's creation commit, it is a
  session member, and so is every executor it spawns (SEL19). Never a Provider (``session_provider_type``): a
  session's Provider (its subagents', its Agents' Sandboxes') is ``provisioned`` by ``prov`` of a managed
  ``std.provider``, so it is below the operator's withdrawals; its entry leads to it, so it and every executor it
  spawns are session members all the same.

A session goes ``asking → created``, or ``failed`` when a service refuses. When every end has come, one commit
makes ``R``, with exactly the allowed names, their descriptions and its first admin end, its own spawn end
(TableGranted, AdminInitial), and ``U``, given ``R``'s other end, the scoped ends and the ``target`` of tasks. The
Provider keeps none of the session's ends. A failed creation gives back every end it obtained (``returning``), a
provisioned executor first sent its configured ``end`` call; a record whose end call is out, or was answered other
than ``ok``, is ``held`` until the call is answered ``ok`` or the operator sends ``acknowledge`` (session.md §8, A7).
Room for that clean-up is reserved at admission (``held_reserved``), so ``held`` records never exceed ``keep_held``.
Records leave by the lifetime policy (§9): an alias comes from a counter (``session.<id>-<n>``), and a retired id is
refused by the latest expiry of the assertions that have left (``retired_exp``). The assertion is verified, never
committed.

**One responsibility per state** (session.md A.5, README §8a): handlers only digest; ``SELECT`` runs the bookkeeping
(``tend``) and enters the one state that has work; ``ASK`` asks for ends, ``BIND`` binds, ``CREATE`` makes sessions,
``RETURN`` cleans up a failed one, ``RETIRE`` keeps the record policy. Each enters ``SELECT`` again, so every step has
its own recovery point. The pure ``*_due`` functions say what each state has to do; ``SELECT`` and the state read the
same one.

"""

from __future__ import annotations

import enum
import math
import re
from typing import Any

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, on_input, state
from entelia_std import authz, bounds
from entelia_std import protocol as P
from entelia_std.inputs import json_input
from entelia_std.keyed import Pending, Service, ServiceState

from .state import Closer, SessionState
from .user import UserSession

SESSION_ID = re.compile(r"^[a-z0-9]{8,32}$")
PRINCIPAL = re.compile(r"^(?!\.{1,2}$)[A-Za-z0-9._@+-]{1,128}$")  # one path segment, not . or ..
KINDS = ("shared", "scoped", "provisioned", "session")
# what a call of ours is for: a service's end, the end to bind, the bind itself, a failed session's end call
END, BIND_END, BIND, RETURN = "session.end", "session.bind_end", "session.bind", "session.return"
CLEANUP = 4 * bounds.SMALL                  # bytes kept of one end call's answer
WHY = 256                                   # characters of a failure's reason
# session.md §9: the reference policy, committed in each Session Provider's ``limits`` (README §8a)
LIMITS = {"session_limits": {}, "keep_finished": 256, "keep_created": 64, "keep_created_total": 1024, "keep_held": 16,
          "max_open": 64}


class Step(enum.Enum):                      # the control state (A.5)
    SELECT = "SELECT"
    ASK = "ASK"
    BIND = "BIND"
    CREATE = "CREATE"
    RETURN = "RETURN"
    RETIRE = "RETIRE"


# the calls each state alone starts (A.5; ``check``): SELECT, CREATE and RETIRE start none
STARTS = {Step.ASK: {END, BIND_END}, Step.BIND: {BIND}, Step.RETURN: {RETURN}}


class Stage(enum.Enum):
    ASKING = "asking"
    CREATED = "created"
    DENIED = "denied"
    FAILED = "failed"


class Session(State):
    omit_defaults = ("left", "why", "cleanup", "held", "acknowledged_by", "alias")
    status: Stage
    principal: str
    allowed: list[str] = []                 # the decision
    n: int = 0                              # its place in creation order
    exp: int = 0                            # its assertion's expiry (seconds, rounded up)
    alias: str | None = None                # ``session.<id>-<n>``, once admitted
    left: list[str] | None = None           # failed: the services whose ends had come
    why: str | None = None                  # failed: the failing service and its refusal
    cleanup: dict[str, dict] = {}           # failed: each end call's answer, by service
    held: bool = False                      # failed, and its clean-up is not confirmed (A7)
    acknowledged_by: str | None = None      # the operator who took the clean-up over


class Return(State):
    """An end a failed session obtained: its end call first (a provisioned handover end), then given back."""
    omit_defaults = ("call", "sent", "answered")
    name: str
    end: Endpoint
    call: dict | None = None
    sent: bool = False
    answered: bool = False


class Making(State):
    """What a session in ``asking`` has so far, by service; or what a failed one still gives back."""
    omit_defaults = ("returning", "reserved")
    ends: dict[str, Endpoint] = {}
    to_bind: dict[str, Endpoint] = {}       # what is to be bound to the new executor
    bound: list[str] = []
    returning: list[Return] = []
    reserved: bool = False                  # holds one place of ``keep_held`` for its failure's clean-up


class SessionsState(ServiceState):
    omit_defaults = (*ServiceState.omit_defaults, "making")
    format: int = 6
    step: Step = Step.SELECT
    grants: dict[str, Endpoint] = {}        # the ends the definition gives it, by name
    services: list[dict] = []               # [{name, kind, grant?, call?, bind?, end?, lend?, type?, init?}]
    descriptions: dict = {}                 # Δ_SP: a description per service name
    target: dict = {"type": "std.agent"}    # what a session's tasks go to
    limits: dict = LIMITS                   # fixed at creation: each ``U``'s and its own (§9)
    sessions: dict[str, Session] = {}
    making: dict[str, Making] = {}
    refused: int = 0
    held_count: int = 0                     # records ``held``
    open_count: int = 0                     # sessions asking or returning (``making``)
    held_reserved: int = 0                  # places of ``keep_held`` reserved by creations not ``held``
    next_n: int = 0                         # the next session's number
    retired_exp: int = 0                    # the latest assertion expiry among records that left


PROVIDERS = frozenset({"std.provider"})  # the package set's Provider types: never a `session` service (session.md change 1)


def limit(s: SessionsState, name: str) -> Any:
    return s.limits.get(name, LIMITS[name])


def fill(v: Any, principal: str) -> Any:
    """A call template with ``{principal}`` filled in (a principal is one safe path segment)."""
    if isinstance(v, str):
        return v.replace("{principal}", principal)
    if isinstance(v, list):
        return [fill(x, principal) for x in v]
    if isinstance(v, dict):
        return {k: fill(x, principal) for k, x in v.items()}
    return v


def base36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while True:
        n, d = divmod(n, 36)
        out = digits[d] + out
        if not n:
            return out


def owes_end(services: list[dict]) -> bool:
    """A failed creation may owe an end call: some provisioned service has one (§9)."""
    return any(svc["kind"] == "provisioned" and svc.get("end") is not None for svc in services)


def assertion_exp(claims: dict) -> int | None:
    """The expiry of a verified assertion (§7), from its claims (``authz.verify_assertion``), in seconds rounded up."""
    exp = claims.get("exp")
    return math.ceil(exp) if isinstance(exp, (int, float)) and not isinstance(exp, bool) else None


def services_error(services: Any, grants: dict) -> str | None:
    """Why a services configuration is not one, or ``None``."""
    names = set()
    for svc in services:
        if not isinstance(svc.get("name"), str) or svc.get("kind") not in KINDS:
            return f"service {svc!r}: a name and a kind of {KINDS}"
        if svc["name"] in names:
            return f"service {svc['name']!r}: twice"
        names.add(svc["name"])
        if svc["kind"] == "session":
            if not isinstance(svc.get("type"), str):
                return f"service {svc['name']!r}: a type"
            if svc["type"] in PROVIDERS:     # session.md change 1: a session's Providers are under the managed tree
                return f"service {svc['name']!r}: session_provider_type: a Provider is provisioned from a managed Provider"
            if not isinstance(svc.get("init", {}), dict) or "parent" in svc.get("init", {}):
                return f"service {svc['name']!r}: init is an object without parent"
            continue
        if svc.get("grant") not in grants:
            return f"service {svc['name']!r}: grant {svc.get('grant')!r} is not one of the Provider's"
        if svc["kind"] in ("scoped", "provisioned") and not isinstance(svc.get("call"), dict):
            return f"service {svc['name']!r}: a call"
        b = svc.get("bind")
        if b is not None and (svc["kind"] != "provisioned" or not isinstance(b, dict) or b.get("grant") not in grants
                              or not isinstance(b.get("call"), dict) or not isinstance(b.get("field"), str)):
            return f"service {svc['name']!r}: bind is {{grant, call, field, op?}} on a provisioned service"
        if svc.get("end") is not None and (svc["kind"] != "provisioned" or not isinstance(svc["end"], dict)):
            return f"service {svc['name']!r}: end is a call to a provisioned service at the session's end"
        if svc.get("lend") is not None and (svc["kind"] != "provisioned" or not isinstance(svc["lend"], dict)):
            return f"service {svc['name']!r}: lend is the call through a provisioned service's handover end for a target's end"
    return None


def target_error(target: Any, grants: dict) -> str | None:
    if not isinstance(target, dict) or not isinstance(target.get("type"), str):
        return "target: a type"
    if target.get("admin") is not None and target["admin"] not in grants:
        return f"target: admin {target['admin']!r} is not one of the Provider's grants"
    if target.get("interaction") is not None and not isinstance(target["interaction"], str):
        return "target: interaction is a type"
    return None


def limits_error(limits: Any) -> str | None:
    if not isinstance(limits, dict) or not set(limits) <= set(LIMITS) or not isinstance(limits.get("session_limits", {}), dict):
        return f"limits: an object of {sorted(LIMITS)}"
    if any(not isinstance(v, int) or isinstance(v, bool) or v < 1 for k, v in limits.items() if k != "session_limits"):
        return "limits: each a positive integer"
    return None


# ---- what each state has to do: pure reads of the committed state (A.5) ----------------------------------------


def allowed(s: SessionsState, sid: str) -> list[dict]:
    return [svc for svc in s.services if svc["name"] in s.sessions[sid].allowed]


def asks_due(s: SessionsState) -> dict[str, list[tuple[str, str, str, dict]]]:
    """``ASK``'s work: per ``asking`` session, ``(purpose, service, grant, request)`` for each end it lacks that is not
    asked for: a service's end (``END``), or the end to bind to a provisioned one (``BIND_END``)."""
    asked = {(c.purpose, c.about) for c in s.calls.values()}
    due: dict[str, list[tuple[str, str, str, dict]]] = {}
    for sid, m in s.making.items():
        x = s.sessions[sid]
        if x.status is not Stage.ASKING:
            continue
        for svc in allowed(s, sid):
            name, bind, about = svc["name"], svc.get("bind"), f"{sid} {svc['name']}"
            if svc["kind"] in ("scoped", "provisioned") and name not in m.ends and (END, about) not in asked:
                due.setdefault(sid, []).append((END, name, svc["grant"], fill(svc["call"], x.principal)))
            if bind and name not in m.bound and name not in m.to_bind \
                    and not asked & {(BIND_END, about), (BIND, about)}:
                due.setdefault(sid, []).append((BIND_END, name, bind["grant"], fill(bind["call"], x.principal)))
    return due


def binds_due(s: SessionsState) -> list[tuple[str, dict]]:
    """``BIND``'s work: ``(sid, service)`` whose handover end and end to bind are both here, not yet bound."""
    return [(sid, svc) for sid, m in s.making.items() if s.sessions[sid].status is Stage.ASKING
            for svc in allowed(s, sid) if svc.get("bind") and svc["name"] not in m.bound
            and svc["name"] in m.ends and svc["name"] in m.to_bind]


def creations_due(s: SessionsState) -> list[str]:
    """``CREATE``'s work: ``asking`` sessions with every end here and every bind done."""
    return [sid for sid, m in s.making.items() if s.sessions[sid].status is Stage.ASKING
            and all(svc["name"] in m.ends for svc in allowed(s, sid) if svc["kind"] in ("scoped", "provisioned"))
            and all(svc["name"] in m.bound for svc in allowed(s, sid) if svc.get("bind"))]


def returns_due(s: SessionsState) -> list[str]:
    """``RETURN``'s work: failed sessions with an end call to send, an end to give back, or nothing left to wait for."""
    return [sid for sid, m in s.making.items() if s.sessions[sid].status is Stage.FAILED
            and (any(r.call is None or not r.sent or r.answered for r in m.returning)
                 or not m.returning and not any(c.about.startswith(sid + " ") for c in s.calls.values()))]


def retirements_due(s: SessionsState) -> list[str]:
    """``RETIRE``'s work: the oldest finished records beyond ``keep_finished``, each principal's oldest ``created`` beyond
    ``keep_created``, then all principals' oldest ``created`` beyond ``keep_created_total``; never one in flight, owed or
    held."""
    def oldest(sids: list[str], keep: int) -> list[str]:
        return sorted(sids, key=lambda k: s.sessions[k].n)[:max(len(sids) - keep, 0)]
    free = [k for k, x in s.sessions.items() if k not in s.making and not x.held]
    gone = oldest([k for k in free if s.sessions[k].status in (Stage.DENIED, Stage.FAILED)], limit(s, "keep_finished"))
    created = [k for k in free if s.sessions[k].status is Stage.CREATED]
    for principal in sorted({s.sessions[k].principal for k in created}):
        gone += oldest([k for k in created if s.sessions[k].principal == principal], limit(s, "keep_created"))
    return gone + oldest([k for k in created if k not in gone], limit(s, "keep_created_total"))


class SessionProvider(Service[SessionsState], StandardExecutor[SessionsState]):
    type = "std.sessions"
    control_field = "step"
    INIT = ("grants", "services", "descriptions", "target", "limits")

    @staticmethod
    def alias_of(x: Any) -> str | None:
        return "sessions"                   # bound by its Worker when created at run time (user-api.md §2.2)

    @classmethod
    def descriptor(cls) -> None:
        """None: whether its configuration is one is more than a schema can say, so it is created where its code is."""

    def check(self, before: SessionsState | None, after: SessionsState) -> bool:
        """A.3's invariants: the counts are those of the records; a record's principal and decision never change, its
        status only from ``asking``; a record leaves only when nothing of it is in flight, owed or held."""
        counted = after.held_count == sum(x.held for x in after.sessions.values()) and after.open_count == len(after.making) \
            and after.held_reserved == sum(m.reserved for m in after.making.values()) \
            and after.held_count + after.held_reserved <= limit(after, "keep_held") \
            and all(sid in after.sessions for sid in after.making) \
            and all(not x.held or x.status is Stage.FAILED for x in after.sessions.values())
        if before is None:
            return super().check(None, after) and counted and services_error(after.services, after.grants) is None \
                and target_error(after.target, after.grants) is None and limits_error(after.limits) is None
        # A.5: a call is started only by the state that owns it; a session is made only by CREATE, retired only by RETIRE
        started = {c.purpose for k, c in after.calls.items() if k not in before.calls}
        if not started <= STARTS.get(before.step, set()) or before.step is not Step.CREATE and any(
                x.status is Stage.CREATED and before.sessions[sid].status is not Stage.CREATED
                for sid, x in after.sessions.items() if sid in before.sessions) \
                or before.step is not Step.RETIRE and not set(before.sessions) <= set(after.sessions):
            return False
        return counted and before.next_n <= after.next_n and before.retired_exp <= after.retired_exp and all(
            (x.principal, x.allowed, x.n) == ((y := after.sessions[sid]).principal, y.allowed, y.n)
            and (x.status is y.status or x.status is Stage.ASKING) if sid in after.sessions
            else sid not in before.making and not x.held and x.status is not Stage.ASKING and x.exp <= after.retired_exp
            for sid, x in before.sessions.items())

    def needs(self, s: SessionsState) -> set:
        return super().needs(s) | {*s.grants.values()} | {e for m in s.making.values()
                                                          for e in (*m.ends.values(), *m.to_bind.values(), *(r.end for r in m.returning))}

    # ---- inputs ------------------------------------------------------------------------------------------------

    @on_input()
    def take_input(self, ctx: HandlerContext[SessionsState], body: bytes) -> None:
        value, s = json_input(body) or {}, ctx.state
        if value.get("op") == "acknowledge":
            s.refused += not self.acknowledge(s, value)
            return
        sid = value.get("session")
        claims = authz.verify_assertion(value.get("assertion"), "sessions") if value.get("op") == "createSession" else None
        exp = assertion_exp(claims) if claims is not None else None
        owes = owes_end(s.services)
        if claims is None or exp is None or not isinstance(sid, str) or not SESSION_ID.match(sid) or sid in s.sessions \
                or claims.get("session") != sid or exp <= s.retired_exp \
                or s.open_count >= limit(s, "max_open") or owes and s.held_count + s.held_reserved >= limit(s, "keep_held"):
            s.refused += 1                  # nothing is asked of any service; the gateway reads why from the counts
            return
        sub, n = claims["sub"], s.next_n
        s.next_n += 1
        # a principal fills call templates (a Workspace scope /users/{principal}): one path segment
        if not isinstance(sub, str) or not PRINCIPAL.match(sub) or not authz.allow(sub, "createSession"):
            s.sessions[sid] = Session(Stage.DENIED, str(sub)[:128], n=n, exp=exp)
            return
        allowed = [svc["name"] for svc in s.services if authz.allow(sub, "use:" + svc["name"])]
        s.sessions[sid] = Session(Stage.ASKING, sub, allowed, n=n, exp=exp, alias=f"session.{sid}-{base36(n)}")
        s.making[sid] = Making(reserved=owes)
        s.open_count += 1
        s.held_reserved += owes

    @staticmethod
    def acknowledge(s: SessionsState, value: dict) -> bool:
        """A7: the operator takes over what a failed creation left unconfirmed, once no end call is out."""
        claims = authz.verify_assertion(value.get("assertion"), "sessions")
        sid = value.get("session")
        x = s.sessions.get(sid) if isinstance(sid, str) else None
        if claims is None or x is None or not x.held or sid in s.making or not isinstance(claims.get("sub"), str) \
                or not authz.allow(claims["sub"], "sessions:acknowledge"):
            return False
        x.held, x.acknowledged_by = False, claims["sub"][:128]
        s.held_count -= 1
        return True

    # ---- answers -----------------------------------------------------------------------------------------------

    def answered(self, ctx: HandlerContext[SessionsState], key: int, call: Pending, out: dict) -> None:
        s = ctx.state
        sid, name = call.about.split(" ", 1)
        m, x = s.making.get(sid), s.sessions.get(sid)
        if m is None or x is None:
            return                          # nothing of it is left to change (no call of a session outlives its Making)
        end = P.ep(P.ok_end(out)) if P.outcome(out) == "ok" else None
        if call.purpose == RETURN:
            x.cleanup[name] = bounds.fit(out, CLEANUP, ran=True)
            for r in m.returning:
                if r.name == name and r.call is not None and r.sent:
                    r.answered = True       # not ``ok``: the record stays ``held`` (no silence or time clears it)
            return
        if x.status is Stage.FAILED:        # a late answer: what it brings goes back too
            if call.purpose != BIND and ctx.owns(end):
                assert end is not None
                self.to_return(s, sid, m, name, end, call.purpose == END)
            elif call.purpose == BIND and P.outcome(out) != "ok":
                self.bind_end_back(ctx, s, sid, m, name, call)
            return
        if P.outcome(out) != "ok" or call.purpose != BIND and not ctx.owns(end):
            said = out.get("refused") if P.outcome(out) == "refused" else P.outcome(out) if P.outcome(out) != "ok" else "no end"
            self.fail(s, sid, m, f"{name}: {said}"[:WHY])
            if call.purpose == BIND:
                self.bind_end_back(ctx, s, sid, m, name, call)
        elif call.purpose == BIND:
            m.bound.append(name)
        else:
            assert end is not None  # owned: checked above
            (m.ends if call.purpose == END else m.to_bind)[name] = end

    def bind_end_back(self, ctx: HandlerContext[SessionsState], s: SessionsState, sid: str, m: Making, name: str, call: Pending) -> None:
        """A refused ``bind`` gives the end it carried back to its sender (sandbox.md B6): it goes back to its own service."""
        svc = next(v for v in s.services if v["name"] == name)
        given = P.ep(call.req.get(svc["bind"]["field"]))
        if given is not None and ctx.owns(given) and all(r.end != given for r in m.returning):
            self.to_return(s, sid, m, name, given, False)

    def fail(self, s: SessionsState, sid: str, m: Making, why: str) -> None:
        """§5 ``failed``: nothing is made; every end obtained goes back, a provisioned handover end after its end call."""
        x = s.sessions[sid]
        x.status, x.left, x.why = Stage.FAILED, sorted(m.ends), why
        for name, e in sorted(m.ends.items()):
            self.to_return(s, sid, m, name, e, True)
        for name, e in sorted(m.to_bind.items()):
            self.to_return(s, sid, m, name, e, False)
        m.ends, m.to_bind = {}, {}

    @staticmethod
    def to_return(s: SessionsState, sid: str, m: Making, name: str, e: Endpoint, handover: bool) -> None:
        svc = next(v for v in s.services if v["name"] == name)
        call = svc.get("end") if handover and svc["kind"] == "provisioned" else None
        m.returning.append(Return(name, e, call))
        x = s.sessions[sid]
        if call is not None and not x.held:     # an end call is owed: the reserved place becomes the held one
            x.held = True
            s.held_count += 1
            if m.reserved:
                m.reserved = False
                s.held_reserved -= 1

    # ---- the state functions (A.5) ---------------------------------------------------------------------------------
    # Each begins with the bookkeeping K (``tend``: answers owed, ``release``, returned channels closed), which starts no
    # request; each but ``SELECT`` ends by entering ``SELECT``, in its last commit.

    @state(Step.SELECT)
    def select(self, ctx: TransitionContext[SessionsState]) -> None:
        """Waits for: inputs and answers. Sends: K's only. Next: the first state with work (ASK, BIND, CREATE, RETURN,
        RETIRE), or rests."""
        s = ctx.state
        self.tend(ctx)
        if asks_due(s):
            ctx.enter(Step.ASK)
        elif binds_due(s):
            ctx.enter(Step.BIND)
        elif creations_due(s):
            ctx.enter(Step.CREATE)
        elif returns_due(s):
            ctx.enter(Step.RETURN)
        elif retirements_due(s):
            ctx.enter(Step.RETIRE)

    @state(Step.ASK)
    def ask(self, ctx: TransitionContext[SessionsState]) -> None:
        """Waits for: an ``asking`` session lacking an end not asked for. Sends: ``END`` and ``BIND_END`` calls of every
        session together (independent), one commit per session. Next: SELECT."""
        s = ctx.state
        self.tend(ctx)
        for n, (sid, due) in enumerate(asks_due(s).items()):
            if n:
                ctx.commit()
            for purpose, name, grant, req in due:
                self.call(ctx, s.grants[grant], req, purpose, f"{sid} {name}")
        ctx.enter(Step.SELECT)

    @state(Step.BIND)
    def bind(self, ctx: TransitionContext[SessionsState]) -> None:
        """Waits for: both ends of a ``bind`` service recorded (answers to an earlier ``ASK``). Sends: ``BIND`` through
        the handover end, which only this executor holds, with the end to bind transferred: the new executor is bound to
        that end alone. One commit. Next: SELECT."""
        s = ctx.state
        self.tend(ctx)
        for sid, svc in binds_due(s):
            m, name, b = s.making[sid], svc["name"], svc["bind"]
            given = m.to_bind.pop(name)
            self.call(ctx, m.ends[name], {"op": b.get("op", "bind"), b["field"]: P.ref(given)}, BIND, f"{sid} {name}")
            ctx.transfer(given, via=m.ends[name])
        ctx.enter(Step.SELECT)

    @state(Step.CREATE)
    def create(self, ctx: TransitionContext[SessionsState]) -> None:
        """Waits for: an ``asking`` session with every end here and every bind done. Sends: per session, in one commit
        of its own, the session's own executors, ``R`` with exactly the allowed names, then ``U``; this executor keeps
        none of the session's ends. Next: SELECT."""
        s = ctx.state
        self.tend(ctx)
        for n, sid in enumerate(creations_due(s)):
            if n:
                ctx.commit()
            m, x = s.making[sid], s.sessions[sid]
            principal = x.principal
            table: dict[str, Endpoint] = {}
            scoped: dict[str, Endpoint] = {}
            lend: dict[str, dict] = {}
            children: dict[str, Endpoint] = {}
            closers: dict[str, Closer] = {}
            for svc in allowed(s, sid):
                name = svc["name"]
                match svc["kind"]:
                    case "scoped":
                        scoped[name] = m.ends[name]
                    case "provisioned" if svc.get("lend") is not None:
                        # its handover end is the management end: ``U`` keeps it, for the end call and for each target's
                        # own end (``lend``, e.g. a Sandbox's ``narrow``); no plain duplicate of it goes anywhere
                        scoped[name], lend[name] = m.ends[name], fill(svc["lend"], principal)
                        if svc.get("end") is not None:
                            closers[name] = Closer(m.ends[name], svc["end"])
                    case "provisioned":
                        table[name] = m.ends[name]
                        if svc.get("end") is not None:      # ``U`` keeps an end of its own, for the end call
                            closers[name] = Closer(ctx.duplicate(m.ends[name]), svc["end"])
                    case "session":         # another package's type, by name, from its descriptor (worker-package.md §5)
                        children[name] = ctx.spawn(svc["type"], lambda me, svc=svc: {**svc.get("init", {}), "parent": P.ref(me)})
                        table[name] = ctx.duplicate(children[name])
                    case "shared":
                        table[name] = ctx.duplicate(s.grants[svc["grant"]])
            entries = {k: {"end": P.ref(e), "desc": s.descriptions.get(k)} for k, e in table.items()}
            r = ctx.spawn("std.registry", lambda me, entries=entries: {"table": entries, "admins": [P.ref(me)]})
            for e in table.values():
                ctx.transfer(e, via=r)
            admin = s.target.get("admin")
            admin_to = ctx.duplicate(s.grants[admin]) if admin is not None else None
            target = fill({k: v for k, v in s.target.items() if k != "admin"}, principal)
            assert x.alias is not None      # set at admission
            u = ctx.spawn(UserSession, SessionState(
                principal=principal, session=sid, alias=x.alias, r=r, scoped=scoped, lend=lend, children=children,
                closers=closers, descs={k: s.descriptions[k] for k in scoped if k in s.descriptions}, target=target,
                limits=dict(limit(s, "session_limits")), admin_to=admin_to,
                # a lent end has carried this executor's calls (a Sandbox's ``bind``) and maybe a release: U's keys on
                # it start above every key this executor ever used (SEL4: a key is never used again on a channel)
                next_key=s.next_key))
            for e in (r, *scoped.values(), *children.values(),
                      *(c.end for c in closers.values() if c.end not in scoped.values()), *([admin_to] if admin_to is not None else [])):
                ctx.transfer(e, via=u)
            ctx.transfer(u, via=u)
            x.status = Stage.CREATED
            del s.making[sid]
            s.open_count -= 1
            if m.reserved:
                s.held_reserved -= 1
        ctx.enter(Step.SELECT)

    @state(Step.RETURN)
    def give_back_failed(self, ctx: TransitionContext[SessionsState]) -> None:
        """Waits for: a failed session with an end call to send, an end to give back, or nothing left out. Sends: each
        end call once (``sent``), each end given back once no call uses it; one commit per session. When nothing is
        left the record leaves ``making``, and ``held`` when every end call was answered ``ok``. Next: SELECT."""
        s = ctx.state
        self.tend(ctx)
        for n, sid in enumerate(returns_due(s)):
            if n:
                ctx.commit()
            m, x = s.making[sid], s.sessions[sid]
            for r in list(m.returning):
                if r.call is not None and not r.sent:
                    if ctx.owns(r.end) and not ctx.owns(r.end.dual):
                        r.sent = True
                        self.call(ctx, r.end, r.call, RETURN, f"{sid} {r.name}")
                        continue
                    x.cleanup[r.name] = P.refused("returned")   # its executor gave its end back first: nobody to ask
                    r.call = None
                if r.call is None or r.answered:
                    if ctx.owns(r.end):
                        ctx.transfer(r.end, via=r.end)
                    m.returning.remove(r)
            if m.returning or any(c.about.startswith(sid + " ") for c in s.calls.values()):
                continue
            del s.making[sid]
            s.open_count -= 1
            if m.reserved:
                s.held_reserved -= 1
            if x.held and x.cleanup and all(P.outcome(o) == "ok" for o in x.cleanup.values()):
                x.held = False
                s.held_count -= 1
        ctx.enter(Step.SELECT)

    @state(Step.RETIRE)
    def retire(self, ctx: TransitionContext[SessionsState]) -> None:
        """Waits for: records beyond the policy (§9). Sends: nothing. ``retired_exp`` keeps what refuses a repeat of
        any of them. One commit. Next: SELECT."""
        s = ctx.state
        self.tend(ctx)
        for sid in retirements_due(s):
            s.retired_exp = max(s.retired_exp, s.sessions.pop(sid).exp)
        ctx.enter(Step.SELECT)
