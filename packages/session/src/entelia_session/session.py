"""Session Provider and User executor (SEL7, SEL9; docs/spec/programs.md §8).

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
never committed.

**User executor** ``U`` (exposed by its Worker as ``session.<id>``): ingress record I0–I4 keyed by
the client's key; a request is committed only if BoundAuthorized: the assertion verifies to a
principal ``u``, ``Allow(u, session:<op>)`` holds, and ``u`` is ``U``'s principal or holds a recorded
delegation covering the operation (delegations are added only by the principal's admitted
``delegate`` request). A task goes to a new executor of the configured ``target`` type: for it, ``U``
asks each scoped service for a new end of the same scope (``derive``), then in one commit creates it
with a new end to ``R`` as its environment and those ends as its tools, and sends the task. Prompts
of the session's questions are kept for the user, each named by its channel ι (never reused, so a
stale response after a restore names no prompt and is refused); a response goes through ι, carrying
the responder. Everything a user may see is in ``U``'s committed data (K4 egress, SEL21.4).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from entelia import ABSENT, OWN, Endpoint, Idle, Keyed, handle, invariant, on_input, transition
from entelia import initial as initial_predicate
from entelia import packages
from entelia.initialization import InitError
from entelia_std import authz
from entelia_std import protocol as P
from entelia_std.base import Standard, StdState, json_input
from entelia_std.fragments import Caller, Environment, Invalid, Server

SESSION_ID = re.compile(r"^[a-z0-9]{8,32}$")
PRINCIPAL = re.compile(r"^(?!\.{1,2}$)[A-Za-z0-9._@+-]{1,128}$")  # one path segment, not . or ..
KINDS = ("shared", "scoped", "provisioned", "session")


def digest(req: dict) -> str:
    return hashlib.sha256(json.dumps({k: v for k, v in req.items() if k != "assertion"},
                                     sort_keys=True).encode()).hexdigest()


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


PROBE = {"chan": {"init": 0}, "sign": "+"}  # any reference: only the shape of a state is checked
DELEGABLE = ("task", "respond", "open", "message", "stop", "close", "refresh")  # the requests a delegation may cover (its scope σ)


def admitted(s: Any, claims: dict | None, op: Any) -> str | None:
    """``BoundAuthorized_{u0,Del}`` (SEL7.3): the principal ``u`` the assertion authenticates
    (``Auth(k) = (u, c)``), if ``Allow(u, c, q)`` and either ``u = u0`` or a recorded delegation
    ``(u, σ)`` covers ``q``; else ``None``. ``q`` is the request's operation, and ``Allow`` is asked
    for the action ``session:<op>``."""
    if claims is None or not isinstance(op, str):
        return None
    u = claims["sub"]
    if not authz.allow(u, f"session:{op}"):
        return None
    if u == s.principal or any(d == u and op in scope for d, scope in s.delegations):
        return u
    return None


def is_count(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


def release(s: Any, below: int) -> None:
    """I0′ (proposals/ingress-record-release.md §2): ``low := max(low, b)``, then the entries
    with ``seq < low`` go. ``b`` is lowered first to the ``seq`` of any entry not yet settled, or
    still named by a call: the client asks this only once those are done and read, and U never
    drops what it still needs. Entries without ``seq`` are never released."""
    busy = {c.get("request") for c in s.calls}
    held = [r["seq"] for k, r in s.requests.items() if "seq" in r and (r["status"] != "done" or k in busy)]
    low = max(s.watermark, min([below, *held]))
    if low == s.watermark:
        return
    s.watermark = low
    gone = [k for k, r in s.requests.items() if "seq" in r and r["seq"] < low]
    for k in gone:
        del s.requests[k]
    s.conflicts = [k for k in s.conflicts if k not in gone]


def resolution(prompt: dict) -> dict:
    """A resolved prompt's recorded resolution: the answer and its responder."""
    return P.ok({"answer": prompt["answer"], "by": prompt["by"]})


def prompt_id(iota: P.Ref) -> str:
    """A prompt's external identity: the name of its channel ι, allocated once and never again,
    restores included (CEM G3), so no later prompt can take it."""
    (kind, parts), = iota["chan"].items()
    return ".".join([kind, *map(str, parts if isinstance(parts, list) else [parts])])


class SessionState(StdState):
    principal: str = ""
    session: str = ""
    alias: str = ""
    r: Endpoint | None = None  # e⁺ toward the session's registry R: its first admin end
    scoped: dict[str, Endpoint] = {}  # the session's scoped ends, by service name
    children: dict[str, Endpoint] = {}  # the executors made for the session (their parent is U)
    target: dict = {"type": "std.agent"}  # what tasks go to: a type taking ``env`` and ``tools``,
    # and ``init``: further initialization parameters of every task's executor (e.g. its model_source)
    delegations: list = []  # [principal, scope]
    requests: dict = {}  # the ingress record, by the client's key
    conflicts: list = []
    # I0′: the watermark (``low`` in the proposal and the User API); requests of a lower ``seq`` were
    # released and are refused. Not named ``low``: that name marks a Tool's per-end T0′ bound, and a
    # program with it is taken for a Tool that reads ``release`` itself (fragments.Server)
    watermark: int = 0
    prompts: list = []  # {iota, question, status: pending|resolved, answer?, by?} (SEL10)
    refused: int = 0
    descs: dict = {}  # the scoped services' descriptions (the Provider's), given to each Agent
    conversations: dict = {}  # id (the opening request's key) → {status: open|closing|closed, end}
    spawned: list = []  # U's ends of the channels to the Agents it made, until each ends (closed then)
    ending: bool = False  # an ``end`` request was admitted: nothing new is opened or sent
    # the provisioned services whose configuration names an end call (``end``, e.g. a Sandbox's
    # dispose): U's own end to each, the call, and whether it was sent/answered at the session's end
    # name → {end, call, st, out?}. st: held, sent, then what the answer showed: settled (ok),
    # refused (U may send it again at a later ``end``) or uncertain (reported, never repeated)
    closers: dict = {}


SETTLED = ("settled", "refused", "uncertain")  # a closer whose answer came (or cannot come)


def first(g: Any, status: str, *ops: str) -> str | None:
    """The first request in ``status`` of one of the operations ``ops``."""
    return next((k for k, r in g.state.requests.items() if r["status"] == status and r["op"] in ops), None)


REQUEST_EDGES = {"requests": [(ABSENT, "accepted"), (ABSENT, "done"), ("done", ABSENT)],  # done → ABSENT: a release
                 "prompts": [("pending", "resolved")]}
STARTS = ("task", "open")  # the requests that make an Agent
RELAYED = ("message", "stop", "close", "refresh")  # calls to an open conversation's Agent
FILE_ACTIONS = ("read", "write", "list", "stat", "delete")  # ``file``: the session's own Workspace scope
FILE_FIELDS = ("path", "encoding", "text", "data", "exclusive")
FILE_MAX = 1 << 20  # characters of text or base64 data a ``file`` request may carry (it is committed)


def file_request(value: dict) -> dict | None:
    """A ``file`` request's call to the Workspace (``action`` and its fields), or None if malformed.
    The Workspace checks the path against the session's scope; this only bounds the size."""
    action = value.get("action")
    if action not in FILE_ACTIONS or not isinstance(value.get("path"), str):
        return None
    req = {"op": action, **{k: value[k] for k in FILE_FIELDS if k in value}}
    if any(isinstance(req.get(k), str) and len(req[k]) > FILE_MAX for k in ("text", "data")):
        return None
    return req


SETTINGS_MAX = 4096  # characters of a user's settings file
JSON_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int, "number": (int, float)}


def user_settings(target: dict, out: Any) -> dict:
    """The fields of a user's settings file (the Workspace's answer) that the target lets a user
    set (``overrides``: field → {type}); anything else, or a file that is not a JSON object, gives
    nothing (proposals/package-lifecycle.md §2)."""
    text = out.get("ok", {}).get("text") if isinstance(out, dict) and isinstance(out.get("ok"), dict) else None
    if not isinstance(text, str) or len(text) > SETTINGS_MAX:
        return {}
    try:
        doc = json.loads(text)
    except ValueError:
        return {}
    allowed = target.get("overrides") or {}
    return {k: v for k, v in doc.items() if k in allowed and isinstance(v, JSON_TYPES.get(allowed[k].get("type"), ()))
            and not (allowed[k].get("type") in ("integer", "number") and isinstance(v, bool))} \
        if isinstance(doc, dict) else {}


def settings_path(target: dict) -> str | None:
    home = (target.get("init") or {}).get("home")
    return f"{home.rstrip('/')}/settings.json" if isinstance(home, str) and target.get("overrides") else None


def file_store(s: Any) -> str | None:
    """The session's scoped service that is a workspace (by its description's kind)."""
    return next((n for n in sorted(s.scoped) if (s.descs.get(n) or {}).get("kind") == "workspace"), None)


def reclaimable(g: Any, e: Any) -> bool:
    """A spawn channel whose Agent has ended: both ends ours, nothing unread, no call outstanding."""
    end = P.ep(e)
    return g.owns(end) and g.owns(end.dual) and not len(g.view.endpoints[end]) \
        and not len(g.view.endpoints[end.dual]) and not any(c["via"] == e for c in g.state.calls)


class UserSession(Standard):
    """**Construction** (construction-review.md R3): the ingress record is a keyed machine per
    client key, over ``requests[key].status``: ``ABSENT → accepted | done`` at intake (I0–I2), a task
    ``accepted → deriving | ready → dispatched → done``, a response ``accepted → done``, and
    ``ready → done`` when the target refuses its initialization (``bad_target``). Prompts are a
    keyed machine by their channel ι: ``ABSENT → pending → resolved``. A task waits for ``R`` (its
    admin end) to be owned; nothing else waits for it."""

    type = "std.session"
    State = SessionState
    idle = Idle.RELEASE  # exposed: never rests (K4)
    uses_env = False
    keyed = (Keyed("requests", status="status"), Keyed("prompts", status="status", key=lambda p: prompt_id(p["iota"])),
             Keyed("conversations", status="status"))
    fragments = (Server(set()), OWN, Caller, Environment, Invalid)

    @staticmethod
    def alias_of(x: Any) -> str | None:
        return x.get("alias") if isinstance(x, dict) else None

    @on_input(bytes, when=lambda c, body: json_input(body) is not None, moves=REQUEST_EDGES)
    def take_input(self, c: Any, body: bytes) -> None:
        value, s = json_input(body), c.state
        key = value.get("key")
        claims = authz.verify_assertion(value.get("assertion"), s.alias)
        if value.get("op") == "release":  # I0′: the principal's own, never recorded itself
            if claims is None or claims["sub"] != s.principal or not is_count(value.get("below")):
                s.refused += 1
            else:
                release(s, value["below"])
            return
        seq = value.get("seq")
        if is_count(seq) and seq < s.watermark:  # released: refused, never recorded nor run again
            s.refused += 1
            return
        u = admitted(s, claims, value.get("op"))
        if u is None or not isinstance(key, str) or not P.is_key(key):
            s.refused += 1  # not BoundAuthorized: nothing of it is committed but the count
            return
        d = digest(value)
        if key in s.requests:  # I2: a retry changes nothing; a different request is a conflict
            if s.requests[key]["digest"] != d and key not in s.conflicts:
                s.conflicts.append(key)
            return
        op = value["op"]
        entry = {"op": op, "by": u, "digest": d, "out": None, **({"seq": seq} if is_count(seq) else {})}
        prompt = next((p for p in s.prompts if prompt_id(p["iota"]) == value.get("prompt")), None)
        conv = s.conversations.get(value.get("conversation")) if isinstance(value.get("conversation"), str) else None
        retry = [n for n, c in s.closers.items() if c["st"] == "refused" and c.get("retry")]
        if seq is not None and not is_count(seq):
            s.requests[key] = {**entry, "status": "done", "out": P.refused("bad_request")}
        elif s.ending and op == "end" and u == s.principal and retry \
                and not any(r["op"] == "end" and r["status"] == "accepted" for r in s.requests.values()):
            for n in retry:  # a refused cleanup asked again: only the refused ones, never an uncertain one
                s.closers[n].update(st="held")
            s.requests[key] = {**entry, "status": "accepted"}
        elif s.ending and op in (*STARTS, *RELAYED, "end", "file"):
            s.requests[key] = {**entry, "status": "done", "out": P.refused("ended")}
        elif op == "task" and isinstance(value.get("text"), str):
            s.requests[key] = {**entry, "text": value["text"], "status": "accepted"}
        elif op == "open":
            s.requests[key] = {**entry, "status": "accepted"}
        elif op in RELAYED and conv is None:
            s.requests[key] = {**entry, "status": "done", "out": P.refused("unknown_conversation")}
        elif op in RELAYED and conv["status"] != "open":
            s.requests[key] = {**entry, "status": "done", "out": P.refused("closed")}
        elif op == "message" and not isinstance(value.get("text"), str):
            s.requests[key] = {**entry, "status": "done", "out": P.refused("bad_request")}
        elif op in RELAYED:
            s.requests[key] = {**entry, "conversation": value["conversation"], "status": "accepted",
                               **({"text": value["text"]} if op == "message" else {})}
        elif op == "file" and file_request(value) is not None:  # the principal's own (not delegable)
            s.requests[key] = {**entry, "file": file_request(value), "status": "accepted"}
        elif op == "end" and u == s.principal:
            s.ending = True
            s.requests[key] = {**entry, "status": "accepted"}
        elif op == "respond" and prompt is not None and prompt["status"] == "pending":
            prompt.update(status="resolved", answer=value.get("answer"), by=u)
            s.requests[key] = {**entry, "prompt": value["prompt"], "status": "accepted"}
        elif op == "respond" and prompt is not None:  # SEL10: an allowed responder (admitted for
            # respond, so in A) gets the recorded resolution, and nothing changes
            s.requests[key] = {**entry, "status": "done", "out": resolution(prompt)}
        elif op == "respond":  # not in the record (e.g. dropped by a restore)
            s.requests[key] = {**entry, "status": "done", "out": P.refused("unknown_prompt")}
        elif op == "delegate" and u == s.principal and isinstance(value.get("to"), str) \
                and not authz.allow(u, "delegate-to:" + value["to"]):  # e.g. outside u's tenants
            s.requests[key] = {**entry, "status": "done", "out": P.refused("denied")}
        elif op == "delegate" and u == s.principal and isinstance(value.get("to"), str) \
                and isinstance(value.get("scope"), list) and value["scope"] \
                and all(q in DELEGABLE for q in value["scope"]):
            # I4: a delegation is added only by the admitted input whose decision it is
            s.delegations.append([value["to"], sorted(set(value["scope"]))])
            s.requests[key] = {**entry, "status": "done", "out": P.ok()}
        else:
            s.requests[key] = {**entry, "status": "done", "out": P.refused("bad_request")}

    @handle(P.Prompt, when=lambda c, m: all(p["iota"] != P.ref(c.via) for p in c.state.prompts),
            moves={"prompts": [(ABSENT, "pending")]})
    def take_prompt(self, c: Any, m: P.Prompt) -> None:
        c.state.prompts.append({"iota": P.ref(c.via), "question": m.question, "status": "pending"})

    @handle(P.Reply, moves={"requests": [("deriving", "ready")]}, when=Caller.replies("derive"))
    def derived(self, c: Any, m: P.Reply) -> None:
        """A scoped end for the task's executor; one refused is left out."""
        call = Caller.take(c, m)
        r = c.state.requests[call["request"]]
        end = P.ok_end(m.out)
        r["ends"][call["derive"]] = end if P.outcome(m.out) == "ok" and c.owns(P.ep(end)) else None
        if len(r["ends"]) == r["asked"]:
            r["status"] = "ready"

    @handle(P.Reply, moves={"requests": [("dispatched", "done")]}, when=Caller.replies("task"))
    def task_done(self, c: Any, m: P.Reply) -> None:
        call = Caller.take(c, m)
        c.state.requests[call["request"]].update(status="done", out=m.out)

    @transition(moves={"requests": [("accepted", "done")]}, when=lambda g: first(g, "accepted", "respond") is not None)
    def respond(self, tx: Any) -> None:
        """The answer through ι, carrying the responder; answered with the resolution."""
        key = first(tx, "accepted", "respond")
        r = tx.state.requests[key]
        prompt = next(p for p in tx.state.prompts if prompt_id(p["iota"]) == r["prompt"])
        r.update(status="done", out=resolution(prompt))
        iota = P.ep(prompt["iota"])
        if tx.owns(iota):
            tx.send(iota, P.Respond(answer=prompt["answer"], principal=r["by"]))

    @transition(moves={"requests": [("accepted", "dispatched"), ("accepted", "done")]},
                when=lambda g: first(g, "accepted", "file") is not None)
    def file(self, tx: Any) -> None:
        """A file of the session's workspace scope: the call goes through the session's own scoped
        end, so the Workspace answers within the principal's scope only."""
        s = tx.state
        key = first(tx, "accepted", "file")
        r = s.requests[key]
        name = file_store(s)
        if name is None or not tx.owns(s.scoped[name]):
            r.update(status="done", out=P.refused("no_files"))
            return
        r["status"] = "dispatched"
        Caller.send(tx, s.scoped[name], r["file"], "file", request=key)  # kept: what was asked

    @handle(P.Reply, moves={"requests": [("dispatched", "done")]}, when=Caller.replies("file"))
    def file_answered(self, c: Any, m: P.Reply) -> None:
        call = Caller.take(c, m)
        c.state.requests[call["request"]].update(status="done", out=m.out)

    @transition(moves={"requests": [("accepted", "deriving"), ("accepted", "ready")]},
                when=lambda g: g.owns(g.state.r) and first(g, "accepted", *STARTS) is not None)
    def derive(self, tx: Any) -> None:
        """Asks each scoped service for a new end of the same scope for the task's executor (SEL11
        W1: made by the service; the session keeps its own)."""
        key = first(tx, "accepted", *STARTS)
        r = tx.state.requests[key]
        held = {n: e for n, e in tx.state.scoped.items() if tx.owns(e)}
        r.update(status="ready" if not held else "deriving", ends={}, asked=len(held))
        for name, e in held.items():
            Caller.send(tx, e, {"op": "derive"}, "derive", request=key, derive=name)

    @transition(moves={"requests": [("ready", "reading")]},
                when=lambda g: settings_path(g.state.target) is not None
                and next((k for k, r in g.state.requests.items() if r["status"] == "ready" and r["op"] in STARTS
                          and "settings" not in r), None) is not None)
    def read_settings(self, tx: Any) -> None:
        """The user's settings, read through the session's own workspace end (no file, or no
        workspace: none)."""
        s = tx.state
        key = next(k for k, r in s.requests.items() if r["status"] == "ready" and r["op"] in STARTS and "settings" not in r)
        r, name = s.requests[key], file_store(s)
        if name is None or not tx.owns(s.scoped[name]):
            r["settings"] = {}
            return
        r["status"] = "reading"
        Caller.send(tx, s.scoped[name], {"op": "read", "path": settings_path(s.target)}, "settings", request=key)

    @handle(P.Reply, moves={"requests": [("reading", "ready")]}, when=Caller.replies("settings"))
    def settings_read(self, c: Any, m: P.Reply) -> None:
        call = Caller.take(c, m)
        c.state.requests[call["request"]].update(status="ready", settings=user_settings(c.state.target, m.out))

    @transition(moves={"requests": [("ready", "dispatched"), ("ready", "done")], "conversations": [(ABSENT, "open")]},
                when=lambda g: g.owns(g.state.r) and next((k for k, r in g.state.requests.items() if r["status"] == "ready"
                     and r["op"] in STARTS and ("settings" in r or settings_path(g.state.target) is None)), None) is not None)
    def dispatch_task(self, tx: Any) -> None:
        key = next(k for k, r in tx.state.requests.items() if r["status"] == "ready" and r["op"] in STARTS
                   and ("settings" in r or settings_path(tx.state.target) is None))
        self.dispatch(tx, key, tx.state.requests[key])

    def dispatch(self, tx: Any, key: str, r: dict) -> None:
        """A new executor of the target type — its environment a new end to ``R``, its tools the
        derived scoped ends — and the task, in one commit."""
        target, given = tx.state.target["type"], {**self.agent_init(tx.state, key, r["op"]), **r.get("settings", {})}
        tools = {n: P.ep(e) for n, e in (r.get("ends") or {}).items() if e is not None and tx.owns(P.ep(e))}
        try:  # the target's own initialization contract decides; nothing is done if it refuses
            packages.initial_payload(target, {**given, "env": P.endpoint_env(PROBE),
                                              "tools": {n: PROBE for n in tools}})
        except (InitError, packages.PackageError):
            r.update(status="done", out=P.refused("bad_target"))  # the derived ends stay held, in r
            return
        r.pop("ends", None)
        f = tx.dup(tx.state.r)
        q_a = tx.spawn(target, {**given, "env": P.endpoint_env(P.ref(f)),
                                "tools": {n: P.ref(e) for n, e in tools.items()}})
        tx.xfer(f, q_a)
        for e in tools.values():
            tx.xfer(e, q_a)
        r.pop("asked", None)
        tx.state.spawned.append(P.ref(q_a))
        if r["op"] == "open":  # a conversation: open until closed; its messages are relayed
            tx.state.conversations[key] = {"status": "open", "end": P.ref(q_a)}
            r.update(status="done", out=P.ok({"conversation": key}))
            return
        r["status"] = "dispatched"
        Caller.send(tx, q_a, {"op": "task", "text": r["text"]}, "task", request=key)

    @staticmethod
    def agent_init(s: Any, key: str, op: str) -> dict:
        """The target's initialization: the configured fields; for an Agent (a type taking
        ``home``), its conversation's archive under the configured ``home`` (by session, then
        conversation: two sessions of one principal may use the same key), the scoped services'
        descriptions, and ``once`` for a one-shot task."""
        given = dict(s.target.get("init") or {})
        if "home" in given:
            given["home"] = f"{given['home'].rstrip('/')}/conversations/{s.session}/{key}"
            given["descs"] = dict(s.descs)
            given["once"] = op == "task"
            given["stream"] = f"stream:{s.session}"  # entelia_std.stream: the session's, not a secret
        return given

    @transition(moves={"requests": [("accepted", "dispatched"), ("accepted", "done")],
                       "conversations": [("open", "closing")]},
                when=lambda g: first(g, "accepted", *RELAYED) is not None)
    def relay(self, tx: Any) -> None:
        """A message, stop or close to the conversation's Agent; answered with its answer."""
        s = tx.state
        key = first(tx, "accepted", *RELAYED)
        r = s.requests[key]
        conv = s.conversations[r["conversation"]]
        end = P.ep(conv["end"])
        if conv["status"] != "open" or not tx.owns(end):
            r.update(status="done", out=P.refused("closed"))
            return
        if r["op"] == "close":
            conv["status"] = "closing"
        r["status"] = "dispatched"
        Caller.send(tx, end, {"op": r["op"], **({"text": r["text"]} if r["op"] == "message" else {})}, "conv",
                    request=key)

    @handle(P.Reply, moves={"requests": [("dispatched", "done")], "conversations": [("closing", "closed")]},
            when=Caller.replies("conv"))
    def conv_answered(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        r = s.requests[call["request"]]
        r.update(status="done", out=m.out)
        if r["op"] == "close":
            s.conversations[r["conversation"]]["status"] = "closed"

    @transition(moves={"conversations": [("open", "closing")]},
                when=lambda g: g.state.ending and any(v["status"] == "open" for v in g.state.conversations.values()))
    def end_conversations(self, tx: Any) -> None:
        """``end``: every open conversation closed (its Agent returns everything and ends)."""
        s = tx.state
        k = next(k for k, v in s.conversations.items() if v["status"] == "open")
        s.conversations[k]["status"] = "closing"
        end = P.ep(s.conversations[k]["end"])
        if tx.owns(end):
            Caller.send(tx, end, {"op": "close"}, "conv.end", conversation=k)

    @handle(P.Reply, moves={"conversations": [("closing", "closed")]}, when=Caller.replies("conv.end"))
    def conv_ended(self, c: Any, m: P.Reply) -> None:
        call = Caller.take(c, m)
        c.state.conversations[call["conversation"]]["status"] = "closed"

    @transition(when=lambda g: first(g, "accepted", "end") is not None
                and all(v["status"] == "closed" for v in g.state.conversations.values())
                and not any(r["status"] in ("deriving", "ready", "dispatched") for r in g.state.requests.values())
                and any(c["st"] == "held" for c in g.state.closers.values()))
    def close_provisioned(self, tx: Any) -> None:
        """At the session's end, once nothing of it runs: each provisioned service's configured end
        call (a Sandbox's ``dispose``: its runtime and its started runs removed)."""
        name = next(n for n, c in sorted(tx.state.closers.items()) if c["st"] == "held")
        c = tx.state.closers[name]
        if not tx.owns(P.ep(c["end"])):
            c.update(st="refused", out=P.refused("not_held"), retry=False)
            return
        c["st"] = "sent"
        Caller.send(tx, P.ep(c["end"]), dict(c["call"]), "session.close", closer=name)

    @handle(P.Reply, when=Caller.replies("session.close"))
    def provisioned_closed(self, c: Any, m: P.Reply) -> None:
        call = Caller.take(c, m)
        outcome = P.outcome(m.out)
        c.state.closers[call["closer"]].update(st={"ok": "settled", "uncertain": "uncertain"}.get(outcome, "refused"),
                                               out=m.out, retry=outcome == "refused")

    @transition(moves={"requests": [("accepted", "done")]},
                when=lambda g: first(g, "accepted", "end") is not None
                and all(v["status"] == "closed" for v in g.state.conversations.values())
                and not any(r["status"] in ("deriving", "ready", "dispatched") for r in g.state.requests.values())
                and all(c["st"] in SETTLED for c in g.state.closers.values()))
    def ended(self, tx: Any) -> None:
        """The session is ended either way; its answer says whether every cleanup was observed
        done. One refused or uncertain is ``cleanup_required``, with its answer: never ok alone."""
        left = {n: c["out"] for n, c in sorted(tx.state.closers.items()) if c["st"] != "settled"}
        tx.state.requests[first(tx, "accepted", "end")].update(
            status="done", out=P.ok({"cleanup_required": left} if left else {}))

    @transition(when=lambda g: any(reclaimable(g, e) for e in g.state.spawned))
    def reclaim(self, tx: Any) -> None:
        """An Agent that has ended returned its end of the spawn channel: the channel is closed."""
        e = next(e for e in tx.state.spawned if reclaimable(tx, e))
        tx.state.spawned.remove(e)
        tx.close(P.ep(e))
