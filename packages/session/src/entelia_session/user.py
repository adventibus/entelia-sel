"""The User executor (SEL7, SEL9; docs/spec/executors/session.md Part II-B): one for each session, exposed by its
Worker at the alias its Session Provider gave it (``session.<id>-<n>``).

**What a client asks** is recorded once, under its number in a lane (I0–I4; proposals/request-identity.md,
``lanes``), and only if it is BoundAuthorized: the assertion verifies to a principal ``u``,
``Allow(u, session:<op>)`` holds, and ``u`` is the session's principal or holds a recorded delegation for the
operation. A request goes ``accepted → [making →] dispatched → done``, and only the answer to its own dispatch
makes it done, except for what ``U`` answers by itself (``own``).

**A task** goes to a new target (``target``). ``U`` asks each scoped service for a new end of the same scope
(``derive``, or the service's ``lend`` call, e.g. a Sandbox's ``narrow``), and for the user's settings; then one
commit makes the target, with a new end to the registry as its environment, those ends as its tools, and its
conversation's own Interaction (``tools.interaction``), and sends the task. A task is a conversation too (``once``),
so that it can be stopped, steered and inspected; a conversation (``open``) is the same, and stays.

**A question** of the session is mirrored for the user, named by its channel ι (interaction-lifecycle.md). A
response goes through ι with its responder, one at a time; the service's reply resolves the question.

**An effect of unknown outcome** (external-effects.md X4) is listed until somebody says what happened. While its
Agent is there, the decision is the Agent's. An Agent that ends gives ``U`` the channel to settle it, and the
decision is then ``U``'s: checked with the Tool, committed with its answer, and told to the ledger.

**The end** (``end``): what runs is finished, conversations are closed, a target that answered ``close`` and still
holds its ends is sent ``Stop``, the provisioned services told, and the client told what could not be cleaned up
(``cleanup_required``). A stopped target's later outcome is published in its conversation's record and in any later
``end`` (A8); a later ``end`` leaves a target that stays. When all of that is released, ``U`` stops the registry,
then the session's own executors, gives every end back and terminates: in this order no two executors hand back the
two ends of one channel at once. Its alias stays bound in the Engine (engine.md §13).

**Handlers only digest; the state functions act** (README §8a). The control field is ``step``, one state per
responsibility (session.md B.5); ``phase`` is only how far the session has gone. ``SELECT`` runs the bookkeeping K
(``upkeep``: answers owed, releases, returned ends closed with the fields naming them; it starts no request and makes no
commit) and enters the one state that has work, ``INTAKE`` first; that state does its one step and enters ``SELECT``
again, so every step has its own recovery point. Applying revocations, withdrawing questions whose asker is gone and
dropping finished lanes are states of their own (``INTAKE``, ``WITHDRAW``, ``DROP_LANES``). The pure ``*_due`` methods
say what each state has to do; ``SELECT`` and the state read the same one.

Everything a user may see is in what ``U`` has committed (K4 egress, SEL21.4)."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from entelia import packages
from entelia.initialization import InitError
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, TransitionContext, handle, on_input, state
from entelia_std import authz, bounds, decimals, resolution, stream
from entelia_std import protocol as P
from entelia_std.inputs import json_input
from entelia_std.keyed import Pending, Service

from . import lanes as L
from .state import (
    SETTLED,
    Conversation,
    Delegation,
    Handover,
    Phase,
    Prompt,
    Request,
    SessionState,
    Stage,
    Step,
    Unresolved,
    Untold,
    most,
    prompt_id,
    prompt_of,
    settled_for_release,
)

log = logging.getLogger("entelia_session")

PROBE = {"chan": {"init": 0}, "sign": "+"}  # any reference: only the shape of a state is checked
STARTS = ("task", "open")                   # the requests that make a target
# calls to a conversation's target (session-target/v1)
RELAYED = ("message", "stop", "close", "refresh", "resolve", "steer", "configure", "inspect")
# the requests a delegation may cover (its scope σ); reserve, release and lane_close only if named (R7)
DELEGABLE = ("task", "respond", "open", "message", "stop", "close", "refresh", "resolve", "steer", "configure", "inspect",
             "reserve", "release", "lane_close")
OPS = (*STARTS, *RELAYED, "file", "respond", "delegate", "revoke", "end")    # every other op is ``unknown_op``
REVOKE = "revoke:"                          # a mark of ``fresh``: a revocation taken in this commit
UNCOMPARED = ("assertion", "key", "generation")     # R3: "equal" compares every other field (numbers by value)
# ``file``: the session's own Workspace scope; ``write_…``: a file in parts (programs.md §10.1)
FILE_ACTIONS = ("read", "write", "list", "stat", "delete", "write_part", "write_end", "write_status", "write_cancel")
FILE_FIELDS = ("path", "encoding", "text", "data", "exclusive", "offset", "length", "upload", "size", "sha256")
SETTINGS_MAX = 4096                         # characters of a user's settings file
EFFECTS = 256                               # unresolved effects of a session: with so many, no new work is begun
KEPT = 1 << 10                              # bytes kept of a target's ``close`` answer or ``ended`` leftovers
ORDER = list(Stage)


class For:
    """What a call of ours is for; ``about`` is the request's number, unless another is said."""
    DERIVE = "derive"
    SETTINGS = "settings"
    TASK = "task"
    CONVERSATION = "conv"
    FILE = "file"
    CLOSE = "conv.end"                      # a conversation, by the session's end
    CLOSER = "session.close"                # a service's name
    CHECK = "effect.check"                  # a ``call_id``
    RECORD = "effect.record"                # a ``call_id``
    UNTOLD = "unresolved"                   # a conversation


OF_A_REQUEST = (For.DERIVE, For.SETTINGS, For.TASK, For.CONVERSATION, For.FILE)
# the calls each state alone starts (B.5; ``check``): every other state, ``SELECT`` included, starts none
STARTS_CALLS = {Step.ASK_ENDS: {For.DERIVE, For.SETTINGS}, Step.SPAWN: {For.TASK}, Step.RELAY: {For.CONVERSATION},
                Step.FILES: {For.FILE}, Step.SETTLE: {For.CHECK}, Step.RECORD: {For.RECORD}, Step.ASK_UNTOLD: {For.UNTOLD},
                Step.CLOSE_CONVERSATIONS: {For.CLOSE}, Step.CLOSE_SERVICES: {For.CLOSER}}


# ---- notices of session-target/v1 (session.md §4.4) ------------------------------------------------------------


class AdminEnd(P.StdMessage, tag="admin_end"):     # target → U: its separate ``admin`` end, transferred with it
    end: Any = None


class Ended(P.StdMessage, tag="ended"):     # target → U, after ``Stop``: what it would have answered ``close``
    unknown: Any = None
    resolvers: Any = None
    more: Any = None
    leftovers: Any = None
    uncertain: Any = None                   # the older form of ``unknown`` (format 6), still read


class Managed(P.StdMessage, tag="managed"):     # U → the managing party: a target's ``admin`` end, passed on unused
    session: str
    conversation: str
    principal: str
    end: Any = None


# ---- what is asked ------------------------------------------------------------------------------------------


def digest(req: dict) -> str:
    return hashlib.sha256(json.dumps(decimals.normal({k: v for k, v in req.items() if k not in UNCOMPARED}),
                                     sort_keys=True).encode()).hexdigest()


def brief(value: Any) -> Any:
    """What is kept of a request once it is dispatched: its fields, each long text replaced by its
    length and digest. The text itself is in the outstanding call, and nowhere once it is answered."""
    if isinstance(value, dict):
        return {k: brief(v) for k, v in value.items()}
    if isinstance(value, str) and len(value) > 256:
        return {"sha256": hashlib.sha256(value.encode()).hexdigest(), "chars": len(value)}
    return value


def asked_of(value: dict) -> tuple[Any, Any] | None:
    """A ``task``'s, ``message``'s or ``steer``'s ``(text, input)``: a text, a structured input (a JSON object, for
    the target to read), or both; ``None`` if neither is given as such. U forwards them unchanged and reads neither."""
    text, given = value.get("text"), value.get("input")
    if text is not None and not isinstance(text, str) or given is not None and not isinstance(given, dict):
        return None
    return (text, given) if text is not None or given is not None else None


def said_of(r: Any) -> dict:
    """What a ``task``, ``message`` or ``steer`` gives its target: the text and the structured input, those given."""
    return {**({"text": r.text} if r.text is not None else {}), **({"input": r.input} if r.input is not None else {})}


def digest_of(value: Any) -> Any:
    """What is kept of a structured input once it is dispatched: its digest and size."""
    if value is None:
        return None
    b = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)}


def admitted(s: SessionState, claims: dict | None, op: Any) -> str | None:
    """``BoundAuthorized_{u0,Del}`` (SEL7.3): the principal ``u`` the assertion authenticates
    (``Auth(k) = (u, c)``), if ``Allow(u, c, q)`` and either ``u = u0`` or a recorded delegation
    ``(u, σ)`` covers ``q``; else ``None``. ``q`` is the request's operation, and ``Allow`` is asked
    for the action ``session:<op>``. Delegations are those of the commit's view (R0, R8)."""
    if claims is None or not isinstance(op, str):
        return None
    u = claims["sub"]
    if not authz.allow(u, f"session:{op}"):
        return None
    return u if u == s.principal or any(d.to == u and op in d.scope for d in L.viewed_delegations(s)) else None


def file_request(value: dict) -> dict | None:
    """A ``file`` request's call to the Workspace (``action`` and its fields), or None if malformed.
    The Workspace checks the path against the session's scope."""
    action = value.get("action")
    if action not in FILE_ACTIONS or not isinstance(value.get("path"), str):
        return None
    return {"op": action, **{k: value[k] for k in FILE_FIELDS if k in value}}


def resolve_request(value: dict) -> dict | None:
    """A ``resolve``'s fields, or None if malformed."""
    given = {k: value[k] for k in ("call_id", "disposition", "evidence", "note") if value.get(k) is not None}
    return given if resolution.well_formed(given) else None


# ---- a target and a user's settings -----------------------------------------------------------------------------


def is_json_type(v: Any, type_: Any) -> bool:
    """``v`` is of the JSON type a target's ``overrides`` name."""
    if type_ == "object":
        return decimals.is_object(v)
    if type_ in ("integer", "number"):
        return isinstance(v, int) and not isinstance(v, bool) or type_ == "number" and decimals.is_number(v)
    return isinstance(v, {"array": list, "string": str, "boolean": bool}.get(type_, ()))


def settable(target: dict, k: str, v: Any) -> bool:
    """A user may set ``k`` to ``v``: the operator opened it to users (``overrides``: field → {type})."""
    allowed = target.get("overrides") or {}
    return k in allowed and isinstance(allowed[k], dict) and is_json_type(v, allowed[k].get("type")) and bounds.representable(v)


def user_settings(target: dict, out: Any) -> dict:
    """The fields of a user's settings file (the Workspace's answer) that the target lets a user
    set (``overrides``); anything else, or a file that is not a JSON object, gives nothing
    (proposals/package-lifecycle.md §2)."""
    text = out.get("ok", {}).get("text") if isinstance(out, dict) and isinstance(out.get("ok"), dict) else None
    if not isinstance(text, str) or len(text) > SETTINGS_MAX:
        return {}
    try:
        doc = decimals.loads(text)
    except ValueError:
        return {}
    return {k: v for k, v in doc.items() if settable(target, k, v)} if isinstance(doc, dict) else {}


SESSION_FIELDS = ("home", "descs", "once", "stream")     # what a target may ask the session to add (``session_fields``)


def session_fields(target: dict) -> list[str]:
    """What the target's definition asks the session to add to its initialization (``session_fields``): only the
    fields it names, never inferred from its other fields. ``home`` needs a ``home`` in its ``init``."""
    named = target.get("session_fields")
    return [f for f in SESSION_FIELDS if isinstance(named, list) and f in named
            and (f != "home" or isinstance((target.get("init") or {}).get("home"), str))]


def settings_path(target: dict) -> str | None:
    """A user's settings file, under the target's ``home``: only for a target given ``home`` that lets a user set
    something (``overrides``)."""
    home = (target.get("init") or {}).get("home")
    return f"{home.rstrip('/')}/settings.json" if isinstance(home, str) and "home" in session_fields(target) \
        and target.get("overrides") else None


def agent_init(s: SessionState, conversation: str, op: str) -> dict:
    """The target's initialization: the configured fields, and those its definition asks for (``session_fields``):
    ``home``, its conversation's archive under the configured ``home`` (by session, then conversation); ``descs``, the
    scoped services' descriptions; ``once``, whether it is a one-shot task; ``stream``, the gateway stream reference
    (the conversation's, not a secret)."""
    given = dict(s.target.get("init") or {})
    added = {"home": lambda: f"{given['home'].rstrip('/')}/conversations/{s.session}/{conversation}",
             "descs": lambda: dict(s.descs), "once": lambda: op == "task",
             "stream": lambda: stream.reference(s.session, conversation)}
    return given | {f: added[f]() for f in session_fields(s.target)}


def interaction_type(s: SessionState) -> str | None:
    """The type of a conversation's own Interaction (session.md §4.4, E2): ``std.ui`` unless the target says
    another, or ``null`` for none."""
    return s.target["interaction"] if "interaction" in s.target else "std.ui"


def kept(value: Any) -> Any:
    """A target's answer or report, as kept for ``cleanup_required`` and the conversation's record: within ``KEPT``."""
    return value if bounds.representable(value) and bounds.size(value) <= KEPT else {"bytes": bounds.size(value) if bounds.representable(value) else None}


def effects_in(said: dict) -> list[dict]:
    """README §5's ``unknown`` (``[{call_id, what}]``), or the older form ``uncertain: [{call_id, tool?, req?}]``, as
    ``[{call_id, tool, req}]``."""
    out = []
    for u in said["unknown"] if isinstance(said.get("unknown"), list) else []:
        if isinstance(u, dict) and (u.get("call_id") is None or isinstance(u.get("call_id"), str)):
            what = u.get("what") if isinstance(u.get("what"), dict) else {}
            out.append({"call_id": u.get("call_id"), "tool": what.get("tool"), "req": what.get("request")})
    for u in said["uncertain"] if isinstance(said.get("uncertain"), list) else []:
        if isinstance(u, dict) and isinstance(u.get("call_id"), str):
            out.append({"call_id": u["call_id"], "tool": u.get("tool"), "req": u.get("req")})
    return out


# ---- the executor -------------------------------------------------------------------------------------------------


class UserSession(Service[SessionState], StandardExecutor[SessionState]):
    type = "std.session"
    control_field = "step"
    INIT = ("principal", "session", "alias", "r", "scoped", "lend", "descs", "children", "closers", "target", "limits", "admin_to",
            "next_key")
    # a target, the registry, an executor of the session, an Interaction or a Tool done with a resolver gives its end
    # back: that says it has ended, and ``closed`` is what follows from it
    HISTORY = ("links", "spawned", "conversations", "r", "children", "effects", "untold", "prompts", "admin_to")

    @staticmethod
    def alias_of(x: Any) -> str | None:
        return x.get("alias") if isinstance(x, dict) else None

    def check(self, before: SessionState | None, after: SessionState) -> bool:
        """A request only goes forward, and what was answered stays (I0, I2); who the session is for is fixed; a
        stopping conversation is closed with its target's end still held (B.3)."""
        if not all((not c.stopping or c.status == "closed" and c.end is not None) and (not c.left or c.stopping)
                   for c in after.conversations.values()) or len(after.effects) > EFFECTS:
            return False
        if before is None:
            return super().check(None, after)
        if not {c.purpose for k, c in after.calls.items() if k not in before.calls} <= STARTS_CALLS.get(before.step, set()):
            return False                    # B.5: an outside request is started only by the state that owns it
        return (before.principal, before.session, before.alias, before.limits) == (after.principal, after.session, after.alias, after.limits) \
            and before.next_seq <= after.next_seq and all(
                r.digest == old.digest and ORDER.index(old.status) <= ORDER.index(r.status)
                and (old.status is not Stage.DONE or r.out == old.out)
                for k, r in after.requests.items() if (old := before.requests.get(k)) is not None)

    def needs(self, s: SessionState) -> set:
        needed = super().needs(s) | {*s.scoped.values(), *(c.end for c in s.closers.values()), *(h.end for h in s.handovers),
                                     *(e for r in s.requests.values() for e in r.ends.values() if e is not None)}
        return needed | {s.r, *s.children.values(), *(p.iota for p in s.prompts)} if s.phase in (Phase.OPEN, Phase.ENDING) else needed

    def limits(self, s: SessionState) -> dict[str, int]:
        return L.limits(s.limits)

    def accepts_input(self, state: SessionState) -> bool:
        """R0: an input is judged against the view of its commit. What an earlier intake made (``fresh``) is in the view
        only once ``INTAKE`` has committed, so until then no input is taken: it waits, never refused for a mark."""
        return super().accepts_input(state) and not state.fresh

    # ---- requests, as they come --------------------------------------------------------------------------------

    @on_input()
    def take_input(self, ctx: HandlerContext[SessionState], body: bytes) -> None:
        """One input, in the commit's input order (R0). Lane operations first (R2, R4, R10), then a
        numbered request (R3): placed in a lane of the view, authorized by the view's delegations,
        within R9's limits; otherwise nothing but the ``refused`` count changes."""
        value, s = json_input(body), ctx.state
        if value is None:                   # not BoundAuthorized (R3, R7)
            s.refused += 1
            return
        op = value["op"]                    # json_input gives a text op
        u = admitted(s, authz.verify_assertion(value.get("assertion"), s.alias), op)
        if u is None:                       # not BoundAuthorized (R3, R7)
            s.refused += 1
        elif op in ("reserve", "lane_close", "release"):
            s.refused += not self.lane_operation(s, u, op, value)
        else:
            self.take_request(ctx, u, op, value)

    @staticmethod
    def lane_operation(s: SessionState, u: str, op: str, value: dict) -> bool:
        if op == "reserve":
            return L.reserve(s, u, value.get("lane"), value.get("at"), value.get("kind", "work"), s.phase is not Phase.OPEN)
        if op == "lane_close":
            return L.lane_close(s, u, value.get("lane"))
        busy = {c.about for c in s.calls.values() if c.purpose in OF_A_REQUEST}
        return L.release(s, u, value.get("lane"), value.get("below"), busy, lambda r: settled_for_release(s, r))

    @staticmethod
    def reportable(s: SessionState) -> list[str]:
        """A8: conversations an earlier ``end`` named ``stopping`` that have since ended (or are gone)."""
        named = {n for r in s.requests.values() if r.op == "end" for n in r.names}
        return sorted(n for n in named if (c := s.conversations.get(n)) is None or not c.stopping)

    def take_request(self, ctx: HandlerContext[SessionState], u: str, op: str, value: dict) -> None:
        s, seq, lane, key = ctx.state, value.get("seq"), value.get("lane"), value.get("key")
        if key is not None and not (isinstance(key, str) and P.is_key(key) and bounds.representable(key)) \
                or not L.placed(s, u, lane, seq, op):
            s.refused += 1                  # unsequenced, or outside the requester's lane (R3, R6)
            return
        assert isinstance(lane, str) and isinstance(seq, int)  # placed: a lane of the view, a number in it
        k, d = str(seq), digest(value)
        if k in s.requests:                 # I2: a retry changes nothing; a different request is a conflict
            if s.requests[k].digest != d and k not in s.conflicts:
                s.conflicts.append(k)
            return
        ending = s.phase is not Phase.OPEN
        # a later ``end`` of the principal: refused closers asked again, ``stopping`` targets left, an outcome reported
        later = ending and s.phase is Phase.ENDING and op == "end" and u == s.principal \
            and not any(r.op == "end" and r.status is Stage.ACCEPTED for r in s.requests.values())
        again = [c for c in s.closers.values() if c.st == "refused" and c.retry] if later else []
        leaving = [c for c in s.conversations.values() if c.stopping and not c.left] if later else []
        if ending and op != "respond" and not (again or leaving or later and self.reportable(s)):
            s.refused += 1                  # R9: after end, no new work, and stop or close has nothing left to do
            return
        asked = {f: v for f, v in value.items() if f != "assertion"}
        fits = bounds.representable(asked) and bounds.size(asked) <= most(op)
        if not (op == "end" and not ending) \
                and not L.room(s.requests, bounds.size(s.to_value()), asked if fits else {"op": op, "action": "stat"}, s.limits):
            s.refused += 1                  # R9: nothing accepted is touched; the lane tells the number was refused
            L.mark(s.lanes[lane], seq, True)
            return
        L.mark(s.lanes[lane], seq, False)
        r = s.requests[k] = Request(op, u, d, seq, lane, key=key)
        if not fits:                        # none of it is kept: a value no commit can hold, or one too large
            self.say(r, P.refused("too_large" if bounds.representable(asked) else "bad_request"))
        elif ending and op == "end":
            for c in again:                 # only the refused ones, never an uncertain one
                c.st = "held"
            for c in leaving:               # the decision to leave it: our spawn end goes back over it (``end``)
                c.left = True
        elif (out := self.take(s, r, value)) is not None:
            self.say(r, out)
        if settled_for_release(s, r):       # in this commit: not so in its view (R4)
            s.fresh.append(L.seq_mark(seq))
        if op == "end" and not ending and r.status is Stage.ACCEPTED:
            s.fresh = []                    # the last of this commit
            s.phase = Phase.ENDING          # read by ``SELECT``: no handler enters a control state

    def take(self, s: SessionState, r: Request, value: dict) -> dict | None:
        """What an admitted request asks (I1), kept in ``r``; or ``U``'s own answer to it."""
        op = r.op
        if op not in OPS:
            return P.refused("unknown_op")
        if len(s.effects) >= EFFECTS and op in (*STARTS, "message"):
            return P.refused("unresolved_effects")      # none is ever forgotten: they are settled first
        if op == "open" or op == "end" and r.by == s.principal:
            return None
        if op == "task" and (given := asked_of(value)) is not None:
            r.text, r.input = given
            return None
        if op == "file" and (asked := file_request(value)) is not None:     # the principal's own (not delegable)
            r.file = asked
            return None
        if op in RELAYED:
            return self.take_relayed(s, r, value)
        if op == "respond":
            return self.take_response(s, r, value)
        if op == "delegate" and r.by == s.principal and isinstance(value.get("to"), str):
            return self.delegate(s, value)
        if op == "revoke" and r.by == s.principal and isinstance(value.get("to"), str):
            return self.revoke(s, value)
        if op in ("delegate", "revoke", "file", "end") and r.by != s.principal:
            return P.refused("not_permitted")
        return P.refused("bad_request")

    def take_relayed(self, s: SessionState, r: Request, value: dict) -> dict | None:
        conversation, effect = value.get("conversation"), None
        if r.op == "resolve":
            r.resolve = resolve_request(value)
            if r.resolve is None:
                return P.refused("bad_request")
            effect = next((e for e in s.effects if e.call_id == r.resolve["call_id"]), None)
            if not isinstance(conversation, str):       # named by its effect
                conversation = effect.conversation if effect else None
        c = s.conversations.get(conversation) if isinstance(conversation, str) else None
        if effect is not None and effect.end is not None and (c is None or c.status != "open"):
            return None                     # its target has ended: it is ours to decide
        if c is None:
            if effect is not None:
                return P.refused("closed")
            return P.refused("unknown_effect" if r.op == "resolve" else "unknown_conversation")
        if c.status != "open":
            return P.refused("already_stopped" if r.op == "stop" else "closed")
        if r.op in ("message", "steer"):
            if (given := asked_of(value)) is None:
                return P.refused("bad_request")
            r.text, r.input = given
        if r.op == "configure":
            settings = value.get("settings")
            if not isinstance(settings, dict):
                return P.refused("bad_request")
            if wrong := sorted(f for f, v in settings.items() if not settable(s.target, f, v)):
                return P.refused(f"not_settable: {wrong[0]}")   # never dropped silently (§4.3)
            r.settings = settings
        r.conversation = conversation
        return None

    @staticmethod
    def take_response(s: SessionState, r: Request, value: dict) -> dict | None:
        """R2, R3: accepted, whatever became of the question; written on ι (``respond``) if it is pending, done
        only by the service's reply. A response must pass both restrictions: U's own policy, and the
        question's (which the service checks again, with the answer's form)."""
        p = prompt_of(s, value.get("prompt"))
        if p is None:                       # not in the record (e.g. dropped by a restore)
            return P.refused("unknown_prompt")
        if r.by not in p.allowed:
            return P.refused("not_permitted")
        if not P.may_respond({"responders": p.responders}, r.by):
            return P.refused("not_responder")
        r.prompt, r.answer = value["prompt"], value.get("answer")
        return None

    def delegate(self, s: SessionState, value: dict) -> dict:
        """I4: a delegation is added only by the admitted input whose decision it is; it authorizes from the next
        commit on (R8). At most ``limits.delegations``."""
        if not authz.allow(s.principal, "delegate-to:" + value["to"]):      # e.g. outside its tenants
            return P.refused("not_permitted")
        scope = value.get("scope")
        if not isinstance(scope, list) or not scope or not all(q in DELEGABLE for q in scope):
            return P.refused("bad_request")
        if len(s.delegations) >= self.limits(s)["delegations"]:
            return P.refused("quota")
        s.delegations.append(Delegation(value["to"], sorted(set(scope))))
        s.fresh.append(L.delegation_mark(len(s.delegations) - 1))
        return P.ok()

    @staticmethod
    def revoke(s: SessionState, value: dict) -> dict:
        """§3: the named operations (all, without ``scope``) leave ``to``'s delegations, with the same timing as a
        delegation: from the next commit's requests on. So the change is marked here (the commit's view still has the
        delegation, R8) and made by ``INTAKE``; the answer names what goes."""
        scope = value.get("scope")
        if scope is not None and (not isinstance(scope, list) or not all(q in DELEGABLE for q in scope)):
            return P.refused("bad_request")
        gone = sorted({q for d in s.delegations if d.to == value["to"] for q in d.scope if scope is None or q in scope})
        s.fresh.append(REVOKE + json.dumps([value["to"], None if scope is None else sorted(set(scope))]))
        return P.ok({"revoked": gone})

    @staticmethod
    def revoked(s: SessionState) -> None:
        """The revocations of the commit before: each named delegation narrowed, or gone when nothing is left of it."""
        for mark in [m for m in s.fresh if m.startswith(REVOKE)]:
            to, scope = json.loads(mark[len(REVOKE):])
            s.delegations = [Delegation(d.to, [q for q in d.scope if scope is not None and q not in scope]) if d.to == to else d
                             for d in s.delegations]
            s.delegations = [d for d in s.delegations if d.scope]

    @staticmethod
    def say(r: Request, out: dict) -> None:
        """``U``'s own answer to a request it dispatches to nobody: a refusal, or a decision that is its own. Marked
        so, and kept apart from a task result, which only a reply to a dispatch gives (``ResultsGrounded``)."""
        r.status, r.out, r.own = Stage.DONE, out, True

    # ---- questions (interaction-lifecycle.md) -----------------------------------------------------------------------

    @handle(P.Prompt)
    def on_prompt(self, ctx: HandlerContext[SessionState], m: P.Prompt) -> None:
        """R7: two separate restrictions, both recorded now. ``allowed``: U's own policy, the principal and the
        users holding a ``respond`` delegation in this commit's view (a later delegation does not widen it).
        ``responders``: the asker's. It is taken when there is room for it, beyond what work may use (at the
        session's end, beyond what questions may); until then it stays unread, and is shown later. Once ``U`` stops,
        nobody can answer it: it is recorded withdrawn, and ι goes back."""
        s, lim = ctx.state, self.limits(ctx.state)
        assert ctx.via is not None  # a message came through an end
        if any(p.iota == ctx.via for p in s.prompts):
            s.strays += 1
            return
        late = s.phase in (Phase.STOPPING, Phase.ENDED)
        free = lim["bytes"] - lim["bytes_headroom"] // (2 if s.phase is Phase.OPEN else 4)
        if not late and bounds.size(s.to_value()) + L.outstanding(s.requests) + bounds.size(m.to_value()) + L.ENTRY > free:
            return ctx.defer()              # until an answer arrives or entries are released
        may = sorted({s.principal, *(d.to for d in L.viewed_delegations(s) if "respond" in d.scope)})
        p = Prompt(ctx.via, m.question, m.kind, m.about, m.conversation, may,
                   m.responders if P.is_users(m.responders) else [], m.observers if P.is_users(m.observers) else [],
                   choices=m.choices if isinstance(m.choices, list) else None)
        if late:                            # given back by ``ended``
            self.settle_prompt(s, p, "withdrawn")
        s.prompts.append(p)

    def named(self, ctx: HandlerContext[SessionState], m: Any) -> Prompt | None:
        """The prompt whose ι the message names and came on; any other such message is refused."""
        via = ctx.via
        assert via is not None  # a message came through an end
        p = next((p for p in ctx.state.prompts if p.iota == via), None) if P.names_channel(via, m) else None
        ctx.state.strays += p is None
        return p

    @handle(P.Resolved)
    def on_resolved(self, ctx: HandlerContext[SessionState], m: P.Resolved) -> None:
        """R1, R3: the service's resolution: the prompt is resolved so, and the dispatched response it replies to is
        done with it. No other response is."""
        s, p = ctx.state, self.named(ctx, m)
        if p is None:
            return
        if p.status == "pending":
            p.answer, p.by = m.answer, m.by
            self.settle_prompt(s, p, "resolved")
            s.fresh += [L.seq_mark(r.seq) for r in s.requests.values() if r.op == "respond" and r.prompt == prompt_id(p.iota)]
        self.responded(s, p, m.request, P.ok({"answer": m.answer, "by": m.by}))

    @handle(P.NotAdmitted)
    def on_not_admitted(self, ctx: HandlerContext[SessionState], m: P.NotAdmitted) -> None:
        """The service refused the dispatched response: that is its result, and the question, still
        pending, may be answered by another."""
        p = self.named(ctx, m)
        if p is not None:
            self.responded(ctx.state, p, m.request, P.refused(m.why))
            if p.sent == m.request:
                p.sent = None

    @handle(P.Respond)
    def on_respond(self, ctx: HandlerContext[SessionState], m: P.Respond) -> None:
        """R4: U's own, unread when the service gave its end of ι back: it resolved nothing. Consumed, so that ι has
        nothing unread and ``WITHDRAW`` can settle its prompt (B.9: never deferred)."""

    @staticmethod
    def responded(s: SessionState, p: Prompt, seq: Any, out: dict) -> None:
        """``reply μ = (κ, r)``: the result of the dispatched response the message names."""
        r = s.requests.get(str(seq))
        if r is not None and r.op == "respond" and r.status is Stage.DISPATCHED and r.prompt == prompt_id(p.iota):
            r.status, r.out = Stage.DONE, out
            s.fresh.append(L.seq_mark(r.seq))

    @staticmethod
    def settle_prompt(s: SessionState, p: Prompt, status: str) -> None:
        """R3, R4. No response gets anything from it: one without a result sees an ``observation``."""
        s.settled += 1
        p.status, p.settled = status, s.settled

    # ---- notices of a target (session-target/v1) --------------------------------------------------------------------

    @staticmethod
    def conversation_of(s: SessionState, via: Endpoint | None) -> str | None:
        return next((n for n, c in s.conversations.items() if c.end is not None and c.end == via), None)

    @handle(AdminEnd)
    def on_admin_end(self, ctx: HandlerContext[SessionState], m: AdminEnd) -> None:
        """C2: a target's separate ``admin`` end, asked for: passed on unused to the managing party (``HAND_OVER``);
        one not asked for is a stray, and goes back to the target over itself."""
        s, end = ctx.state, P.ep(m.end)
        name = self.conversation_of(s, ctx.via)
        if end is None or not ctx.owns(end):
            s.strays += 1
            return
        c = s.conversations.get(name) if name is not None else None
        if c is not None and c.admin_asked and s.admin_to is not None:
            c.admin_asked = False
            s.handovers.append(Handover(end, name or "", "managed"))
        else:
            s.strays += 1
            s.handovers.append(Handover(end, name or "", "stray"))

    @handle(Ended)
    def on_ended(self, ctx: HandlerContext[SessionState], m: Ended) -> None:
        """A8: what a stopped target would have answered ``close``: its unknown effects and resolvers noted as an
        answer's, and its ``leftovers`` published in the conversation's record."""
        s = ctx.state
        name = self.conversation_of(s, ctx.via)
        if name is None:
            s.strays += 1
            return
        assert ctx.via is not None
        said = {"unknown": m.unknown, "uncertain": m.uncertain, "resolvers": m.resolvers, "more": m.more}
        before = len(s.effects)
        self.note_effects(ctx, name, ctx.via, P.ok(said), bounds.answer())
        s.leftovers[name] = {"leftovers": kept(m.leftovers), "unknown": len(s.effects) - before,
                             **({"more": True} if m.more else {})}

    # ---- answers, by what was asked ------------------------------------------------------------------------------------

    def answered(self, ctx: HandlerContext[SessionState], key: int, call: Pending, out: dict) -> None:
        s, about = ctx.state, call.about
        unread = out == P.refused("returned") and ctx.owns(call.to.dual)    # our own call came back: nobody read it
        match call.purpose:
            case For.DERIVE:                # one refused is left out
                end = P.ep(P.ok_end(out)) if P.outcome(out) == "ok" else None
                r, n = s.requests[about], next(n for n, e in s.scoped.items() if e == call.to)
                r.ends[n] = end if ctx.owns(end) else None
                r.needs[f"derive:{n}"] = "ready" if r.ends[n] is not None else "failed"
            case For.SETTINGS:
                r = s.requests[about]
                r.settings = user_settings(s.target, out)
                r.needs["settings"] = "ready" if P.outcome(out) == "ok" else "failed"
            case For.TASK | For.CONVERSATION if unread:
                r = s.requests[about]
                self.say(r, P.refused("closed"))
                s.fresh.append(L.seq_mark(r.seq))
            case For.TASK | For.CONVERSATION | For.FILE:
                self.request_answered(ctx, s.requests[about], call, out)
            case For.CLOSE:
                c = s.conversations[about]
                c.status = "closed"
                if not unread:              # a ``close`` that came back unread is confirmed by the returned end
                    c.close_out = kept(out)
                    self.note_effects(ctx, about, call.to, out, bounds.answer())
            case For.CLOSER:
                c, said = s.closers[about], P.outcome(out)
                c.st = {"ok": "settled", "uncertain": "uncertain"}.get(said, "refused")
                c.out, c.retry = bounds.fit(out, 4 * bounds.SMALL, ran=True), said == "refused"
            case For.CHECK:
                self.checked(s, next(e for e in s.effects if e.call_id == about), out)
            case For.RECORD:
                self.recorded(s, next(e for e in s.effects if e.call_id == about), out)
            case For.UNTOLD if not unread:
                self.note_effects(ctx, about, call.to, out, bounds.answer())

    def request_answered(self, ctx: HandlerContext[SessionState], r: Request, call: Pending, out: dict) -> None:
        s, room = ctx.state, L.reserved(r.op, True, action=(r.file or {}).get("op"))
        if bounds.size(out) > room:         # above what was kept free for it: ``U`` says so, and that it was done
            said = out.get("ok") if isinstance(out.get("ok"), dict) else {}
            self.say(r, P.ok({"result_too_large": {"bytes": bounds.size(out)}}))
            listed = len(s.effects)
            if call.purpose != For.FILE:
                self.note_effects(ctx, r.conversation, call.to, out, room // 2)
            if s.effects[listed:]:
                r.out = P.ok({"result_too_large": {"bytes": bounds.size(out)},
                              "unknown": [{"call_id": e.call_id, "what": {"tool": e.tool} if e.tool is not None else {}}
                                          for e in s.effects[listed:]], **({"more": True} if said.get("more") else {})})
        else:
            r.status, r.out = Stage.DONE, out
            if call.purpose != For.FILE:
                self.note_effects(ctx, r.conversation, call.to, out, room - bounds.size(r.out))
        s.fresh.append(L.seq_mark(r.seq))
        c = s.conversations.get(r.conversation) if r.conversation is not None else None
        if c is not None and (r.op == "close" or r.op == "task"):
            c.status = "closed"             # a once conversation ends with its task's answer
        if r.op == "resolve" and (P.outcome(out) == "ok" or out == P.refused("already_resolved")):
            assert r.resolve is not None        # a resolve is taken only with one
            s.effects = [e for e in s.effects if e.call_id != r.resolve["call_id"]]

    # ---- effects of unknown outcome (README §5) ------------------------------------------------------------------------

    @staticmethod
    def note_effects(ctx: HandlerContext[SessionState], conversation: str | None, agent: Endpoint, out: dict, room: int) -> None:
        """What a target's answer (or ``ended`` notice) says of them: each effect; the channels to settle them, if it
        ends; and whether it has more to say. The list takes the ``room`` the answer left: a request is left out where
        it has none, and an effect that still has none (a standard Agent leaves enough) is in the answer and the
        ledger only. One with no ``call_id`` cannot be settled: it is listed as the operator's."""
        s, said = ctx.state, out.get("ok")
        if not isinstance(said, dict):
            return
        listed, asked = {e.call_id: e for e in s.effects if e.call_id is not None}, []
        for u in effects_in(said):
            if u["call_id"] in listed or len(s.effects) >= EFFECTS:
                continue
            e = Unresolved(u["call_id"], conversation, u["tool"], None)
            if (n := bounds.size(e.to_value())) <= room:
                room -= n
                if e.call_id is not None:
                    listed[e.call_id] = e
                s.effects.append(e)
                asked.append((e, u["req"]))
        for e, req in asked:                # each is named first; then what it asked, where there is room
            if (n := bounds.size(req)) <= room:
                e.req, room = req, room - n
        for given in said["resolvers"] if isinstance(said.get("resolvers"), list) else []:
            end, calls = (P.ep(given.get("ep")), given.get("calls")) if isinstance(given, dict) else (None, None)
            if ctx.owns(end) and isinstance(calls, list):
                for c in calls:
                    if isinstance(c, str) and c in listed:
                        listed[c].end = end
        if said.get("more"):
            s.untold.append(Untold(agent, conversation))

    def checked(self, s: SessionState, e: Unresolved, out: dict) -> None:
        """Whether it may be said. The commit that answers the user is the decision (C-c)."""
        assert e.asked is not None          # set when the check was asked
        r, e.asked = s.requests[e.asked], None
        got = resolution.looked_up(out)
        if got.get("allowed"):
            assert r.resolve is not None    # the request is a resolve
            e.decision = resolution.decide([e.call_id, s.session, r.seq], {**r.resolve, **self.who(s, r)}, got)
            self.say(r, P.ok({"resolution": e.decision}))
        else:
            self.say(r, P.refused(got["why"]))
            if got["why"] == "already_resolved":    # e.g. decided in a history a restore removed: that decision stands
                s.effects.remove(e)
        r.resolve = brief(r.resolve)
        s.fresh.append(L.seq_mark(r.seq))

    @staticmethod
    def recorded(s: SessionState, e: Unresolved, out: dict) -> None:
        if P.outcome(out) == "ok" or out == P.refused("already_resolved"):
            s.effects.remove(e)
        else:
            log.warning("session %s: the resolution of %s was not recorded: %s", s.session, e.call_id, out)
            e.unrecorded = str(out.get("refused", P.outcome(out)))

    @staticmethod
    def who(s: SessionState, r: Request) -> dict:
        """Who decides, and under what: the principal, or a delegation."""
        return {"by": r.by, "under": "principal" if r.by == s.principal else "delegation"}

    # ---- the bookkeeping K, at the top of every state (B.5) -----------------------------------------------------------

    def upkeep(self, ctx: TransitionContext[SessionState]) -> None:
        """K, in every state, ``SELECT`` included: only README §8a's five things, and no commit of its own. It sends
        answers already decided and ``release`` (``tend``), and closes the channels whose other end came back, with the
        one field naming each (``closed``). Strays are counted by the handlers. It starts no request."""
        self.tend(ctx)

    def closed(self, s: SessionState, ends: set) -> None:
        """K: an end whose other end came back is closed; the one field that names it is cleared."""
        super().closed(s, ends)
        s.spawned = [e for e in s.spawned if e not in ends]
        s.untold = [u for u in s.untold if u.end not in ends]
        s.effects = [e for e in s.effects if e.end not in ends]     # the Tool is done with its resolver: all are settled
        s.children = {n: e for n, e in s.children.items() if e not in ends}
        for name, c in s.conversations.items():
            if c.end is not None and c.end in ends:
                c.end, c.status, c.stopping, c.left = None, "closed", False, False
                s.untold = [u for u in s.untold if u.conversation != name]
            if c.ui is not None and c.ui in ends:
                c.ui = None
        if s.r in ends:
            s.r = None
        if s.admin_to in ends:
            s.admin_to = None

    # ---- what each state has to do: pure reads of the state and the view (B.5) ------------------------------------------

    @staticmethod
    def each(s: SessionState, stage: Stage, *ops: str) -> list[tuple[str, Request]]:
        """The requests in ``stage``, in the order of their numbers (R1)."""
        return sorted(((k, r) for k, r in s.requests.items() if r.status is stage and r.op in ops), key=lambda x: x[1].seq)

    @staticmethod
    def running(s: SessionState) -> bool:
        """A request is still being carried out, or a conversation is not closed (a dispatched response to a
        withdrawn question is not running: nobody will reply to it; nor is a ``stopping`` target: ``end`` names it)."""
        return any(c.status != "closed" for c in s.conversations.values()) or any(
            r.op != "end" and not settled_for_release(s, r) and (r.op != "respond" or r.status is Stage.DISPATCHED)
            for r in s.requests.values())

    @staticmethod
    def whole(ctx: TransitionContext[SessionState], iota: Endpoint) -> bool:
        """ι's two ends are both here, with nothing unread on either (R4)."""
        return ctx.owns(iota) and ctx.owns(iota.dual) and not ctx.view.unread(iota) and not ctx.view.unread(iota.dual)

    @staticmethod
    def files(ctx: TransitionContext[SessionState]) -> Endpoint | None:
        """The session's scoped end to a workspace (by its description's kind), if it is held."""
        s = ctx.state
        name = next((n for n in sorted(s.scoped) if (s.descs.get(n) or {}).get("kind") == "workspace"), None)
        return s.scoped[name] if name is not None and ctx.owns(s.scoped[name]) else None

    @staticmethod
    def conversation(s: SessionState, r: Request) -> Conversation | None:
        return s.conversations.get(r.conversation) if r.conversation is not None else None

    def withdrawals_due(self, ctx: TransitionContext[SessionState]) -> list[Prompt]:
        """``WITHDRAW``'s work (R4): pending prompts whose asker gave ι back (both ends here, nothing unread)."""
        return [p for p in ctx.state.prompts if p.status == "pending" and self.whole(ctx, p.iota)]

    @staticmethod
    def lanes_due(s: SessionState) -> list[str]:
        """``DROP_LANES``'s work (R5): lanes finished by an earlier commit, and those already marked ``over``."""
        return [n for n, ln in s.lanes.items() if ln.over or L.finished(ln)]

    def responses_due(self, ctx: TransitionContext[SessionState]) -> list[tuple[Prompt, Request]]:
        """``RESPOND``'s work: per pending prompt with nothing sent and ι held, its first accepted response (by ``seq``)."""
        s = ctx.state
        pending = {prompt_id(p.iota): p for p in s.prompts if p.status == "pending" and p.sent is None and self.there(ctx, p.iota)}
        first: dict[str, Request] = {}
        for _, r in self.each(s, Stage.ACCEPTED, "respond"):
            if r.prompt in pending:
                first.setdefault(r.prompt, r)
        return [(pending[pid], r) for pid, r in first.items()]

    def prompts_due(self, ctx: TransitionContext[SessionState]) -> list[Prompt]:
        """``DROP_PROMPTS``'s work (R5): settled prompts no unreleased response names, outside the last ``settled_prompts``
        (those kept take no more than half the bytes headroom holds, but always the last one is), whose ι can go: wholly
        ours with nothing unread, or ours to give back. One with something unread on ι stays."""
        s, lim = ctx.state, self.limits(ctx.state)
        def latest_first(p: Prompt) -> int:
            assert p.settled is not None    # set together with its status (``settle_prompt``)
            return -p.settled
        settled = sorted((p for p in s.prompts if p.status != "pending"), key=latest_first)
        left, kept_ = lim["bytes_headroom"] // 2, 0
        for p in settled[:max(lim["settled_prompts"], 1)]:
            left -= bounds.size(p.to_value())
            if kept_ and left < 0:
                break
            kept_ += 1
        names = {r.prompt for r in s.requests.values() if r.op == "respond"}
        return [p for p in settled[kept_:] if prompt_id(p.iota) not in names
                and (self.whole(ctx, p.iota) or ctx.owns(p.iota) and not ctx.owns(p.iota.dual))]

    def retirements_due(self, ctx: TransitionContext[SessionState]) -> tuple[list[Conversation], list[str]]:
        """``RETIRE``'s work: conversations whose target has ended and whose Interaction is still to be stopped; and those
        whose target and Interaction are both gone, named by no entry and no effect."""
        s = ctx.state
        named = {r.conversation for r in s.requests.values()} | {n for r in s.requests.values() for n in r.names} \
            | {e.conversation for e in s.effects}
        stop = [c for c in s.conversations.values() if c.end is None and c.ui is not None and not c.ui_stopped
                and self.there(ctx, c.ui)]
        gone = [n for n, c in s.conversations.items() if c.status == "closed" and c.end is None and c.ui is None and n not in named]
        return stop, gone

    def read_room(self, s: SessionState) -> bool:
        """There is room for one more read's answer (R9)."""
        lim = self.limits(s)
        return bounds.size(s.to_value()) + L.outstanding(s.requests) + bounds.content() <= lim["bytes"] - lim["bytes_headroom"]

    @staticmethod
    def read_out(s: SessionState) -> bool:
        return any(x.op == "file" and x.status is Stage.DISPATCHED and x.file is not None and x.file["op"] in L.READS
                   for x in s.requests.values())

    def files_due(self, ctx: TransitionContext[SessionState]) -> bool:
        """``FILES``'s work: an accepted ``file``, unless the first is a read with no room that waits for another read."""
        first = next(iter(self.each(ctx.state, Stage.ACCEPTED, "file")), None)
        if first is None:
            return False
        f = first[1].file
        assert f is not None                # a file request is taken only with one
        return not (self.files(ctx) is not None and f["op"] in L.READS and not self.read_room(ctx.state) and self.read_out(ctx.state))

    @staticmethod
    def target_env(ctx: TransitionContext[SessionState]) -> bool:
        """A target's environment is here: ``r`` held, or none configured."""
        return ctx.state.r is None or ctx.owns(ctx.state.r)

    def asks_due(self, ctx: TransitionContext[SessionState]) -> bool:
        """``ASK_ENDS``'s work: an accepted ``task``/``open``, or a start with a need ``wanted``."""
        s = ctx.state
        return self.target_env(ctx) and bool(self.each(s, Stage.ACCEPTED, *STARTS) or any(
            "wanted" in r.needs.values() for _, r in self.each(s, Stage.MAKING, *STARTS)))

    def spawns_due(self, ctx: TransitionContext[SessionState]) -> list[tuple[str, Request]]:
        """``SPAWN``'s work: starts with every need answered (none ``wanted`` or ``asked``)."""
        if not self.target_env(ctx):
            return []
        return [(k, r) for k, r in self.each(ctx.state, Stage.MAKING, *STARTS)
                if not {"wanted", "asked"} & set(r.needs.values())]

    def relays_due(self, s: SessionState) -> list[tuple[str, Request]]:
        """``RELAY``'s work: accepted relayed entries; a ``resolve`` with no conversation is ``SETTLE``'s."""
        return [(k, r) for k, r in self.each(s, Stage.ACCEPTED, *RELAYED) if r.op != "resolve" or self.conversation(s, r) is not None]

    def settles_due(self, ctx: TransitionContext[SessionState]) -> bool:
        """``SETTLE``'s work: an accepted ``resolve`` of an effect ``U`` owns (no conversation) that is not waiting for a
        check already asked."""
        s = ctx.state
        for _, r in self.each(s, Stage.ACCEPTED, "resolve"):
            assert r.resolve is not None    # a resolve is taken only with one
            e = next((e for e in s.effects if e.call_id == r.resolve["call_id"]), None)
            if self.conversation(s, r) is None and not (e is not None and e.decision is None and ctx.owns(e.end) and e.asked is not None):
                return True
        return False

    @staticmethod
    def records_due(ctx: TransitionContext[SessionState]) -> list[Unresolved]:
        """``RECORD``'s work: decisions committed and not recorded, with no ``RECORD`` out and the resolver held."""
        s = ctx.state
        telling = {c.about for c in s.calls.values() if c.purpose == For.RECORD}
        return [e for e in s.effects if e.decision is not None and e.unrecorded is None and e.call_id not in telling and ctx.owns(e.end)]

    def untold_room(self, s: SessionState) -> bool:
        return bounds.size(s.to_value()) + L.outstanding(s.requests) + bounds.answer() <= self.limits(s)["bytes"]

    def stops_due(self, ctx: TransitionContext[SessionState]) -> list[Conversation]:
        """``STOP_TARGETS``'s work: a target that answered ``close`` and still holds its ends, no call out on it."""
        s = ctx.state
        return [c for c in s.conversations.values() if c.status == "closed" and c.end is not None and not c.stopping
                and self.there(ctx, c.end) and not any(x.to == c.end for x in s.calls.values())]

    def leavings_due(self, ctx: TransitionContext[SessionState]) -> list[Conversation]:
        """``LEAVE_TARGETS``'s work: a target a later ``end`` left, once that ``end`` is answered and no call is out on it."""
        s = ctx.state
        if self.each(s, Stage.ACCEPTED, "end"):
            return []
        return [c for c in s.conversations.values() if c.left and c.end is not None and not any(x.to == c.end for x in s.calls.values())]

    def next_step(self, ctx: TransitionContext[SessionState]) -> Step | None:
        """``SELECT``'s choice, in B.5's priority order: the first state with work, or none."""
        s = ctx.state
        if s.fresh:
            return Step.INTAKE
        if self.withdrawals_due(ctx):
            return Step.WITHDRAW
        if self.lanes_due(s):
            return Step.DROP_LANES
        if s.handovers:
            return Step.HAND_OVER
        if self.responses_due(ctx):
            return Step.RESPOND
        if self.prompts_due(ctx):
            return Step.DROP_PROMPTS
        if s.phase in (Phase.OPEN, Phase.ENDING):
            stop, gone = self.retirements_due(ctx)
            for due, step in ((stop or gone, Step.RETIRE), (self.files_due(ctx), Step.FILES), (self.asks_due(ctx), Step.ASK_ENDS),
                              (self.spawns_due(ctx), Step.SPAWN), (self.relays_due(s), Step.RELAY),
                              (self.settles_due(ctx), Step.SETTLE), (self.records_due(ctx), Step.RECORD),
                              (s.untold and self.untold_room(s), Step.ASK_UNTOLD)):
                if due:
                    return step
        if s.phase is Phase.ENDING:
            quiet_end = bool(self.each(s, Stage.ACCEPTED, "end")) and not self.running(s)
            if any(c.status == "open" for c in s.conversations.values()):
                return Step.CLOSE_CONVERSATIONS
            if self.stops_due(ctx):
                return Step.STOP_TARGETS
            if quiet_end and any(c.st == "held" for c in s.closers.values()):
                return Step.CLOSE_SERVICES
            if quiet_end and all(c.st in SETTLED for c in s.closers.values()):
                return Step.ANSWER_END
            if self.leavings_due(ctx):
                return Step.LEAVE_TARGETS
            if not s.requests and not s.spawned and not s.untold and not s.handovers and self.quiet(ctx) \
                    and all(c.status == "closed" and c.ui is None for c in s.conversations.values()):
                return Step.LEAVE
        if s.phase is Phase.LEAVING and not ctx.owns(s.r):
            return Step.STOP_CHILDREN
        if s.phase is Phase.STOPPING and not s.children and self.quiet(ctx) \
                and not any(r.op == "respond" and r.status is Stage.DISPATCHED for r in s.requests.values()):
            return Step.GIVE_BACK
        return None

    # ---- the state functions (B.5): each begins with K; each but ``SELECT`` and ``ENDED`` ends by entering the next ------

    @state(Step.SELECT)
    def select(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: inputs, answers, notices, returned ends. Sends: K's only. Next: ``next_step``, or rests."""
        self.upkeep(ctx)
        if (step := self.next_step(ctx)) is not None:
            ctx.enter(step)

    @state(Step.INTAKE)
    def take_intake(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: ``fresh`` (what the last intake made). Sends: nothing. The revocations it recorded applied, then
        ``fresh`` cleared, in one commit: from the next commit on, inputs are judged with it in their view. Next:
        SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        self.revoked(s)
        s.fresh = []
        ctx.enter(Step.SELECT)

    @state(Step.WITHDRAW)
    def withdraw_prompts(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: a pending prompt whose asker gave ι back (R4). Sends: nothing (its dispatched responses observe
        ``withdrawn``, and their answers are K's). Next: SELECT."""
        self.upkeep(ctx)
        for p in self.withdrawals_due(ctx):
            self.settle_prompt(ctx.state, p, "withdrawn")
        ctx.enter(Step.SELECT)

    @state(Step.DROP_LANES)
    def drop_lanes(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: a lane finished by an earlier commit (R5): that commit, which still holds the lane's ``by`` and
        ``low``, is the recorded acknowledgement. Sends: nothing. Two commits: the lanes marked ``over``, then removed;
        lost between, the ``over`` lanes are removed at the next entry. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        done = self.lanes_due(s)
        if any(not s.lanes[n].over for n in done):
            for n in done:
                s.lanes[n].over = True
            ctx.commit()
        s.lanes = {n: ln for n, ln in s.lanes.items() if n not in done}
        ctx.enter(Step.SELECT)

    @state(Step.JOIN)
    def join(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: its creation. Sends: ``member`` on ``r`` (SEL5.4: the registry is its environment). Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        if s.r is not None and ctx.owns(s.r):
            ctx.send(s.r, P.Member())
        ctx.enter(Step.SELECT)

    @state(Step.HAND_OVER)
    def hand_over(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: ``handovers`` (an ``admin_end``). Sends: each received ``admin`` end passed on unused to the managing
        party with ``managed``, or (a stray, or with nobody to take it) given back to its target over itself. Next:
        SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        for h in s.handovers:
            if h.to == "managed" and s.admin_to is not None and self.there(ctx, s.admin_to):
                ctx.send(s.admin_to, Managed(s.session, h.conversation, s.principal, P.ref(h.end)))
                ctx.transfer(h.end, via=s.admin_to)
            elif ctx.owns(h.end):
                ctx.transfer(h.end, via=h.end)
        s.handovers = []
        ctx.enter(Step.SELECT)

    @state(Step.RESPOND)
    def respond(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: an accepted ``respond`` to a pending prompt with nothing sent. Sends: per prompt one ``Respond`` on ι,
        the first response's, with its responder (R2, R3); the next only if the service refuses it. One commit per
        prompt. Next: SELECT."""
        self.upkeep(ctx)
        for n, (p, r) in enumerate(self.responses_due(ctx)):
            if n:
                ctx.commit()
            p.sent, r.status = r.seq, Stage.DISPATCHED
            ctx.send(p.iota, P.Respond(iota=P.ref(p.iota)["chan"], request=r.seq, answer=r.answer, principal=r.by))
        ctx.enter(Step.SELECT)

    @state(Step.DROP_PROMPTS)
    def drop_prompts(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: settled prompts beyond those kept (``prompts_due``). Sends: ι closed when wholly ours, else ``U``'s
        end given back through ι so that the service closes it. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        for p in self.prompts_due(ctx):
            if self.whole(ctx, p.iota):
                ctx.close(p.iota)
            else:
                ctx.transfer(p.iota, via=p.iota)
            s.prompts.remove(p)
        ctx.enter(Step.SELECT)

    @state(Step.RETIRE)
    def retire(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: a target's end back. Sends: ``Stop`` on the conversation's Interaction (``ui_stopped`` in the same
        commit); a conversation whose target and Interaction are gone, named by nothing, goes with its leftovers. Next:
        SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        stop, gone = self.retirements_due(ctx)
        for c in stop:
            assert c.ui is not None         # ``retirements_due``
            ctx.send(c.ui, P.Stop())
            c.ui_stopped = True
        for name in gone:
            del s.conversations[name]
            s.leftovers.pop(name, None)
        ctx.enter(Step.SELECT)

    @state(Step.FILES)
    def ask_files(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: accepted ``file`` requests. Sends: each through the session's own Workspace end, which answers
        within the principal's scope only (``FILE``); one commit per request. A read waits while there is no room for its
        answer and another read is still out; with none out it is refused (R9). Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        end = self.files(ctx)
        for n, (k, r) in enumerate(self.each(s, Stage.ACCEPTED, "file")):
            if n:
                ctx.commit()
            assert r.file is not None       # a file request is taken only with one
            if end is None:
                self.say(r, P.refused("no_files"))
            elif r.file["op"] in L.READS and not self.read_room(s):
                if self.read_out(s):
                    break                   # it waits for that answer
                self.say(r, P.refused("quota"))
            else:
                r.status = Stage.DISPATCHED
                self.call(ctx, end, {**r.file, "origin": s.session}, For.FILE, k)
                r.file = brief(r.file)
        ctx.enter(Step.SELECT)

    @state(Step.ASK_ENDS)
    def ask_ends(self, ctx: TransitionContext[SessionState]) -> None:
        """First half of a start. Waits for: an accepted ``task``/``open`` (it becomes ``making`` with its ``needs``: a new
        end of each scoped service, made by the service (SEL11 W1, ``derive`` or its ``lend`` call), and the user's
        settings file), or a need ``wanted``. Sends: every wanted need's call together, each recorded ``asked`` in the
        commit that sends it. Next: SELECT; the answers are recorded by their handlers and ``SPAWN`` acts on them later."""
        s = ctx.state
        self.upkeep(ctx)
        files, path = self.files(ctx), settings_path(s.target)
        for _, r in self.each(s, Stage.ACCEPTED, *STARTS):
            r.status = Stage.MAKING
            r.needs = {f"derive:{n}": "wanted" for n, e in s.scoped.items() if ctx.owns(e)}
            if path and files is not None:
                r.needs["settings"] = "wanted"
        wanted = [(k, r, need) for k, r in self.each(s, Stage.MAKING, *STARTS) for need, st in r.needs.items() if st == "wanted"]
        for k, r, need in self.paced(ctx, wanted, lambda _: L.ENTRY):
            if need == "settings":
                to, req, purpose = files, {"op": "read", "path": path, "length": 4 * SETTINGS_MAX}, For.SETTINGS
            else:
                name = need.split(":", 1)[1]
                to, req, purpose = s.scoped.get(name), s.lend.get(name, {"op": "derive"}), For.DERIVE
            if to is None or not ctx.owns(to):
                r.needs[need] = "failed"    # its service is gone: the target gets nothing of it
                continue
            self.call(ctx, to, req, purpose, k)
            r.needs[need] = "asked"
        ctx.enter(Step.SELECT)

    @state(Step.SPAWN)
    def spawn(self, ctx: TransitionContext[SessionState]) -> None:
        """Second half of a start. Waits for: a ``making`` entry with every need answered. Sends, in one commit per entry:
        the target, its environment a new end to ``R`` (if the session has one), its tools the ends that came and its
        conversation's own Interaction, and its task (``TASK``); or, if the target's or the Interaction's own
        initialization contract refuses its probe, the derived ends back, nothing spawned, and own ``bad_target``. The conversation is named by the spawn channel's name
        (request-identity.md §6 item 3): never reused, restores included. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        for n, (k, r) in enumerate(self.spawns_due(ctx)):
            if n:
                ctx.commit()
            r.needs = {}
            target, given = s.target["type"], {**agent_init(s, "", r.op), **(r.settings or {})}
            tools = {name: e for name, e in r.ends.items() if e is not None and ctx.owns(e)}
            r.ends = {}
            ui_type = interaction_type(s)
            probe = {**given, **({"env": P.endpoint_env(PROBE)} if s.r is not None else {}),
                     "tools": dict.fromkeys([*tools, *(["interaction"] if ui_type else [])], PROBE)}
            admin = s.admin_to is not None and self.takes(target, {**probe, "admin": "separate"})
            if not admin and not self.takes(target, probe) or ui_type and not self.takes(ui_type, {"parent": PROBE}):
                for e in tools.values():
                    ctx.transfer(e, via=e)
                self.say(r, P.refused("bad_target"))
                continue
            registry = ctx.duplicate(s.r) if s.r is not None else None
            ui = ctx.spawn(ui_type, lambda me: {"parent": P.ref(me)}) if ui_type else None
            if ui is not None:
                tools["interaction"] = ctx.duplicate(ui)     # its ask end

            def params(me: Endpoint, r: Request = r, tools: dict = tools, registry: Endpoint | None = registry,
                       admin: bool = admin, given: dict = given) -> dict:
                named = agent_init(s, prompt_id(me), r.op)
                return {**given, **{f: named[f] for f in ("home", "stream") if f in session_fields(s.target)},
                        **({"env": P.endpoint_env(P.ref(registry))} if registry is not None else {}),
                        **({"admin": "separate"} if admin else {}), "tools": {name: P.ref(e) for name, e in tools.items()}}
            agent = ctx.spawn(target, params)
            for e in (*([registry] if registry is not None else []), *tools.values()):
                ctx.transfer(e, via=agent)
            s.spawned.append(agent)
            r.conversation = prompt_id(agent)
            s.conversations[r.conversation] = Conversation(agent, once=r.op == "task", ui=ui, admin_asked=admin)
            if r.op == "open":              # until closed; its messages are relayed
                self.say(r, P.ok({"conversation": r.conversation}))
                continue
            r.status = Stage.DISPATCHED
            self.call(ctx, agent, {"op": "task", **said_of(r)}, For.TASK, k)
            r.text, r.input = brief(r.text), digest_of(r.input)
        ctx.enter(Step.SELECT)

    @staticmethod
    def takes(target: str, params: dict) -> bool:
        try:
            packages.initial_payload(target, params)
        except (InitError, packages.PackageError):
            return False
        return True

    @state(Step.RELAY)
    def relay(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: accepted relayed entries. Sends: each to its conversation's target (``CONVERSATION``), answered with
        its answer; one commit per entry. A conversation not open, or its target gone: own ``closed``. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        for n, (k, r) in enumerate(self.relays_due(s)):
            if n:
                ctx.commit()
            c = self.conversation(s, r)
            if c is None or c.status != "open" or c.end is None or not self.there(ctx, c.end):
                self.say(r, P.refused("closed"))
                continue
            if r.op == "close":
                c.status = "closing"
            said: dict[str, Any] = {}
            if r.op in ("message", "steer"):
                said = said_of(r)
            elif r.op == "configure":
                said = {"settings": r.settings}
            elif r.op == "resolve":
                assert r.resolve is not None    # a resolve is taken only with one
                said = {**r.resolve, **self.who(s, r)}
            r.status = Stage.DISPATCHED
            self.call(ctx, c.end, {"op": r.op, **said}, For.CONVERSATION, k)
            r.text, r.input, r.resolve = brief(r.text), digest_of(r.input), brief(r.resolve)
        ctx.enter(Step.SELECT)

    @state(Step.SETTLE)
    def settle(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: an accepted ``resolve`` of an effect whose target ended. Sends: ``check_effect`` through the effect's
        resolver (``CHECK``), one commit per send; its answer, committed by its handler, is the decision, which
        ``RECORD`` tells the Tool in a later activation. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        sent = False
        for k, r in self.each(s, Stage.ACCEPTED, "resolve"):
            if self.conversation(s, r) is not None:
                continue                    # RELAY's
            assert r.resolve is not None    # a resolve is taken only with one
            e = next((e for e in s.effects if e.call_id == r.resolve["call_id"]), None)
            if e is None or e.decision is not None:
                self.say(r, P.refused("already_resolved"))
            elif not ctx.owns(e.end):
                self.say(r, P.refused("closed"))
            elif e.asked is None:           # else it waits for the decision being made
                if sent:
                    ctx.commit()
                e.asked, sent = k, True
                self.call(ctx, e.end, {"op": "check_effect", "call_id": e.call_id, "disposition": r.resolve["disposition"],
                                       "evidence": r.resolve.get("evidence")}, For.CHECK, e.call_id)
        ctx.enter(Step.SELECT)

    @state(Step.RECORD)
    def record_resolutions(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: a decision committed and not recorded (``records_due``). Sends: ``record_resolution`` with it
        through the effect's resolver (``RECORD``), one commit per send; the Tool takes a repeat. Next: SELECT."""
        self.upkeep(ctx)
        for n, e in enumerate(self.records_due(ctx)):
            if n:
                ctx.commit()
            self.call(ctx, e.end, {"op": "record_resolution", "call_id": e.call_id, "resolution": e.decision}, For.RECORD, e.call_id)
        ctx.enter(Step.SELECT)

    @state(Step.ASK_UNTOLD)
    def ask_untold(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: a target that ended with ``more`` to name, and room for its answer. Sends: ``unresolved`` on its end
        (``UNTOLD``), one commit per ask; it ends only when it has told everything. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        n = 0
        while s.untold and self.untold_room(s):
            if n:
                ctx.commit()
            n += 1
            u = s.untold.pop(0)
            if self.there(ctx, u.end):
                self.call(ctx, u.end, {"op": "unresolved"}, For.UNTOLD, u.conversation or "")
        ctx.enter(Step.SELECT)

    @state(Step.CLOSE_CONVERSATIONS)
    def close_conversations(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: ``end`` admitted, an open conversation (a running ``once`` one too). Sends: ``close`` to each target
        there (``CLOSE``), recorded ``closing`` in the commit that sends it; one with no target is ``closed``. Next:
        SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        for name, c in self.paced(ctx, [(n, c) for n, c in s.conversations.items() if c.status == "open"], lambda _: L.ENTRY):
            if c.end is not None and self.there(ctx, c.end):
                c.status = "closing"        # its target hands over its duties and ends
                self.call(ctx, c.end, {"op": "close"}, For.CLOSE, name)
            else:
                c.status = "closed"
        ctx.enter(Step.SELECT)

    @state(Step.STOP_TARGETS)
    def stop_targets(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: a target that answered ``close`` and still holds its ends. Sends: ``Stop`` on its spawn channel,
        ``stopping`` in the same commit. Next: SELECT."""
        self.upkeep(ctx)
        for c in self.stops_due(ctx):
            assert c.end is not None        # ``stops_due``
            ctx.send(c.end, P.Stop())
            c.stopping = True
        ctx.enter(Step.SELECT)

    @state(Step.CLOSE_SERVICES)
    def close_services(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: ``end`` accepted, nothing running, a closer ``held``. Sends: each provisioned service's configured end
        call (a Sandbox's ``dispose``; ``CLOSER``), ``sent`` in the commit that sends it; one whose end is gone is refused
        ``not_held``. Next: SELECT."""
        self.upkeep(ctx)
        for n, c in self.paced(ctx, [(n, c) for n, c in sorted(ctx.state.closers.items()) if c.st == "held"], lambda _: 4 * bounds.SMALL):
            if ctx.owns(c.end):
                c.st = "sent"
                self.call(ctx, c.end, c.call, For.CLOSER, n)
            else:
                c.st, c.out, c.retry = "refused", P.refused("not_held"), False
        ctx.enter(Step.SELECT)

    @state(Step.ANSWER_END)
    def answer_end(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: ``end`` accepted, nothing running, every closer settled. Sends: nothing; the entry's answer is ``ok``,
        or ``ok {cleanup_required}`` naming each service and conversation that did not confirm its end: a closer's
        answer, a target's ``close`` answer that is not ``ok``, a ``stopping`` target, and (A8) an earlier ``end``'s
        ``stopping`` target that has since ended (``{ended}``) or that this ``end`` leaves (``"left"``). Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        asked = self.each(s, Stage.ACCEPTED, "end")
        if asked and not self.running(s) and all(c.st in SETTLED for c in s.closers.values()):
            r = asked[0][1]
            services = {n: c.out for n, c in sorted(s.closers.items()) if c.st != "settled"}
            conversations: dict[str, Any] = {}
            for n in self.reportable(s):
                conversations[n] = {"ended": s.leftovers.get(n, {})}
            for n, c in sorted(s.conversations.items()):
                if c.left:
                    conversations[n] = "left"
                elif c.stopping:
                    conversations[n] = "stopping"
                elif c.close_out is not None and P.outcome(c.close_out) != "ok":
                    conversations[n] = c.close_out
            left = {**services, **({"conversations": conversations} if conversations else {})}
            self.say(r, P.ok({"cleanup_required": left} if left else {}))
            r.names = sorted(n for n, c in s.conversations.items() if c.stopping and not c.left)
        ctx.enter(Step.SELECT)

    @state(Step.LEAVE_TARGETS)
    def leave_targets(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: a target a later ``end`` left. Sends: our spawn end given back over it, in the commit that clears
        it. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        for c in self.leavings_due(ctx):
            if c.end is not None and ctx.owns(c.end):
                s.spawned = [e for e in s.spawned if e != c.end]
                ctx.transfer(c.end, via=c.end)
            c.end, c.left, c.stopping = None, False, False
        ctx.enter(Step.SELECT)

    @state(Step.LEAVE)
    def leave(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: everything said and released. Sends: ``leave`` and ``Stop`` on ``r``. ``phase = leaving``. Next:
        SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        if s.r is not None and ctx.owns(s.r):
            ctx.send(s.r, P.Leave())
            ctx.send(s.r, P.Stop())
        s.phase = Phase.LEAVING
        ctx.enter(Step.SELECT)

    @state(Step.STOP_CHILDREN)
    def stop_children(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: ``R`` to have given ``r`` back (it gives every end back, that one last). Sends: ``Stop`` to each of
        the session's own executors. ``phase = stopping``. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        for e in s.children.values():
            if self.there(ctx, e):
                ctx.send(e, P.Stop())
        s.phase = Phase.STOPPING
        ctx.enter(Step.SELECT)

    @state(Step.GIVE_BACK)
    def give_back_all(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: no child, no response dispatched, nothing out. Sends: every end given back; a question nobody can
        answer any more is withdrawn, a response still accepted answered ``unknown_prompt``. ``phase = ended``. Next:
        ENDED."""
        s = ctx.state
        self.upkeep(ctx)
        for p in s.prompts:
            if p.status == "pending":
                self.settle_prompt(s, p, "withdrawn")
        for r in [r for r in s.requests.values() if r.op == "respond" and r.status is Stage.ACCEPTED]:
            self.say(r, P.refused("unknown_prompt"))
        self.give_back(ctx)
        s.phase = Phase.ENDED
        ctx.enter(Step.ENDED)

    @state(Step.ENDED)
    def ended(self, ctx: TransitionContext[SessionState]) -> None:
        """Waits for: no end in view. Sends: a ι that came after ``GIVE_BACK`` (its prompt taken ``withdrawn``) given back
        over itself; then it terminates, in the first commit of an activation with no end in view."""
        s = ctx.state
        late = [p for p in s.prompts if ctx.owns(p.iota)]
        for p in late:
            ctx.transfer(p.iota, via=p.iota)
            s.prompts.remove(p)
        if not late and not ctx.view.endpoints:
            ctx.terminate()
