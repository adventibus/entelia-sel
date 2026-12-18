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
  session member, and so is every executor it spawns (SEL19): e.g. the session's own provider of subagents.

A session goes ``asking → created``, or ``failed`` when a service refuses. When every end has come, one commit
makes ``R``, with exactly the allowed names, their descriptions and its first admin end, its own spawn end
(TableGranted, AdminInitial), and ``U``, given ``R``'s other end, the scoped ends and the ``target`` of tasks. The
Provider keeps none of the session's ends. Those a failed session had obtained stay with the Provider, unused, and
are named in its record (``left``). The assertion is verified, never committed."""

from __future__ import annotations

import enum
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
END, BIND_END, BIND = "session.end", "session.bind_end", "session.bind"      # what a call of ours is for


class Stage(enum.Enum):
    ASKING = "asking"
    CREATED = "created"
    DENIED = "denied"
    FAILED = "failed"


class Session(State):
    omit_defaults = ("left",)
    status: Stage
    principal: str
    allowed: list[str] = []                 # the decision
    left: list[str] | None = None           # failed: the services whose ends had come


class Making(State):
    """What a session in ``asking`` has so far, by service."""
    ends: dict[str, Endpoint] = {}
    to_bind: dict[str, Endpoint] = {}       # what is to be bound to the new executor
    bound: list[str] = []


class SessionsState(ServiceState):
    omit_defaults = (*ServiceState.omit_defaults, "making")
    format: int = 3
    grants: dict[str, Endpoint] = {}        # the ends the definition gives it, by name
    services: list[dict] = []               # [{name, kind, grant?, call?, bind?, end?, type?, init?}]
    descriptions: dict = {}                 # Δ_SP: a description per service name
    target: dict = {"type": "std.agent"}    # what a session's tasks go to
    sessions: dict[str, Session] = {}
    making: dict[str, Making] = {}
    refused: int = 0


def fill(v: Any, principal: str) -> Any:
    """A call template with ``{principal}`` filled in (a principal is one safe path segment)."""
    if isinstance(v, str):
        return v.replace("{principal}", principal)
    if isinstance(v, list):
        return [fill(x, principal) for x in v]
    if isinstance(v, dict):
        return {k: fill(x, principal) for k, x in v.items()}
    return v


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
    return None


class SessionProvider(Service[SessionsState], StandardExecutor[SessionsState]):
    type = "std.sessions"
    INIT = ("grants", "services", "descriptions", "target")

    @staticmethod
    def alias_of(x: Any) -> str | None:
        return "sessions"                   # bound by its Worker when created at run time (user-api.md §2.2)

    @classmethod
    def descriptor(cls) -> None:
        """None: whether its configuration is one is more than a schema can say, so it is created where its code is."""

    def check(self, before: SessionsState | None, after: SessionsState) -> bool:
        if before is None:
            return super().check(None, after) and services_error(after.services, after.grants) is None
        return all(sid in after.sessions and (x.principal, x.allowed) == ((y := after.sessions[sid]).principal, y.allowed)
                   and (x.status is y.status or x.status is Stage.ASKING) for sid, x in before.sessions.items())

    def needs(self, s: SessionsState) -> set:
        return super().needs(s) | {*s.grants.values()} | {e for m in s.making.values() for e in (*m.ends.values(), *m.to_bind.values())}

    @on_input()
    def take_input(self, ctx: HandlerContext[SessionsState], body: bytes) -> None:
        value, s = json_input(body) or {}, ctx.state
        sid = value.get("session")
        claims = authz.verify_assertion(value.get("assertion"), "sessions") if value.get("op") == "createSession" else None
        if claims is None or not isinstance(sid, str) or not SESSION_ID.match(sid) or sid in s.sessions or claims.get("session") != sid \
                or bounds.size(s.to_value()) > bounds.payload() // 2:   # the record of every session stays
            s.refused += 1
            return
        sub = claims["sub"]
        # a principal fills call templates (a Workspace scope /users/{principal}): one path segment
        if not isinstance(sub, str) or not PRINCIPAL.match(sub) or not authz.allow(sub, "createSession"):
            s.sessions[sid] = Session(Stage.DENIED, str(sub))
            return
        s.sessions[sid] = Session(Stage.ASKING, sub, [svc["name"] for svc in s.services if authz.allow(sub, "use:" + svc["name"])])
        s.making[sid] = Making()

    def answered(self, ctx: HandlerContext[SessionsState], key: int, call: Pending, out: dict) -> None:
        s = ctx.state
        sid, name = call.about.split(" ", 1)
        m = s.making.get(sid)
        if m is None:
            return                          # it has failed already: its call is settled, and nothing else changes
        end = P.ep(P.ok_end(out)) if P.outcome(out) == "ok" else None
        if P.outcome(out) != "ok" or call.purpose != BIND and not ctx.owns(end):
            x = s.sessions[sid]
            x.status, x.left = Stage.FAILED, sorted(m.ends)
            del s.making[sid]
        elif call.purpose == BIND:
            m.bound.append(name)
        else:
            assert end is not None  # owned: checked above
            (m.ends if call.purpose == END else m.to_bind)[name] = end

    @state()
    def serve(self, ctx: TransitionContext[SessionsState]) -> None:
        s = ctx.state
        self.tend(ctx)
        for sid, m in list(s.making.items()):
            asked = {(c.purpose, c.about) for c in s.calls.values()}
            waits = False
            for svc in self.allowed(s, sid):
                name, bind, principal = svc["name"], svc.get("bind"), s.sessions[sid].principal
                if svc["kind"] in ("scoped", "provisioned") and name not in m.ends:
                    waits = True
                    if (END, f"{sid} {name}") not in asked:
                        self.call(ctx, s.grants[svc["grant"]], fill(svc["call"], principal), END, f"{sid} {name}")
                if not bind or name in m.bound:
                    continue
                waits = True
                if name in m.ends and name in m.to_bind:
                    # through the handover end, which only this executor holds: the new one is bound to that end alone
                    given = m.to_bind.pop(name)
                    self.call(ctx, m.ends[name], {"op": bind.get("op", "bind"), bind["field"]: P.ref(given)}, BIND, f"{sid} {name}")
                    ctx.transfer(given, via=m.ends[name])
                elif name not in m.to_bind and not asked & {(BIND_END, f"{sid} {name}"), (BIND, f"{sid} {name}")}:
                    self.call(ctx, s.grants[bind["grant"]], fill(bind["call"], principal), BIND_END, f"{sid} {name}")
            ctx.commit()
            if not waits:
                self.create(ctx, sid, m)
                ctx.commit()

    @staticmethod
    def allowed(s: SessionsState, sid: str) -> list[dict]:
        return [svc for svc in s.services if svc["name"] in s.sessions[sid].allowed]

    def create(self, ctx: TransitionContext[SessionsState], sid: str, m: Making) -> None:
        """One commit: the session's own executors, then ``R`` with exactly the allowed names, then ``U``; this
        executor keeps none of the session's ends."""
        s, principal = ctx.state, ctx.state.sessions[sid].principal
        table: dict[str, Endpoint] = {}
        scoped: dict[str, Endpoint] = {}
        children: dict[str, Endpoint] = {}
        closers: dict[str, Closer] = {}
        for svc in self.allowed(s, sid):
            name = svc["name"]
            match svc["kind"]:
                case "scoped":
                    scoped[name] = m.ends[name]
                case "provisioned":
                    table[name] = m.ends[name]
                    if svc.get("end") is not None:      # ``U`` keeps an end of its own, for the end call
                        closers[name] = Closer(ctx.duplicate(m.ends[name]), svc["end"])
                case "session":             # another package's type, by name, from its descriptor (worker-package.md §5)
                    children[name] = ctx.spawn(svc["type"], lambda me, svc=svc: {**svc.get("init", {}), "parent": P.ref(me)})
                    table[name] = ctx.duplicate(children[name])
                case "shared":
                    table[name] = ctx.duplicate(s.grants[svc["grant"]])
        entries = {n: {"end": P.ref(e), "desc": s.descriptions.get(n)} for n, e in table.items()}
        r = ctx.spawn("std.registry", lambda me: {"table": entries, "admins": [P.ref(me)]})
        for e in table.values():
            ctx.transfer(e, via=r)
        u = ctx.spawn(UserSession, SessionState(
            principal=principal, session=sid, alias=f"session.{sid}", r=r, scoped=scoped, children=children, closers=closers,
            descs={n: s.descriptions[n] for n in scoped if n in s.descriptions}, target=fill(s.target, principal)))
        for e in (r, *scoped.values(), *children.values(), *(c.end for c in closers.values())):
            ctx.transfer(e, via=u)
        ctx.transfer(u, via=u)
        s.sessions[sid].status = Stage.CREATED
        del s.making[sid]
