"""The Session Provider (SEL7, SEL9; docs/spec/programs.md §8).

**Session Provider** (exposed, alias ``sessions``) takes ``createSession`` inputs, verifies the
ingress assertion (VerifiedAuth) and ``Allow(principal, createSession)``, and builds the session from
its configuration (``services``, set by the system definition; nothing about any service is written
here). Each service the principal is allowed (``Allow(principal, use:<name>)``) is one of:

- ``shared``: the table entry is a new end to the service the Provider holds a grant for;
- ``scoped``: a keyed call to the grant (``call``, ``{principal}`` filled in) answers an end the
  service made for this principal (a Workspace scope, an Auth binding). It goes to ``U``, never to
  the table: scoped access is made by the service and passed on by its holder (SEL11, SEL18 item 9);
- ``provisioned``: a keyed call to a provider grant answers a new executor's handover end, the table
  entry; with ``bind``, a second call obtains an end from another grant and the handover end
  carries it to the new executor (``{op, <field>: end}``), so it is bound to that end alone;
- ``session``: a new executor of ``type`` made for this session, with ``init`` if given, whose
  ``parent`` is ``U`` (``U`` keeps its spawn end; the table gets a new end to it). Made in the
  session's creation commit, it is a session member, and so is every executor it spawns (SEL19):
  e.g. the session's own provider of subagents.

When every end has come, one commit creates ``R`` — the table (TableGranted), the descriptions of
those names (``Δ_SP`` restricted to them) and its first admin end, its own spawn end
(AdminInitial: ``R`` keeps ``e⁻``, ``U`` gets ``e⁺``) — and ``U``, given ``e⁺``, the scoped ends and
the task ``target``. The Provider keeps none of the session's ends. The assertion is verified,
never committed."""

from __future__ import annotations

import re
from typing import Any

from entelia import (
    ABSENT,
    OWN,
    Endpoint,
    Idle,
    Keyed,
    handle,
    invariant,
    on_input,
    transition,
)
from entelia import initial as initial_predicate
from entelia_std import authz
from entelia_std import protocol as P
from entelia_std.base import Standard, StdState, json_input
from entelia_std.fragments import Caller, Invalid, Server

from .user import SessionState, UserSession

SESSION_ID = re.compile(r"^[a-z0-9]{8,32}$")
PRINCIPAL = re.compile(r"^(?!\.{1,2}$)[A-Za-z0-9._@+-]{1,128}$")  # one path segment, not . or ..
KINDS = ("shared", "scoped", "provisioned", "session")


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
    if not isinstance(services, list):
        return "services: a list"
    names = set()
    for svc in services:
        if not isinstance(svc, dict) or not isinstance(svc.get("name"), str) or svc.get("kind") not in KINDS:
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


class SessionsState(StdState):
    format: int = 2
    grants: dict[str, Endpoint] = {}  # the ends the definition gives it, by name
    services: list = []  # [{name, kind, grant?, call?, bind?, type?}], see the module
    descriptions: dict = {}  # Δ_SP: a description per service name
    target: dict = {"type": "std.agent"}  # what a session's tasks go to
    sessions: dict = {}  # id → {status, principal}
    pending: dict = {}  # id → {principal, asked, ends: {name: end}, binds: {name: "wait"|"sent"|"done"}}
    refused: int = 0


def decide(s: SessionsState, principal: str) -> list[str]:
    """``A(u, c, Λ)`` (SEL7.2): the names the principal may use, decided once, at intake, by the
    Worker's policy, and recorded in the pending session. Every later step reads the record, never
    the policy (construction-review.md F4): a policy change during the construction cannot change
    which ends it waits for or which names the table gets. That the decision still holds at the
    spawn is an external hypothesis on the policy (C3.7), stated in docs/verification."""
    return [svc["name"] for svc in s.services if authz.allow(principal, "use:" + svc["name"])]


def allowed(s: SessionsState, p: dict) -> list[dict]:
    """The services of a pending session's recorded decision."""
    return [svc for svc in s.services if svc["name"] in p["allowed"]]


def waiting_for(s: SessionsState, p: dict) -> list[str]:
    """The ends a pending session still waits for."""
    want = []
    for svc in allowed(s, p):
        if svc["kind"] in ("scoped", "provisioned"):
            want.append(svc["name"])
        if svc.get("bind") and p["binds"].get(svc["name"]) == "wait":  # its end goes with the bind
            want.append(svc["name"] + ":bind")
    return [w for w in want if w not in p["ends"]]


def in_status(g: Any, status: str, also: Any = None) -> str | None:
    """The first session in ``status`` (and satisfying ``also(p)`` on its pending record)."""
    s = g.state
    return next((sid for sid, v in s.sessions.items() if v["status"] == status
                 and (also is None or also(s, s.pending[sid]))), None)


def complete(s: SessionsState, p: dict) -> bool:
    """Every end has come and every bind is done."""
    return not waiting_for(s, p) and all(v == "done" for v in p["binds"].values())


def to_bind(p: dict) -> str | None:
    """A provisioned service whose handover end and bind end have both come, with no bind sent."""
    return next((n for n, st in p["binds"].items() if st == "wait" and n in p["ends"] and n + ":bind" in p["ends"]),
                None)


def end_replies(ok: bool) -> Any:
    """The guard of a reply to one of a session's end calls, ``ok`` or not."""
    def also(c: Any, call: dict, m: Any) -> bool:
        good = P.outcome(m.out) == "ok" and (call["purpose"] == "session.bind" or c.owns(P.ep(P.ok_end(m.out))))
        return call["session"] in c.state.pending and good == ok
    return also


SESSION_EDGES = {"sessions": [(ABSENT, "pending"), (ABSENT, "denied")]}


class SessionProvider(Standard):
    """**Construction** (construction-review.md R3): one keyed machine per session, over
    ``sessions[sid].status``: ``ABSENT → pending | denied`` at intake (an input the assertion does
    not authenticate is counted and changes nothing else); ``pending → asking`` when its calls are
    sent; ``asking → created`` in the commit that makes ``R`` and ``U``; ``asking → failed`` when a
    call is refused (the ends already obtained stay with the Provider, unused). Its decision
    ``A(u,c,Λ)`` is recorded at intake (``decide``). Replies are read only as answers to the
    session's own calls (``Caller``)."""

    type = "std.sessions"
    State = SessionsState
    idle = Idle.RELEASE  # exposed: never rests (K4)
    uses_env = False
    keyed = (Keyed("sessions", status="status"),)
    fragments = (Server(set()), OWN, Caller, Invalid)

    @staticmethod
    def alias_of(x: Any) -> str | None:
        return "sessions"  # bound by its Worker when created at run time (user-api.md §2.2)

    @initial_predicate
    def configured(self, s: SessionsState) -> bool:
        """Its configuration is one (a ``create`` with a bad one is refused ``bad_init``)."""
        return services_error(s.services, s.grants) is None

    @invariant
    def pending_exactly_in_progress(self, s: SessionsState) -> bool:
        return set(s.pending) == {sid for sid, v in s.sessions.items() if v["status"] in ("pending", "asking")} \
            and all(s.sessions[sid]["allowed"] == p["allowed"] for sid, p in s.pending.items())

    @on_input(bytes, when=lambda c, body: json_input(body) is not None, moves=SESSION_EDGES)
    def take_input(self, c: Any, body: bytes) -> None:
        value, s = json_input(body), c.state
        sid = value.get("session")
        claims = authz.verify_assertion(value.get("assertion"), "sessions")
        if value.get("op") != "createSession" or claims is None or not isinstance(sid, str) \
                or not SESSION_ID.match(sid) or sid in s.sessions or claims.get("session") != sid:
            s.refused += 1
            return
        sub = claims["sub"]
        # a principal fills call templates (a Workspace scope /users/{principal}): one path segment
        if not isinstance(sub, str) or not PRINCIPAL.match(sub) or not authz.allow(sub, "createSession"):
            s.sessions[sid] = {"status": "denied", "principal": sub}
            return
        decision = decide(s, sub)  # A(u, c, Λ), recorded with the session and never re-read from the policy
        s.sessions[sid] = {"status": "pending", "principal": sub, "allowed": decision}
        s.pending[sid] = {"principal": sub, "allowed": decision, "ends": {}, "binds": {}}

    @transition(moves={"sessions": [("pending", "asking")]}, when=lambda g: in_status(g, "pending") is not None)
    def ask(self, tx: Any) -> None:
        """The keyed calls for a session's scoped and provisioned services."""
        s = tx.state
        sid = in_status(tx, "pending")
        p = s.pending[sid]
        s.sessions[sid]["status"] = "asking"
        for svc in allowed(s, p):
            if svc["kind"] in ("scoped", "provisioned"):
                Caller.send(tx, s.grants[svc["grant"]], fill(svc["call"], p["principal"]), "session.end",
                            session=sid, what=svc["name"])
            if svc.get("bind"):
                p["binds"][svc["name"]] = "wait"
                b = svc["bind"]
                Caller.send(tx, s.grants[b["grant"]], fill(b["call"], p["principal"]), "session.end",
                            session=sid, what=svc["name"] + ":bind")

    @transition(when=lambda g: in_status(g, "asking", lambda s, p: to_bind(p) is not None) is not None)
    def bind(self, tx: Any) -> None:
        """Binds a new executor to its end: the end goes through the handover end ``g``, which only
        this executor holds, so the new executor is bound to it alone."""
        sid = in_status(tx, "asking", lambda s, p: to_bind(p) is not None)
        p = tx.state.pending[sid]
        name = to_bind(p)
        b = next(svc["bind"] for svc in tx.state.services if svc["name"] == name)
        p["binds"][name] = "sent"
        g, e = P.ep(p["ends"][name]), P.ep(p["ends"].pop(name + ":bind"))
        Caller.send(tx, g, {"op": b.get("op", "bind"), b["field"]: P.ref(e)}, "session.bind", session=sid, what=name)
        tx.xfer(e, g)

    @transition(moves={"sessions": [("asking", "created")]},
                when=lambda g: in_status(g, "asking", complete) is not None)
    def create_session(self, tx: Any) -> None:
        self.create(tx, in_status(tx, "asking", complete))

    @handle(P.Reply, when=Caller.replies("session.end", end_replies(True)))
    def end_came(self, c: Any, m: P.Reply) -> None:
        call = Caller.take(c, m)
        c.state.pending[call["session"]]["ends"][call["what"]] = P.ok_end(m.out)

    @handle(P.Reply, when=Caller.replies("session.bind", end_replies(True)))
    def bound(self, c: Any, m: P.Reply) -> None:
        call = Caller.take(c, m)
        c.state.pending[call["session"]]["binds"][call["what"]] = "done"

    @handle(P.Reply, moves={"sessions": [("asking", "failed")]},
            when=lambda c, m: Caller.replies("session.end", end_replies(False))(c, m)
            or Caller.replies("session.bind", end_replies(False))(c, m))
    def call_failed(self, c: Any, m: P.Reply) -> None:
        call = Caller.take(c, m)
        p = c.state.pending.pop(call["session"])
        # the ends it obtained stay with the Provider, unused, and are recorded with the session
        c.state.sessions[call["session"]].update(status="failed", left=sorted(p["ends"]))

    @handle(P.Reply, when=lambda c, m: (call := Caller.matched(c, m)) is not None
            and call["purpose"].startswith("session.") and call["session"] not in c.state.pending)
    def late_reply(self, c: Any, m: P.Reply) -> None:
        """A reply for a session that already failed: its call is settled, nothing else changes."""
        Caller.take(c, m)

    def create(self, tx: Any, sid: str) -> None:
        """One commit: the session's own executors, then ``R`` with exactly the allowed names, then
        ``U``; this executor keeps none of the session's ends."""
        s = tx.state
        p = s.pending.pop(sid)
        principal = p["principal"]
        s.sessions[sid]["status"] = "created"
        table, moved, scoped, children, closers = [], [], {}, {}, {}
        for svc in allowed(s, p):
            name, kind = svc["name"], svc["kind"]
            if kind == "scoped":
                scoped[name] = P.ep(p["ends"][name])
            elif kind == "provisioned":
                table.append([name, p["ends"][name], "dup"])
                moved.append(P.ep(p["ends"][name]))
                if svc.get("end") is not None:  # U keeps an end of its own, for the end call
                    closers[name] = {"end": P.ref(tx.dup(P.ep(p["ends"][name]))), "call": svc["end"], "st": "held"}
            else:
                if kind == "session":  # its parent is U: U keeps the spawn end, the table a new end
                    # another package's type, by name, from its descriptor (worker-package.md §5);
                    # its declared init, if any (a session's own provider: its policies)
                    children[name] = tx.spawn(svc["type"], lambda ends, svc=svc: {**svc.get("init", {}),
                                                                                  "parent": P.ref(ends.spawn)})
                    f = tx.dup(children[name])
                else:
                    f = tx.dup(s.grants[svc["grant"]])
                table.append([name, P.ref(f), "dup"])
                moved.append(f)
        desc = {n: s.descriptions[n] for n, _, _ in table if n in s.descriptions}
        q_r = tx.spawn("std.registry", lambda ends: {"D": table, "desc": desc, "admins": [P.ref(ends.spawn)]})
        for e in moved:
            tx.xfer(e, q_r)
        # U is a member of R (SEL5.4): its environment is its end toward R, and its first commit
        # writes the member notice through it, which R records
        q_u = tx.spawn(UserSession, SessionState(principal=principal, session=sid, alias=f"session.{sid}",
                                                 r=q_r, scoped=scoped, children=children,
                                                 target=fill(dict(s.target), principal),
                                                 descs={n: s.descriptions[n] for n in scoped if n in s.descriptions},
                                                 closers=closers,
                                                 env=P.endpoint_env(P.ref(q_r)), member="due"))
        tx.xfer(q_r, q_u)
        for e in [*scoped.values(), *children.values(), *(P.ep(c["end"]) for c in closers.values())]:
            tx.xfer(e, q_u)
        tx.xfer(q_u, q_u)
