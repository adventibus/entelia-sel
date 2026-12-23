"""The User executor (SEL7, SEL9; docs/spec/programs.md §8): one for each session, exposed by its Worker as
``session.<id>``.

**What a client asks** is recorded once, under its number in a lane (I0–I4; proposals/request-identity.md,
``lanes``), and only if it is BoundAuthorized: the assertion verifies to a principal ``u``,
``Allow(u, session:<op>)`` holds, and ``u`` is the session's principal or holds a recorded delegation for the
operation. A request goes ``accepted → [making →] dispatched → done``, and only the answer to its own dispatch
makes it done, except for what ``U`` answers by itself (``own``).

**A task** goes to a new Agent (``target``). ``U`` asks each scoped service for a new end of the same scope, and
for the user's settings; then one commit makes the Agent, with a new end to the registry as its environment and
those ends as its tools, and sends the task. A conversation (``open``) is the same, and stays.

**A question** of the session is mirrored for the user, named by its channel ι (interaction-lifecycle.md). A
response goes through ι with its responder, one at a time; the service's reply resolves the question.

**An effect of unknown outcome** (external-effects.md X4) is listed until somebody says what happened. While its
Agent is there, the decision is the Agent's. An Agent that ends gives ``U`` the channel to settle it, and the
decision is then ``U``'s: checked with the Tool, committed with its answer, and told to the ledger.

**The end** (``end``): what runs is finished, conversations are closed, the provisioned services told, and the
client told what could not be cleaned up. When all of that is released, ``U`` stops the registry, then the
session's own executors, gives every end back and terminates: in this order no two executors hand back the two
ends of one channel at once. Its alias stays bound in the Engine (engine.md §13).

Everything a user may see is in what ``U`` has committed (K4 egress, SEL21.4)."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable, Iterator
from typing import Any

from entelia import packages
from entelia.initialization import InitError
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, TransitionContext, handle, on_input, state
from entelia_std import authz, bounds, decimals, resolution, runtime, stream
from entelia_std import protocol as P
from entelia_std.inputs import json_input
from entelia_std.keyed import Pending, Service

from . import lanes as L
from .state import (
    SETTLED,
    Conversation,
    Delegation,
    Phase,
    Prompt,
    Request,
    SessionState,
    Stage,
    Unresolved,
    Untold,
    most,
    prompt_id,
    prompt_of,
    settled_for_release,
)

log = logging.getLogger("entelia_session")

PROBE = {"chan": {"init": 0}, "sign": "+"}  # any reference: only the shape of a state is checked
STARTS = ("task", "open")                   # the requests that make an Agent
RELAYED = ("message", "stop", "close", "refresh", "resolve")    # calls to an open conversation's Agent
# the requests a delegation may cover (its scope σ); reserve, release and lane_close only if named (R7)
DELEGABLE = ("task", "respond", "open", "message", "stop", "close", "refresh", "resolve", "reserve", "release", "lane_close")
UNCOMPARED = ("assertion", "key", "generation")     # R3: "equal" compares every other field (numbers by value)
# ``file``: the session's own Workspace scope; ``write_…``: a file in parts (programs.md §10.1)
FILE_ACTIONS = ("read", "write", "list", "stat", "delete", "write_part", "write_end", "write_status", "write_cancel")
FILE_FIELDS = ("path", "encoding", "text", "data", "exclusive", "offset", "length", "upload", "size", "sha256")
SETTINGS_MAX = 4096                         # characters of a user's settings file
SETTLED_PROMPTS = 64                        # R5: the settled prompts kept for the prompt list (``session_limits.settled_prompts``)
EFFECTS = 256                               # unresolved effects of a session: with so many, no new work is begun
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
    """A ``task``'s or ``message``'s ``(text, input)``: a text, a structured input (a JSON object, for the target to
    read), or both; ``None`` if neither is given as such. U forwards them unchanged and reads neither."""
    text, given = value.get("text"), value.get("input")
    if text is not None and not isinstance(text, str) or given is not None and not isinstance(given, dict):
        return None
    return (text, given) if text is not None or given is not None else None


def said_of(r: Any) -> dict:
    """What a ``task`` or ``message`` gives its target: the text and the structured input, those given."""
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


def user_settings(target: dict, out: Any) -> dict:
    """The fields of a user's settings file (the Workspace's answer) that the target lets a user
    set (``overrides``: field → {type}); anything else, or a file that is not a JSON object, gives
    nothing (proposals/package-lifecycle.md §2)."""
    text = out.get("ok", {}).get("text") if isinstance(out, dict) and isinstance(out.get("ok"), dict) else None
    if not isinstance(text, str) or len(text) > SETTINGS_MAX:
        return {}
    try:
        doc = decimals.loads(text)
    except ValueError:
        return {}
    allowed = target.get("overrides") or {}
    return {k: v for k, v in doc.items() if k in allowed and is_json_type(v, allowed[k].get("type")) and bounds.representable(v)} \
        if isinstance(doc, dict) else {}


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


def settled_prompts() -> int:
    """R5's ``settled_prompts``: the deployment's ``session_limits`` value, at least 1, so that a
    prompt's settled status is always committed before the prompt is dropped."""
    given = (runtime.config().get("session_limits") or {}).get("settled_prompts", SETTLED_PROMPTS)
    return max(int(given), 1)


# ---- the executor -------------------------------------------------------------------------------------------------


class UserSession(Service[SessionState], StandardExecutor[SessionState]):
    type = "std.session"
    control_field = "phase"
    INIT = ("principal", "session", "alias", "r", "scoped", "descs", "children", "closers", "target")
    # an Agent, the registry, an executor of the session, or a Tool done with a resolver gives its end back: that says it
    # has ended, and ``closed`` is what follows from it
    HISTORY = ("links", "spawned", "conversations", "r", "children", "effects", "untold", "prompts")

    @staticmethod
    def alias_of(x: Any) -> str | None:
        return x.get("alias") if isinstance(x, dict) else None

    def check(self, before: SessionState | None, after: SessionState) -> bool:
        """A request only goes forward, and what was answered stays (I0, I2); who the session is for is fixed."""
        if before is None:
            return super().check(None, after)
        return (before.principal, before.session, before.alias) == (after.principal, after.session, after.alias) \
            and before.next_seq <= after.next_seq and all(
                r.digest == old.digest and ORDER.index(old.status) <= ORDER.index(r.status)
                and (old.status is not Stage.DONE or r.out == old.out)
                for k, r in after.requests.items() if (old := before.requests.get(k)) is not None)

    def needs(self, s: SessionState) -> set:
        needed = super().needs(s) | {*s.scoped.values(), *(c.end for c in s.closers.values()),
                                     *(e for r in s.requests.values() for e in r.ends.values() if e is not None)}
        return needed | {s.r, *s.children.values(), *(p.iota for p in s.prompts)} if s.phase in (Phase.OPEN, Phase.ENDING) else needed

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
        again = [c for c in s.closers.values() if c.st == "refused" and c.retry] if ending and op == "end" and u == s.principal \
            and not any(r.op == "end" and r.status is Stage.ACCEPTED for r in s.requests.values()) else []
        if ending and op != "respond" and not again:
            s.refused += 1                  # R9: after end, no new work, and stop or close has nothing left to do
            return
        asked = {f: v for f, v in value.items() if f != "assertion"}
        kept = bounds.representable(asked) and bounds.size(asked) <= most(op)
        if not (op == "end" and not ending) \
                and not L.room(s.requests, bounds.size(s.to_value()), asked if kept else {"op": op, "action": "stat"}):
            s.refused += 1                  # R9: nothing accepted is touched; the lane tells the number was refused
            L.mark(s.lanes[lane], seq, True)
            return
        L.mark(s.lanes[lane], seq, False)
        r = s.requests[k] = Request(op, u, d, seq, lane, key=key)
        if not kept:                        # none of it is kept: a value no commit can hold, or one too large
            self.say(r, P.refused("too_large" if bounds.representable(asked) else "bad_request"))
        elif again:                         # only the refused ones, never an uncertain one
            for c in again:
                c.st = "held"
        elif (out := self.take(s, r, value)) is not None:
            self.say(r, out)
        if settled_for_release(s, r):       # in this commit: not so in its view (R4)
            s.fresh.append(L.seq_mark(seq))
        if op == "end" and not ending and r.status is Stage.ACCEPTED:
            s.fresh = []                    # the last of this commit
            ctx.enter(Phase.ENDING)

    def take(self, s: SessionState, r: Request, value: dict) -> dict | None:
        """What an admitted request asks (I1), kept in ``r``; or ``U``'s own answer to it."""
        op = r.op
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
        return P.refused("bad_request")

    @staticmethod
    def take_relayed(s: SessionState, r: Request, value: dict) -> dict | None:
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
            return None                     # its Agent has ended: it is ours to decide
        if c is None:
            if effect is not None:
                return P.refused("closed")
            return P.refused("unknown_effect" if r.op == "resolve" else "unknown_conversation")
        if c.status != "open":
            return P.refused("already_stopped" if r.op == "stop" else "closed")
        if r.op == "message":
            if (given := asked_of(value)) is None:
                return P.refused("bad_request")
            r.text, r.input = given
        r.conversation = conversation
        return None

    @staticmethod
    def take_response(s: SessionState, r: Request, value: dict) -> dict | None:
        """R2, R3: accepted, whatever became of the question; written on ι (``respond``) if it is pending, done
        only by the service's reply. A response must pass both restrictions: U's own policy, and the
        question's (which the service checks again)."""
        p = prompt_of(s, value.get("prompt"))
        if p is None:                       # not in the record (e.g. dropped by a restore)
            return P.refused("unknown_prompt")
        if r.by not in p.allowed:
            return P.refused("not_authorized")
        if not P.may_respond({"responders": p.responders}, r.by):
            return P.refused("not_responder")
        r.prompt, r.answer = value["prompt"], value.get("answer")
        return None

    @staticmethod
    def delegate(s: SessionState, value: dict) -> dict:
        """I4: a delegation is added only by the admitted input whose decision it is; it authorizes from the next
        commit on (R8)."""
        if not authz.allow(s.principal, "delegate-to:" + value["to"]):      # e.g. outside its tenants
            return P.refused("denied")
        scope = value.get("scope")
        if not isinstance(scope, list) or not scope or not all(q in DELEGABLE for q in scope):
            return P.refused("bad_request")
        s.delegations.append(Delegation(value["to"], sorted(set(scope))))
        s.fresh.append(L.delegation_mark(len(s.delegations) - 1))
        return P.ok()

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
        session's end, beyond what questions may); until then it stays unread, and is shown later."""
        s, lim = ctx.state, L.limits()
        assert ctx.via is not None  # a message came through an end
        if any(p.iota == ctx.via for p in s.prompts):
            s.strays += 1
            return
        free = lim["bytes"] - lim["bytes_headroom"] // (2 if s.phase is Phase.OPEN else 4)
        if bounds.size(s.to_value()) + L.outstanding(s.requests) + bounds.size(m.to_value()) + L.ENTRY > free:
            return ctx.defer()
        may = sorted({s.principal, *(d.to for d in L.viewed_delegations(s) if "respond" in d.scope)})
        s.prompts.append(Prompt(ctx.via, m.question, m.kind, m.about, m.conversation, may,
                                m.responders if P.is_users(m.responders) else [],
                                m.observers if P.is_users(m.observers) else []))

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
        """R4: U's own, unread when the service gave its end of ι back: it resolved nothing."""
        assert ctx.via is not None  # a message came through an end
        if all(p.iota != ctx.via.dual for p in ctx.state.prompts):
            ctx.defer()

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

    # ---- answers, by what was asked ------------------------------------------------------------------------------------

    def answered(self, ctx: HandlerContext[SessionState], key: int, call: Pending, out: dict) -> None:
        s, about = ctx.state, call.about
        match call.purpose:
            case For.DERIVE:                # one refused is left out
                end = P.ep(P.ok_end(out)) if P.outcome(out) == "ok" else None
                s.requests[about].ends[next(n for n, e in s.scoped.items() if e == call.to)] = end if ctx.owns(end) else None
            case For.SETTINGS:
                s.requests[about].settings = user_settings(s.target, out)
            case For.TASK | For.CONVERSATION | For.FILE:
                self.request_answered(ctx, s.requests[about], call, out)
            case For.CLOSE:
                s.conversations[about].status = "closed"
                self.note_effects(ctx, about, call.to, out, bounds.answer())
            case For.CLOSER:
                c, said = s.closers[about], P.outcome(out)
                c.st = {"ok": "settled", "uncertain": "uncertain"}.get(said, "refused")
                c.out, c.retry = bounds.fit(out, 4 * bounds.SMALL, ran=True), said == "refused"
            case For.CHECK:
                self.checked(s, next(e for e in s.effects if e.call_id == about), out)
            case For.RECORD:
                self.recorded(s, next(e for e in s.effects if e.call_id == about), out)
            case For.UNTOLD:
                self.note_effects(ctx, about, call.to, out, bounds.answer())

    def request_answered(self, ctx: HandlerContext[SessionState], r: Request, call: Pending, out: dict) -> None:
        s, room = ctx.state, L.reserved(r.op, True, action=(r.file or {}).get("op"))
        if bounds.size(out) > room:         # above what was kept free for it: ``U`` says so itself
            self.say(r, P.refused("result_too_large"))
        else:
            r.status, r.out = Stage.DONE, out
        s.fresh.append(L.seq_mark(r.seq))
        if r.op == "close":
            assert r.conversation is not None   # a close is taken only for an open conversation
            s.conversations[r.conversation].status = "closed"
        if r.op == "resolve" and (P.outcome(out) == "ok" or out == P.refused("already_resolved")):
            assert r.resolve is not None        # a resolve is taken only with one
            s.effects = [e for e in s.effects if e.call_id != r.resolve["call_id"]]
        if call.purpose != For.FILE:
            self.note_effects(ctx, r.conversation, call.to, out, room - bounds.size(r.out))

    # ---- effects of unknown outcome (external-effects.md X4) -----------------------------------------------------------

    @staticmethod
    def note_effects(ctx: HandlerContext[SessionState], conversation: str | None, agent: Endpoint, out: dict, room: int) -> None:
        """What an Agent's answer says of them: each effect; the channels to settle them, if it ends; and whether it has
        more to say. Also when the answer itself was too large to keep. The list takes the ``room`` the answer left: a
        request is left out where it has none, and an effect that still has none (a standard Agent leaves enough) is in
        the answer and the ledger only."""
        s, said = ctx.state, out.get("ok")
        if not isinstance(said, dict):
            return
        listed, asked = {e.call_id: e for e in s.effects}, []
        for u in said["uncertain"] if isinstance(said.get("uncertain"), list) else []:
            if not isinstance(u, dict) or not isinstance(u.get("call_id"), str) or u["call_id"] in listed:
                continue
            e = Unresolved(u["call_id"], conversation, u.get("tool"), None)
            if (n := bounds.size(e.to_value())) <= room:
                room -= n
                listed[e.call_id] = e
                s.effects.append(e)
                asked.append((e, u.get("req")))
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

    # ---- what it does -------------------------------------------------------------------------------------------------

    @state(Phase.OPEN)
    def serve(self, ctx: TransitionContext[SessionState]) -> None:
        s = ctx.state
        s.fresh = []                        # no input of this commit is left
        if bounds.size(s.to_value()) > bounds.payload() // 16:
            ctx.commit()                    # what came has a commit of its own
        if not s.joined and s.r is not None and ctx.owns(s.r):  # SEL5.4: the registry is its environment
            ctx.send(s.r, P.Member())
            s.joined = True
        self.tend(ctx)
        self.drop_lanes(ctx)
        self.withdraw(ctx)
        self.respond(ctx)
        self.drop_prompts(ctx)
        self.ask_files(ctx)
        self.make_agents(ctx)
        self.relay(ctx)
        self.settle_effects(ctx)

    @state(Phase.ENDING)
    def end(self, ctx: TransitionContext[SessionState]) -> None:
        s = ctx.state
        self.serve(ctx)
        for name, c in self.paced(ctx, [(n, c) for n, c in s.conversations.items() if c.status == "open"], lambda _: L.ENTRY):
            c.status = "closing"            # its Agent returns everything and ends
            self.call(ctx, c.end, {"op": "close"}, For.CLOSE, name)
        asked = self.each(s, Stage.ACCEPTED, "end")
        if asked and not self.running(s):
            self.close_services(ctx)
            if all(c.st in SETTLED for c in s.closers.values()):
                # ended either way; one refused or uncertain is named with its answer: never ok alone
                left = {n: c.out for n, c in sorted(s.closers.items()) if c.st != "settled"}
                self.say(asked[0][1], P.ok({"cleanup_required": left} if left else {}))
        if not s.requests and not s.spawned and not s.untold and self.quiet(ctx) and all(c.status == "closed" for c in s.conversations.values()):
            if s.r is not None and ctx.owns(s.r):
                ctx.send(s.r, P.Leave())
                ctx.send(s.r, P.Stop())
            ctx.enter(Phase.LEAVING)

    @state(Phase.LEAVING)
    def leave(self, ctx: TransitionContext[SessionState]) -> None:
        self.tend(ctx)
        if not ctx.owns(ctx.state.r):       # it has given every end back, this one too
            for e in ctx.state.children.values():
                if self.there(ctx, e):
                    ctx.send(e, P.Stop())
            ctx.enter(Phase.STOPPING)

    @state(Phase.STOPPING)
    def stop_own(self, ctx: TransitionContext[SessionState]) -> None:
        self.tend(ctx)
        if not ctx.state.children and self.quiet(ctx):
            self.give_back(ctx)
            ctx.enter(Phase.ENDED)

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[SessionState]) -> None:
        if not ctx.view.endpoints:
            ctx.terminate()

    @staticmethod
    def each(s: SessionState, stage: Stage, *ops: str) -> list[tuple[str, Request]]:
        """The requests in ``stage``, in the order of their numbers (R1)."""
        return sorted(((k, r) for k, r in s.requests.items() if r.status is stage and r.op in ops), key=lambda x: x[1].seq)

    @staticmethod
    def running(s: SessionState) -> bool:
        """A request is still being carried out, or a conversation is open (a dispatched response to a withdrawn
        question is not: nobody will reply to it)."""
        return any(c.status != "closed" for c in s.conversations.values()) or any(
            r.op != "end" and not settled_for_release(s, r) and (r.op != "respond" or r.status is Stage.DISPATCHED)
            for r in s.requests.values())

    def closed(self, s: SessionState, ends: set) -> None:
        super().closed(s, ends)
        s.spawned = [e for e in s.spawned if e not in ends]
        s.untold = [u for u in s.untold if u.end not in ends]
        s.effects = [e for e in s.effects if e.end not in ends]     # the Tool is done with its resolver: all are settled
        s.children = {n: e for n, e in s.children.items() if e not in ends}
        for c in s.conversations.values():
            if c.end in ends:
                c.status = "closed"
        if s.r in ends:
            s.r = None

    @staticmethod
    def drop_lanes(ctx: TransitionContext[SessionState]) -> None:
        """R5: a finished lane survives the commit that finished it (its ``by`` and ``low`` are the recorded
        acknowledgement)."""
        s = ctx.state
        done = [n for n, ln in s.lanes.items() if L.finished(ln)]
        for n in done:
            s.lanes[n].over = True
        if done:
            ctx.commit()
            s.lanes = {n: ln for n, ln in s.lanes.items() if n not in done}

    # ---- questions ------------------------------------------------------------------------------------------------------

    @staticmethod
    def whole(ctx: TransitionContext[SessionState], iota: Endpoint) -> bool:
        """ι's two ends are both here, with nothing unread on either (R4)."""
        return ctx.owns(iota) and ctx.owns(iota.dual) and not ctx.view.unread(iota) and not ctx.view.unread(iota.dual)

    def withdraw(self, ctx: TransitionContext[SessionState]) -> None:
        """R4: the asker is gone (the service returned its end of ι). No response to the question has a result; each
        observes the withdrawal."""
        for p in ctx.state.prompts:
            if p.status == "pending" and self.whole(ctx, p.iota):
                self.settle_prompt(ctx.state, p, "withdrawn")

    def respond(self, ctx: TransitionContext[SessionState]) -> None:
        """R2, R3: for each pending prompt one ``Respond``, the first one's, with its responder; the next only if the
        service refuses it."""
        s = ctx.state
        pending = {prompt_id(p.iota): p for p in s.prompts if p.status == "pending" and p.sent is None and ctx.owns(p.iota)}
        first: dict[str, tuple[str, Request]] = {}
        for k, r in self.each(s, Stage.ACCEPTED, "respond"):
            if r.prompt in pending:
                first.setdefault(r.prompt, (k, r))
        for pid, (_, r) in first.items():
            p = pending[pid]
            p.sent, r.status = r.seq, Stage.DISPATCHED
            ctx.send(p.iota, P.Respond(iota=P.ref(p.iota)["chan"], request=r.seq, answer=r.answer, principal=r.by))
            ctx.commit()

    def drop_prompts(self, ctx: TransitionContext[SessionState]) -> None:
        """R5: a settled prompt no unreleased response names, outside the last ``settled_prompts``, goes, and ι with it:
        closed here, or U's end given back through ι so that the service closes it. Those kept take no more than half the
        bytes headroom holds, but always the last one is."""
        s = ctx.state
        def latest_first(p: Prompt) -> int:
            assert p.settled is not None    # set together with its status (``respond``)
            return -p.settled
        settled = sorted((p for p in s.prompts if p.status != "pending"), key=latest_first)
        left, kept = L.limits()["bytes_headroom"] // 2, 0
        for p in settled[:settled_prompts()]:
            left -= bounds.size(p.to_value())
            if kept and left < 0:
                break
            kept += 1
        names = {r.prompt for r in s.requests.values() if r.op == "respond"}
        for p in [p for p in settled[kept:] if prompt_id(p.iota) not in names]:
            if self.whole(ctx, p.iota):
                ctx.close(p.iota)
            elif ctx.owns(p.iota) and not ctx.owns(p.iota.dual):
                ctx.transfer(p.iota, via=p.iota)
            else:
                continue                    # something is unread on it
            s.prompts.remove(p)
        ctx.commit()

    # ---- files ------------------------------------------------------------------------------------------------------------

    @staticmethod
    def files(ctx: TransitionContext[SessionState]) -> Endpoint | None:
        """The session's scoped end to a workspace (by its description's kind), if it is held."""
        s = ctx.state
        name = next((n for n in sorted(s.scoped) if (s.descs.get(n) or {}).get("kind") == "workspace"), None)
        return s.scoped[name] if name is not None and ctx.owns(s.scoped[name]) else None

    def ask_files(self, ctx: TransitionContext[SessionState]) -> None:
        """A file of the session's workspace scope, through the session's own end: the Workspace answers within the
        principal's scope only. A read waits while there is no room for its answer and another read is still to be
        answered; with none, it is refused (R9)."""
        s, end, lim = ctx.state, self.files(ctx), L.limits()
        for k, r in self.each(s, Stage.ACCEPTED, "file"):
            if end is None:
                self.say(r, P.refused("no_files"))
                continue
            assert r.file is not None       # a file request is taken only with one
            if r.file["op"] in L.READS and bounds.size(s.to_value()) + L.outstanding(s.requests) + bounds.content() \
                    > lim["bytes"] - lim["bytes_headroom"]:
                if any(x.op == "file" and x.status is Stage.DISPATCHED and x.file is not None and x.file["op"] in L.READS for x in s.requests.values()):
                    return
                self.say(r, P.refused("quota"))
                continue
            r.status = Stage.DISPATCHED
            self.call(ctx, end, {**r.file, "origin": s.session}, For.FILE, k)
            r.file = brief(r.file)
            ctx.commit()

    # ---- Agents -------------------------------------------------------------------------------------------------------------

    def make_agents(self, ctx: TransitionContext[SessionState]) -> None:
        """For each request that makes one: what its Agent needs is asked for; when all has come, the Agent."""
        s = ctx.state
        if not ctx.owns(s.r):
            return                          # its Agent would have no environment
        for _, r in self.each(s, Stage.ACCEPTED, *STARTS):
            r.status = Stage.MAKING
        for k, r in self.each(s, Stage.MAKING, *STARTS):
            asked = {(c.purpose, c.to) for c in s.calls.values() if c.about == k}
            # a new end of the same scope, made by the service (SEL11 W1)
            due: list[tuple[str, Endpoint, dict[str, Any]]] = [(For.DERIVE, e, {"op": "derive"}) for n, e in s.scoped.items() if n not in r.ends and ctx.owns(e)]
            if (path := settings_path(s.target)) and r.settings is None and (files := self.files(ctx)):
                due.append((For.SETTINGS, files, {"op": "read", "path": path, "length": 4 * SETTINGS_MAX}))
            for purpose, to, req in self.paced(ctx, [d for d in due if d[:2] not in asked], lambda _: L.ENTRY):
                self.call(ctx, to, req, purpose, k)
            if not any(c.about == k and c.purpose in (For.DERIVE, For.SETTINGS) for c in s.calls.values()):
                self.make_agent(ctx, k, r)
                ctx.commit()

    def make_agent(self, ctx: TransitionContext[SessionState], k: str, r: Request) -> None:
        """One commit: the Agent, its environment a new end to ``R``, its tools the ends that came, and its task. The
        conversation is named by the spawn channel's name (request-identity.md §6 item 3): never reused, restores
        included."""
        s = ctx.state
        target, given = s.target["type"], {**agent_init(s, "", r.op), **(r.settings or {})}
        tools = {n: e for n, e in r.ends.items() if e is not None and ctx.owns(e)}
        r.ends = {}
        try:                                # the target's own initialization contract decides; nothing is done if it refuses
            packages.initial_payload(target, {**given, "env": P.endpoint_env(PROBE), "tools": dict.fromkeys(tools, PROBE)})
        except (InitError, packages.PackageError):
            for e in tools.values():
                ctx.transfer(e, via=e)
            return self.say(r, P.refused("bad_target"))
        assert s.r is not None              # make_agents checked that it is owned
        registry = ctx.duplicate(s.r)

        def params(me: Endpoint) -> dict:
            named = agent_init(s, prompt_id(me), r.op)
            return {**given, **{f: named[f] for f in ("home", "stream") if f in session_fields(s.target)},
                    "env": P.endpoint_env(P.ref(registry)), "tools": {n: P.ref(e) for n, e in tools.items()}}
        agent = ctx.spawn(target, params)
        for e in (registry, *tools.values()):
            ctx.transfer(e, via=agent)
        s.spawned.append(agent)
        r.conversation = prompt_id(agent)
        if r.op == "open":                  # until closed; its messages are relayed
            s.conversations[r.conversation] = Conversation(agent)
            return self.say(r, P.ok({"conversation": r.conversation}))
        r.status = Stage.DISPATCHED
        self.call(ctx, agent, {"op": "task", **said_of(r)}, For.TASK, k)
        r.text, r.input = brief(r.text), digest_of(r.input)

    def relay(self, ctx: TransitionContext[SessionState]) -> None:
        """To the conversation's Agent; answered with its answer. A decision on an effect whose Agent has ended is ours."""
        s = ctx.state
        for k, r in self.each(s, Stage.ACCEPTED, *RELAYED):
            c = s.conversations.get(r.conversation) if r.conversation is not None else None
            if c is None and r.op == "resolve":
                continue                    # ``settle_effects``
            if c is None or c.status != "open" or not self.there(ctx, c.end):
                self.say(r, P.refused("closed"))
                continue
            if r.op == "close":
                c.status = "closing"
            said: dict[str, Any] = {}
            if r.op == "message":
                said = said_of(r)
            elif r.op == "resolve":
                assert r.resolve is not None    # a resolve is taken only with one
                said = {**r.resolve, **self.who(s, r)}
            r.status = Stage.DISPATCHED
            self.call(ctx, c.end, {"op": r.op, **said}, For.CONVERSATION, k)
            r.text, r.input, r.resolve = brief(r.text), digest_of(r.input), brief(r.resolve)
            ctx.commit()

    def settle_effects(self, ctx: TransitionContext[SessionState]) -> None:
        s = ctx.state
        for k, r in self.each(s, Stage.ACCEPTED, "resolve"):
            assert r.resolve is not None    # a resolve is taken only with one
            e = next((e for e in s.effects if e.call_id == r.resolve["call_id"]), None)
            if e is None or e.decision is not None:
                self.say(r, P.refused("already_resolved"))
            elif not ctx.owns(e.end):
                self.say(r, P.refused("closed"))
            elif e.asked is None:           # else it waits for the decision being made
                e.asked = k
                self.call(ctx, e.end, {"op": "check_effect", "call_id": e.call_id, "disposition": r.resolve["disposition"],
                                       "evidence": r.resolve.get("evidence")}, For.CHECK, e.call_id)
                ctx.commit()
        telling = {c.about for c in s.calls.values() if c.purpose == For.RECORD}
        for e in [e for e in s.effects if e.decision is not None and e.unrecorded is None and e.call_id not in telling and ctx.owns(e.end)]:
            self.call(ctx, e.end, {"op": "record_resolution", "call_id": e.call_id, "resolution": e.decision}, For.RECORD, e.call_id)
            ctx.commit()
        while s.untold and bounds.size(s.to_value()) + L.outstanding(s.requests) + bounds.answer() <= L.limits()["bytes"]:
            u = s.untold.pop(0)             # it ends only when it has told everything
            if self.there(ctx, u.end):
                self.call(ctx, u.end, {"op": "unresolved"}, For.UNTOLD, u.conversation or "")
            ctx.commit()

    def close_services(self, ctx: TransitionContext[SessionState]) -> None:
        """Each provisioned service's configured end call (a Sandbox's ``dispose``: its runtime and its runs removed)."""
        for n, c in self.paced(ctx, [(n, c) for n, c in sorted(ctx.state.closers.items()) if c.st == "held"], lambda _: 4 * bounds.SMALL):
            if ctx.owns(c.end):
                c.st = "sent"
                self.call(ctx, c.end, c.call, For.CLOSER, n)
            else:
                c.st, c.out, c.retry = "refused", P.refused("not_held"), False
