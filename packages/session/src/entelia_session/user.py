"""The User executor (SEL7, SEL9; docs/spec/programs.md §8).

**User executor** ``U`` (exposed by its Worker as ``session.<id>``): ingress record I0–I4 keyed by
the request's ``seq`` in a lane (proposals/request-identity.md, revision 5; ``lanes.py``); a request
is committed only if BoundAuthorized: the assertion verifies to a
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
from typing import Any

from entelia import (
    ABSENT,
    OWN,
    Endpoint,
    Idle,
    Keyed,
    handle,
    on_input,
    packages,
    transition,
)
from entelia.initialization import InitError
from entelia_std import authz
from entelia_std import protocol as P
from entelia_std.base import Standard, StdState, json_input
from entelia_std.fragments import Caller, Environment, Invalid, Server

from . import lanes as L


UNCOMPARED = ("assertion", "key", "generation")  # R3: "equal" compares every other field


def digest(req: dict) -> str:
    return hashlib.sha256(json.dumps({k: v for k, v in req.items() if k not in UNCOMPARED},
                                     sort_keys=True).encode()).hexdigest()


PROBE = {"chan": {"init": 0}, "sign": "+"}  # any reference: only the shape of a state is checked
# the requests a delegation may cover (its scope σ); reserve, release and lane_close only if named (R7)
DELEGABLE = ("task", "respond", "open", "message", "stop", "close", "refresh", "reserve", "release", "lane_close")


def admitted(s: Any, claims: dict | None, op: Any) -> str | None:
    """``BoundAuthorized_{u0,Del}`` (SEL7.3): the principal ``u`` the assertion authenticates
    (``Auth(k) = (u, c)``), if ``Allow(u, c, q)`` and either ``u = u0`` or a recorded delegation
    ``(u, σ)`` covers ``q``; else ``None``. ``q`` is the request's operation, and ``Allow`` is asked
    for the action ``session:<op>``. Delegations are those of the commit's view (R0, R8)."""
    if claims is None or not isinstance(op, str):
        return None
    u = claims["sub"]
    if not authz.allow(u, f"session:{op}"):
        return None
    if u == s.principal or any(d == u and op in scope for d, scope in L.viewed_delegations(s)):
        return u
    return None


def is_count(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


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
    requests: dict = {}  # the ingress record, by the decimal form of the request's seq (R1)
    conflicts: list = []  # seqs (decimal) that received a different request (R3)
    next_seq: int = 0  # the first number never handed out (R2)
    lanes: dict = {}  # lane id → {owner, kind, from, low, to, by, open, over} (R2, R4, R5, R10)
    fresh: list = []  # what this commit's intake made, not yet in its view (R0; lanes.py)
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
    # the session's own ending once it is over (ended, every request released): None, then
    # registry (R stopped), children (its own executors stopped), ended (every end given back)
    closing: str | None = None


SETTLED = ("settled", "refused", "uncertain")  # a closer whose answer came (or cannot come)


def first(g: Any, status: str, *ops: str) -> str | None:
    """The first request (the lowest seq, R1) in ``status`` of one of the operations ``ops``."""
    return min((k for k, r in g.state.requests.items() if r["status"] == status and r["op"] in ops),
               key=int, default=None)


def first_where(requests: dict, test: Any) -> str | None:
    return min((k for k, r in requests.items() if test(r)), key=int, default=None)


REQUEST_EDGES = {"requests": [(ABSENT, "accepted"), (ABSENT, "done"), ("done", ABSENT)],  # done → ABSENT: a release
                 "prompts": [("pending", "resolved")]}
STARTS = ("task", "open")  # the requests that make an Agent
RELAYED = ("message", "stop", "close", "refresh")  # calls to an open conversation's Agent
AFTER_END = ("respond",)  # the only requests admitted once ``end`` is (cleanup retries of ``end`` apart)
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
        """One input, in the commit's input order (R0). Lane operations first (R2, R4, R10), then a
        numbered request (R3): placed in a lane of the view, authorized by the view's delegations,
        within R9's limits; otherwise nothing but the ``refused`` count changes."""
        value, s = json_input(body), c.state
        claims = authz.verify_assertion(value.get("assertion"), s.alias)
        op = value.get("op")
        u = admitted(s, claims, op)
        if op in ("reserve", "lane_close", "release"):
            busy = {str(call.get("request")) for call in s.calls}
            taken = u is not None and (
                L.reserve(s, u, value.get("lane"), value.get("at"), value.get("kind", "work")) if op == "reserve"
                else L.lane_close(s, u, value.get("lane")) if op == "lane_close"
                else L.release(s, u, value.get("lane"), value.get("below"), busy))
            if not taken:
                s.refused += 1
            return
        seq, lane, key = value.get("seq"), value.get("lane"), value.get("key")
        if u is None or (key is not None and not (isinstance(key, str) and P.is_key(key))) \
                or not L.placed(s, u, lane, seq, op):
            s.refused += 1  # unsequenced, outside the requester's lane, or not BoundAuthorized (R3, R6)
            return
        k, d = str(seq), digest(value)
        if k in s.requests:  # I2: a retry changes nothing; a different request is a conflict
            if s.requests[k]["digest"] != d and k not in s.conflicts:
                s.conflicts.append(k)
            return
        retry = [n for n, cl in s.closers.items() if cl["st"] == "refused" and cl.get("retry")]
        cleanup = s.ending and op == "end" and u == s.principal and retry \
            and not any(r["op"] == "end" and r["status"] == "accepted" for r in s.requests.values())
        if s.ending and op not in AFTER_END and not cleanup:
            s.refused += 1  # R9: after end, no new work, and stop or close has nothing left to do
            return
        entry = {"op": op, "by": u, "digest": d, "out": None, "seq": seq, "lane": lane,
                 **({"key": key} if key is not None else {})}
        first_end = op == "end" and not s.ending
        if not L.room(s, op, entry, first_end):
            s.refused += 1  # R9: nothing accepted is touched
            return
        self.intake(s, k, value, u, entry, retry if cleanup else [])
        if s.requests[k]["status"] == "done":  # settled in this commit: not done in its view (R4)
            s.fresh.append(L.seq_mark(seq))

    @staticmethod
    def intake(s: Any, k: str, value: dict, u: str, entry: dict, retry: list) -> None:
        """The entry of an admitted request (I1), by what it asks."""
        op = value["op"]
        prompt = next((p for p in s.prompts if prompt_id(p["iota"]) == value.get("prompt")), None)
        conv = s.conversations.get(value.get("conversation")) if isinstance(value.get("conversation"), str) else None
        if retry:  # a refused cleanup asked again: only the refused ones, never an uncertain one
            for n in retry:
                s.closers[n].update(st="held")
            s.requests[k] = {**entry, "status": "accepted"}
        elif op == "task" and isinstance(value.get("text"), str):
            s.requests[k] = {**entry, "text": value["text"], "status": "accepted"}
        elif op == "open":
            s.requests[k] = {**entry, "status": "accepted"}
        elif op in RELAYED and conv is None:
            s.requests[k] = {**entry, "status": "done", "out": P.refused("unknown_conversation")}
        elif op == "stop" and conv["status"] != "open":
            s.requests[k] = {**entry, "status": "done", "out": P.refused("already_stopped")}
        elif op in RELAYED and conv["status"] != "open":
            s.requests[k] = {**entry, "status": "done", "out": P.refused("closed")}
        elif op == "message" and not isinstance(value.get("text"), str):
            s.requests[k] = {**entry, "status": "done", "out": P.refused("bad_request")}
        elif op in RELAYED:
            s.requests[k] = {**entry, "conversation": value["conversation"], "status": "accepted",
                             **({"text": value["text"]} if op == "message" else {})}
        elif op == "file" and file_request(value) is not None:  # the principal's own (not delegable)
            s.requests[k] = {**entry, "file": file_request(value), "status": "accepted"}
        elif op == "end" and u == s.principal:
            s.ending = True
            s.requests[k] = {**entry, "status": "accepted"}
        elif op == "respond" and prompt is not None and prompt["status"] == "pending":
            prompt.update(status="resolved", answer=value.get("answer"), by=u)
            s.requests[k] = {**entry, "prompt": value["prompt"], "status": "accepted"}
        elif op == "respond" and prompt is not None:  # SEL10: an allowed responder (admitted for
            # respond, so in A) gets the recorded resolution, and nothing changes
            s.requests[k] = {**entry, "status": "done", "out": resolution(prompt)}
        elif op == "respond":  # not in the record (e.g. dropped by a restore)
            s.requests[k] = {**entry, "status": "done", "out": P.refused("unknown_prompt")}
        elif op == "delegate" and u == s.principal and isinstance(value.get("to"), str) \
                and not authz.allow(u, "delegate-to:" + value["to"]):  # e.g. outside u's tenants
            s.requests[k] = {**entry, "status": "done", "out": P.refused("denied")}
        elif op == "delegate" and u == s.principal and isinstance(value.get("to"), str) \
                and isinstance(value.get("scope"), list) and value["scope"] \
                and all(q in DELEGABLE for q in value["scope"]):
            # I4: a delegation is added only by the admitted input whose decision it is; it
            # authorizes from the next commit on (R8)
            s.delegations.append([value["to"], sorted(set(value["scope"]))])
            s.fresh.append(L.delegation_mark(len(s.delegations) - 1))
            s.requests[k] = {**entry, "status": "done", "out": P.ok()}
        else:
            s.requests[k] = {**entry, "status": "done", "out": P.refused("bad_request")}

    @transition(when=lambda g: bool(g.state.fresh))
    def settle_intake(self, tx: Any) -> None:
        """R0: what intake made in a commit is in the view of the next one."""
        tx.state.fresh = []

    @transition(when=lambda g: any(ln["over"] for ln in g.state.lanes.values()))
    def drop_lanes(self, tx: Any) -> None:
        """R5: the lanes marked ``over`` in an earlier commit go."""
        tx.state.lanes = {i: ln for i, ln in tx.state.lanes.items() if not ln["over"]}

    @transition(when=lambda g: any(L.finished(ln) and not ln["over"] for ln in g.state.lanes.values()))
    def finish_lanes(self, tx: Any) -> None:
        """R5: a finished lane survives the commit that finished it (its ``by`` and ``low`` are the
        recorded acknowledgement); it is marked here and dropped in a later commit."""
        for ln in tx.state.lanes.values():
            if L.finished(ln):
                ln["over"] = True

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
                and first_where(g.state.requests, lambda r: r["status"] == "ready" and r["op"] in STARTS
                                and "settings" not in r) is not None)
    def read_settings(self, tx: Any) -> None:
        """The user's settings, read through the session's own workspace end (no file, or no
        workspace: none)."""
        s = tx.state
        key = first_where(s.requests, lambda r: r["status"] == "ready" and r["op"] in STARTS and "settings" not in r)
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
                when=lambda g: g.owns(g.state.r) and first_where(g.state.requests, lambda r: r["status"] == "ready"
                     and r["op"] in STARTS and ("settings" in r or settings_path(g.state.target) is None)) is not None)
    def dispatch_task(self, tx: Any) -> None:
        key = first_where(tx.state.requests, lambda r: r["status"] == "ready" and r["op"] in STARTS
                          and ("settings" in r or settings_path(tx.state.target) is None))
        self.dispatch(tx, key, tx.state.requests[key])

    def dispatch(self, tx: Any, key: str, r: dict) -> None:
        """A new executor of the target type — its environment a new end to ``R``, its tools the
        derived scoped ends — and the task, in one commit. Its conversation is named by the spawn
        channel's name (request-identity.md §6 item 3), known before the spawn (K3.2): never
        reused, restores included."""
        target, given = tx.state.target["type"], {**self.agent_init(tx.state, "", r["op"]), **r.get("settings", {})}
        tools = {n: P.ep(e) for n, e in (r.get("ends") or {}).items() if e is not None and tx.owns(P.ep(e))}
        try:  # the target's own initialization contract decides; nothing is done if it refuses
            packages.initial_payload(target, {**given, "env": P.endpoint_env(PROBE),
                                              "tools": {n: PROBE for n in tools}})
        except (InitError, packages.PackageError):
            r.update(status="done", out=P.refused("bad_target"))  # the derived ends stay held, in r
            return
        r.pop("ends", None)
        f = tx.dup(tx.state.r)
        names: dict = {}

        def params(ends: Any) -> dict:
            names["conversation"] = conv = prompt_id(P.ref(ends.spawn.dual))
            home = self.agent_init(tx.state, conv, r["op"]).get("home")
            return {**given, **({"home": home} if home is not None else {}), "env": P.endpoint_env(P.ref(f)),
                    "tools": {n: P.ref(e) for n, e in tools.items()}}

        q_a = tx.spawn(target, params)
        conv = names["conversation"]
        tx.xfer(f, q_a)
        for e in tools.values():
            tx.xfer(e, q_a)
        r.pop("asked", None)
        tx.state.spawned.append(P.ref(q_a))
        if r["op"] == "open":  # a conversation: open until closed; its messages are relayed
            tx.state.conversations[conv] = {"status": "open", "end": P.ref(q_a)}
            r.update(status="done", out=P.ok({"conversation": conv}), conversation=conv)
            return
        r.update(status="dispatched", conversation=conv)
        Caller.send(tx, q_a, {"op": "task", "text": r["text"]}, "task", request=key)

    @staticmethod
    def agent_init(s: Any, conversation: str, op: str) -> dict:
        """The target's initialization: the configured fields; for an Agent (a type taking
        ``home``), its conversation's archive under the configured ``home`` (by session, then
        conversation), the scoped services' descriptions, and ``once`` for a one-shot task."""
        given = dict(s.target.get("init") or {})
        if "home" in given:
            given["home"] = f"{given['home'].rstrip('/')}/conversations/{s.session}/{conversation}"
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

    # ---- the session's own ending (after ``end`` and every release; F.4, decided 2026-12-15) -----
    # Once the session is over (``end`` answered, every request released by the client, no Agent
    # left), U ends itself and what was made for the session, in an order where no two executors
    # hand back the two ends of one channel at once:
    # 1. U leaves R and stops it (its admin end); R gives every end back: each service closes its
    #    table entry, U gets R's admin end back and closes that channel;
    # 2. U stops the session's own executors (UI, subagent provider) through their spawn ends; each
    #    gives every end back, the spawn end to U, which closes it;
    # 3. U gives every remaining end back (scoped ends, closer ends): their services close them;
    #    then a fresh activation terminates U. Its alias stays bound in the Engine (engine.md §13).

    @transition(when=lambda g: session_over(g))
    def retire(self, tx: Any) -> None:
        s = tx.state
        if s.r is not None and tx.owns(s.r):
            if s.member == "sent":
                tx.send(s.r, P.Leave())
                s.member = "left"  # SEL5.4: the notice withdrawn; R removes it from M when it reads this
            tx.send(s.r, P.Stop())
            s.closing = "registry"
        else:
            s.closing = "children"
            stop_children(tx)

    @transition(when=lambda g: g.state.closing is not None and returned_here(g) is not None)
    def close_returned(self, tx: Any) -> None:
        """A channel both of whose ends are U's, nothing unread: closed, and forgotten."""
        e = returned_here(tx)
        s, pair = tx.state, (e, e.dual)
        if s.r in pair:
            s.r = None
        s.children = {n: c for n, c in s.children.items() if c not in pair}
        tx.close(e)

    @transition(when=lambda g: g.state.closing == "registry" and g.state.r is None)
    def stop_own(self, tx: Any) -> None:
        tx.state.closing = "children"
        stop_children(tx)

    @transition(when=lambda g: g.state.closing == "children" and not g.state.children
                and returned_here(g) is None)
    def give_back(self, tx: Any) -> None:
        for e in list(tx.view.endpoints):
            tx.xfer(e, e)
        tx.state.closing = "ended"

    @transition(when=lambda g: g.state.closing == "ended" and not g.view.endpoints)
    def end(self, tx: Any) -> None:
        tx.terminate()


def session_over(g: Any) -> bool:
    """Ended and every request released: nothing of the session can be asked for again."""
    s = g.state
    return (s.closing is None and s.ending and not s.requests and not s.spawned and not s.calls
            and not s.answers and all(v["status"] == "closed" for v in s.conversations.values()))


def stop_children(tx: Any) -> None:
    for end in tx.state.children.values():
        if tx.owns(end):
            tx.send(end, P.Stop())


def returned_here(g: Any) -> Any:
    """The ``+`` end of a channel both of whose ends are here, with nothing unread on either."""
    ends = g.view.endpoints
    return next((e for e in ends if e.sign == "+" and e.dual in ends and not len(ends[e]) and not len(ends[e.dual])),
                None)
