"""Session Provider and User executor (SEL7, SEL9; docs/spec/programs.md §8).

**Session Provider** (exposed, alias ``sessions``): takes ``createSession`` inputs, verifies the
ingress assertion (VerifiedAuth) and ``Allow(principal, createSession)``, obtains a Workspace end
narrowed to the principal's directory and an Auth end bound to the principal (keyed calls) and, if
the principal may use one, the session's own Sandbox: a new one from the Sandbox provider, bound
through its handover end to a second Workspace end narrowed to the same directory. Then in one
commit it creates the session ``(R, U, UI)``:

- ``R``: a registry whose table holds exactly the names the principal is allowed (TableGranted),
  every entry an endpoint made for this session;
- ``U``: the User executor, which holds ``e⁺`` toward ``R`` (``R`` keeps ``e⁻``) and the end toward
  the session's User Interaction service;
- ``UI``: the session's User Interaction service.

The Session Provider keeps none of the session's ends. The assertion is verified, never committed.

**User executor** ``U`` (exposed by its Worker as ``session.<id>``): ingress record I0–I4 keyed by
the client's key; a request is committed only if BoundAuthorized: the assertion verifies to a
principal ``u``, ``Allow(u, session:<op>)`` holds, and ``u`` is ``U``'s principal or holds a recorded
delegation covering the operation (delegations are added only by the principal's admitted
``delegate`` request); a task is dispatched to a new Agent whose environment is a new end to ``R``;
prompts of the session's questions are kept for the user, each named by its channel ι (never
reused, so a stale response after a restore names no prompt and is refused); a response goes
through ι, carrying the responder. Everything a user may see is in ``U``'s committed data (K4 egress, SEL21.4).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from entelia import Endpoint, Idle, handle, on_input, transition
from entelia.packages import program
from entelia_std import authz
from entelia_std import protocol as P
from entelia_std.base import Std, StdState, free, json_input

SESSION_ID = re.compile(r"^[a-z0-9]{8,32}$")
PRINCIPAL = re.compile(r"^(?!\.{1,2}$)[A-Za-z0-9._@+-]{1,128}$")  # one path segment, not . or ..
NAMES = ("model", "workspace", "sandbox", "mcp", "auth", "ui")


def digest(req: dict) -> str:
    return hashlib.sha256(json.dumps({k: v for k, v in req.items() if k != "assertion"},
                                     sort_keys=True).encode()).hexdigest()


class SessionsState(StdState):
    grants: dict[str, Endpoint] = {}  # an end toward each standard service
    sessions: dict = {}  # id → {status, principal}
    pending: dict = {}  # id → {principal, asked, workspace, auth, sandbox?, sandbox_ws?, bound?}
    refused: int = 0


def session_to_create(g: Any) -> str | None:
    """The first pending session with something to do: its calls to make, its Sandbox to bind, or
    everything come."""
    for sid, p in g.state.pending.items():
        if not p["asked"] or to_bind(p) or (p["workspace"] is not None and p["auth"] is not None
                                            and p.get("bound", True) is True):
            return sid
    return None


def to_bind(p: dict) -> bool:
    """The session's new Sandbox and its Workspace end have both come, and no bind was sent."""
    return p.get("bound") is False and p.get("sandbox") is not None and p.get("sandbox_ws") is not None


class SessionProvider(Std):
    type = "std.sessions"
    State = SessionsState
    idle = Idle.RELEASE  # exposed: never rests (K4)
    uses_env = False

    @staticmethod
    def alias_of(x: Any) -> str | None:
        return "sessions"  # bound by its Worker when created at run time (user-api.md §2.2)

    @on_input(bytes, when=lambda c, body: json_input(body) is not None)
    def take_input(self, c: Any, body: bytes) -> None:
        value, s = json_input(body), c.state
        sid = value.get("session")
        claims = authz.verify_assertion(value.get("assertion"), "sessions")
        if value.get("op") != "createSession" or claims is None or not isinstance(sid, str) \
                or not SESSION_ID.match(sid) or sid in s.sessions or claims.get("session") != sid:
            s.refused += 1
            return
        sub = claims["sub"]
        # the principal names the user's Workspace scope /users/<sub>: it must be one path segment
        if not isinstance(sub, str) or not PRINCIPAL.match(sub) or not authz.allow(sub, "createSession"):
            s.sessions[sid] = {"status": "denied", "principal": sub}
            return
        s.sessions[sid] = {"status": "pending", "principal": sub}
        s.pending[sid] = {"principal": sub, "asked": False, "workspace": None, "auth": None}

    @transition(when=lambda g: free(g) and session_to_create(g) is not None)
    def next_session(self, tx: Any) -> None:
        sid = session_to_create(tx)
        p = tx.state.pending[sid]
        if not p["asked"]:
            self.ask(tx, sid)
        elif to_bind(p):
            self.bind(tx, sid)
        else:
            self.create(tx, sid)

    def ask(self, tx: Any, sid: str) -> None:
        """A Workspace end narrowed to the principal's directory and an Auth end bound to the
        principal, by keyed calls."""
        s = tx.state
        p = s.pending[sid]
        p["asked"] = True
        self.send_call(tx, s.grants["workspace"], {"op": "narrow", "prefix": f"/users/{p['principal']}", "mode": "rw"},
                       session=sid, what="workspace")
        self.send_call(tx, s.grants["auth"], {"op": "session", "principal": p["principal"]},
                       session=sid, what="auth")
        if authz.allow(p["principal"], "use:sandbox"):  # the session's own Sandbox (SEL12, SEL-21)
            p.update(sandbox=None, sandbox_ws=None, bound=False)
            self.send_call(tx, s.grants["sandbox"], {"op": "prov", "type": "std.sandbox", "def": {}},
                           session=sid, what="sandbox")
            self.send_call(tx, s.grants["workspace"],
                           {"op": "narrow", "prefix": f"/users/{p['principal']}", "mode": "rw"},
                           session=sid, what="sandbox_ws")

    def bind(self, tx: Any, sid: str) -> None:
        """Binds the session's new Sandbox to its Workspace end: the end goes through the handover
        end ``g``, which only this executor holds, so the Sandbox is bound to it alone."""
        p = tx.state.pending[sid]
        p["bound"] = "sent"
        g, ws = P.ep(p["sandbox"]), P.ep(p.pop("sandbox_ws"))
        self.send_call(tx, g, {"op": "bind", "ws": P.ref(ws)}, session=sid, what="bind")
        tx.xfer(ws, g)

    def on_reply(self, c: Any, call: dict, m: P.Reply) -> None:
        s, sid = c.state, call.get("session")
        if sid not in s.pending:
            return
        if call["what"] == "bind":
            if P.outcome(m.out) == "ok":
                s.pending[sid]["bound"] = True
                return
        else:
            end = P.ok_end(m.out)
            if P.outcome(m.out) == "ok" and c.owns(P.ep(end)):
                s.pending[sid][call["what"]] = end
                return
        del s.pending[sid]
        s.sessions[sid]["status"] = "failed"

    def create(self, tx: Any, sid: str) -> None:
        """One commit: ``UI``, then ``R`` with exactly the allowed names, then ``U``; this
        executor keeps none of the session's ends."""
        s = tx.state
        p = s.pending.pop(sid)
        principal = p["principal"]
        allowed = [n for n in NAMES if authz.allow(principal, "use:" + n)]
        ui = program("std.ui")  # other packages' types, by name (platform-design.md §3.2)
        q_ui = tx.spawn(ui, lambda ends: ui().initial(parent=P.ref(ends.spawn)))
        table, moved = [], []
        for name in allowed:
            if name in ("workspace", "auth"):  # made for this session: moved, never duplicated
                table.append([name, p[name], "derive"])
                moved.append(P.ep(p[name]))
                continue
            if name == "sandbox":  # the session's own Sandbox: its handover end, moved
                table.append([name, p[name], "dup"])
                moved.append(P.ep(p[name]))
                continue
            f = tx.dup(q_ui if name == "ui" else s.grants[name])
            table.append([name, P.ref(f), "dup"])
            moved.append(f)
        registry = program("std.registry")
        q_r = tx.spawn(registry, registry().initial(D=table))
        for e in moved:
            tx.xfer(e, q_r)
        for name in ("workspace", "auth"):  # an end not granted is given back to its service
            if name not in allowed:
                tx.xfer(P.ep(p[name]), P.ep(p[name]))
        q_u = tx.spawn(UserSession, SessionState(principal=principal, session=sid, alias=f"session.{sid}",
                                                 r=q_r, ui=q_ui))
        tx.xfer(q_r, q_u)
        tx.xfer(q_ui, q_u)
        tx.xfer(q_u, q_u)
        s.sessions[sid] = {"status": "created", "principal": principal}


DELEGABLE = ("task", "respond")  # the requests a delegation may cover (its scope σ)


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


def prompt_id(iota: P.Ref) -> str:
    """A prompt's external identity: the name of its channel ι, allocated once and never again,
    restores included (CEM G3), so no later prompt can take it."""
    (kind, parts), = iota["chan"].items()
    return ".".join([kind, *map(str, parts if isinstance(parts, list) else [parts])])


class SessionState(StdState):
    principal: str = ""
    session: str = ""
    alias: str = ""
    r: Endpoint | None = None  # e⁺ toward the session's registry R
    ui: Endpoint | None = None  # toward the session's User Interaction service
    delegations: list = []  # [principal, scope]
    requests: dict = {}  # the ingress record, by the client's key
    conflicts: list = []
    prompts: list = []  # {iota, question, answer, by?}
    refused: int = 0


def request_to_do(g: Any) -> tuple[str, dict] | None:
    """The first accepted request, unless it is a task and ``R`` is not owned (it waits)."""
    for key, r in g.state.requests.items():
        if r["status"] == "accepted":
            return (key, r) if r["op"] != "task" or g.owns(g.state.r) else None
    return None


class UserSession(Std):
    type = "std.session"
    State = SessionState
    idle = Idle.RELEASE  # exposed: never rests (K4)
    uses_env = False

    @staticmethod
    def alias_of(x: Any) -> str | None:
        return x.get("alias") if isinstance(x, dict) else None

    @on_input(bytes, when=lambda c, body: json_input(body) is not None)
    def take_input(self, c: Any, body: bytes) -> None:
        value, s = json_input(body), c.state
        key = value.get("key")
        u = admitted(s, authz.verify_assertion(value.get("assertion"), s.alias), value.get("op"))
        if u is None or not isinstance(key, str) or not P.is_key(key):
            s.refused += 1  # not BoundAuthorized: nothing of it is committed but the count
            return
        d = digest(value)
        if key in s.requests:  # I2: a retry changes nothing; a different request is a conflict
            if s.requests[key]["digest"] != d and key not in s.conflicts:
                s.conflicts.append(key)
            return
        op = value["op"]
        entry = {"op": op, "by": u, "digest": d, "out": None}
        prompt = next((p for p in s.prompts if prompt_id(p["iota"]) == value.get("prompt")), None)
        if op == "task" and isinstance(value.get("text"), str):
            s.requests[key] = {**entry, "text": value["text"], "status": "accepted"}
        elif op == "respond" and prompt is not None and prompt["answer"] is None:
            prompt.update(answer=value.get("answer"), by=u)
            s.requests[key] = {**entry, "prompt": value["prompt"], "status": "accepted"}
        elif op == "respond":  # not in the record (e.g. dropped by a restore), or already answered
            s.requests[key] = {**entry, "status": "done", "out": P.refused("unknown_prompt")}
        elif op == "delegate" and u == s.principal and isinstance(value.get("to"), str) \
                and isinstance(value.get("scope"), list) and value["scope"] \
                and all(q in DELEGABLE for q in value["scope"]):
            # I4: a delegation is added only by the admitted input whose decision it is
            s.delegations.append([value["to"], sorted(set(value["scope"]))])
            s.requests[key] = {**entry, "status": "done", "out": P.ok()}
        else:
            s.requests[key] = {**entry, "status": "done", "out": P.refused("bad_request")}

    @handle(P.Prompt, when=lambda c, m: all(p["iota"] != P.ref(c.via) for p in c.state.prompts))
    def take_prompt(self, c: Any, m: P.Prompt) -> None:
        c.state.prompts.append({"iota": P.ref(c.via), "question": m.question, "answer": None})

    def on_reply(self, c: Any, call: dict, m: P.Reply) -> None:
        r = c.state.requests.get(call.get("request"))
        if r is not None:
            r.update(status="done", out=m.out)

    @transition(when=lambda g: free(g) and request_to_do(g) is not None)
    def next_request(self, tx: Any) -> None:
        key, r = request_to_do(tx)
        if r["op"] == "task":
            self.dispatch(tx, key, r)
        else:  # respond: the answer through ι, carrying the responder
            r.update(status="done", out=P.ok())
            prompt = next(p for p in tx.state.prompts if prompt_id(p["iota"]) == r["prompt"])
            iota = P.ep(prompt["iota"])
            if tx.owns(iota):
                tx.send(iota, P.Respond(answer=prompt["answer"], principal=r["by"]))

    def dispatch(self, tx: Any, key: str, r: dict) -> None:
        """A new Agent whose environment is a new end to ``R``, and the task, in one commit."""
        f = tx.dup(tx.state.r)
        agent = program("std.agent")
        q_a = tx.spawn(agent, agent().initial(env=P.endpoint_env(P.ref(f))))
        tx.xfer(f, q_a)
        r["status"] = "dispatched"
        self.send_call(tx, q_a, {"op": "task", "text": r["text"]}, request=key)
