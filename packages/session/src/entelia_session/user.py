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
from entelia_std import authz, bounds, decimals, runtime, stream
from entelia_std import protocol as P
from entelia_std.base import Standard, StdState, json_input
from entelia_std.fragments import Caller, Environment, Invalid, Server

from . import lanes as L


UNCOMPARED = ("assertion", "key", "generation")  # R3: "equal" compares every other field (numbers by value)


def digest(req: dict) -> str:
    return hashlib.sha256(json.dumps(decimals.normal({k: v for k, v in req.items() if k not in UNCOMPARED}),
                                     sort_keys=True).encode()).hexdigest()


PROBE = {"chan": {"init": 0}, "sign": "+"}  # any reference: only the shape of a state is checked
# the requests a delegation may cover (its scope σ); reserve, release and lane_close only if named (R7)
DELEGABLE = ("task", "respond", "open", "message", "stop", "close", "refresh", "resolve", "reserve", "release", "lane_close")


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


def own(out: dict) -> dict:
    """``U``'s own answer to a request it dispatches to nobody: a refusal, or a decision that is its
    own (a delegation, a conversation opened, the session ended). Marked so, and kept apart from a
    task result, which only a reply read for a dispatched request gives (``ResultsGrounded``)."""
    return {"status": "done", "out": out, "own": True}


def brief(value: Any) -> Any:
    """What is kept of a request once it is dispatched: its fields, each long text replaced by its
    length and digest. The text itself is in the outstanding call, and nowhere once it is answered."""
    if isinstance(value, dict):
        return {k: brief(v) for k, v in value.items()}
    if isinstance(value, str) and len(value) > 256:
        return {"sha256": hashlib.sha256(value.encode()).hexdigest(), "chars": len(value)}
    return value


def most(op: Any, cfg: dict | None = None) -> int:
    """R9: the bytes one request may carry (``cfg``: the gateway's configuration)."""
    texts = bounds.result(cfg)
    return {"file": bounds.content(cfg), "task": texts, "message": texts}.get(op, bounds.prompt(cfg) // 2)


def answer_most(r: dict) -> int:
    """The bytes the answer to a dispatched request may have: what is reserved for it."""
    return L.reserved({**r, "status": "dispatched"})


def answer_of(r: dict, out: dict) -> dict:
    """The entry's fields once its dispatch is answered. An answer above its room is not kept: ``U``
    says so itself."""
    if bounds.size(out) > answer_most(r):
        return own(P.refused("result_too_large"))
    return {"status": "done", "out": out}


SETTLED_PROMPTS = 64  # R5: the settled prompts kept for the prompt list (``session_limits.settled_prompts``)


def settled_prompts() -> int:
    """R5's ``settled_prompts``: the deployment's ``session_limits`` value, at least 1, so that a
    prompt's settled status is always committed before the prompt is dropped."""
    given = (runtime.config().get("session_limits") or {}).get("settled_prompts", SETTLED_PROMPTS)
    return max(int(given), 1)


def kept_from(s: Any) -> int:
    """R5: the settling number of the oldest settled prompt kept: the last ``settled_prompts`` of
    them, and no more than half the bytes headroom holds, but always the last one."""
    last = sorted((p for p in s.prompts if p["status"] != "pending"), key=lambda p: -p["settled"])[:settled_prompts()]
    left = L.limits()["bytes_headroom"] // 2
    oldest = s.settled + 1
    for n, p in enumerate(last):
        left -= bounds.size(p)
        if n and left < 0:
            break
        oldest = p["settled"]
    return oldest


def prompt_fits(c: Any, m: Any) -> bool:
    """A question is taken when there is room for it (beyond what work may use; at the session's end
    beyond what questions may): until then it stays unread on its own channel, and is shown later."""
    lim, s = L.limits(), c.state
    free = lim["bytes"] - lim["bytes_headroom"] // (4 if s.ending else 2)
    return bounds.held(c.view) + L.outstanding(s.requests) + bounds.size(m.to_value()) + L.ENTRY <= free


def allowed_responders(s: Any) -> list[str]:
    """R7: ``A = Obs = {u₀} ∪ {u | (u, σ) ∈ Del, respond ∈ σ}``, from the commit's view."""
    return sorted({s.principal, *(d for d, scope in L.viewed_delegations(s) if "respond" in scope)})


def prompt_of(s: Any, pid: Any) -> dict | None:
    return next((p for p in s.prompts if prompt_id(p["iota"]) == pid), None)


def settle(s: Any, p: dict, status: str, **resolved: Any) -> None:
    """R3, R4: the prompt settles. No response gets anything from it: what one without a result sees
    of its question is an observation (``observation``)."""
    s.settled += 1
    p.update(status=status, settled=s.settled, **resolved)


def observation(prompts: list, r: dict) -> dict | None:
    """What a response with no result sees of its question, once it is settled: ``already_resolved``
    with the service's ``resolution``, or ``withdrawn``. Not a result: nothing was answered to the
    response (``ResultsGrounded``), and its entry stays as it is (I0)."""
    if r["op"] != "respond" or r["status"] == "done":
        return None
    p = next((p for p in prompts if prompt_id(p["iota"]) == r.get("prompt")), None)
    if p is None or p["status"] == "pending":
        return None
    if p["status"] == "withdrawn":
        return {"status": "withdrawn"}
    return {"status": "already_resolved", "resolution": {"answer": p["answer"], "by": p["by"]}}


def settled_for_release(prompts: list, r: dict) -> bool:
    """Nothing more will happen to the request: done, or a response to a settled question."""
    return r["status"] == "done" or observation(prompts, r) is not None


def running(s: Any) -> bool:
    """A request is still being carried out (a dispatched response to a withdrawn question is not:
    nobody will reply to it)."""
    return any(r["status"] in ("deriving", "ready", "dispatched") and not settled_for_release(s.prompts, r)
               for r in s.requests.values())


def answered(s: Any, seq: Any, prompt: dict, out: dict) -> None:
    """``reply μ = (κ, r)``: the result of the dispatched response the message names."""
    r = s.requests.get(str(seq))
    if r is not None and r["op"] == "respond" and r["status"] == "dispatched" and r["prompt"] == prompt_id(prompt["iota"]):
        r.update(status="done", out=out)


def told_on(c: Any, m: Any) -> dict | None:
    """The prompt whose ι the message names and came on (``+``/``-``: ``U``'s end of it)."""
    return next((p for p in c.state.prompts if p["iota"] == P.ref(c.via)), None) if P.names_channel(c.via, m) else None


def dispatchable(g: Any) -> str | None:
    """R2, R3: the first ``accepted`` response (lowest seq) to a pending prompt no response was
    written for yet, whose ι ``U`` holds."""
    s = g.state
    for k in sorted((k for k, r in s.requests.items() if r["op"] == "respond" and r["status"] == "accepted"), key=int):
        p = prompt_of(s, s.requests[k]["prompt"])
        if p is not None and p["status"] == "pending" and p.get("sent") is None and g.owns(P.ep(p["iota"])):
            return k
    return None


def whole(g: Any, iota: Any) -> bool:
    """ι's two ends are both here, with nothing unread on either (R4)."""
    e = P.ep(iota)
    ends = g.view.endpoints
    return e in ends and e.dual in ends and not len(ends[e]) and not len(ends[e.dual])


def withdrawable(g: Any) -> dict | None:
    return next((p for p in g.state.prompts if p["status"] == "pending" and whole(g, p["iota"])), None)


def droppable(g: Any) -> dict | None:
    """R5: a settled prompt no unreleased response names, outside the last ``settled_prompts``,
    whose ι ``U`` can close (both ends, nothing unread) or give back (its own end only)."""
    s, oldest = g.state, kept_from(g.state)
    for p in s.prompts:
        if p["status"] == "pending" or p["settled"] >= oldest:
            continue
        pid = prompt_id(p["iota"])
        if any(r["op"] == "respond" and r.get("prompt") == pid for r in s.requests.values()):
            continue
        e = P.ep(p["iota"])
        if whole(g, p["iota"]) or (g.owns(e) and e.dual not in g.view.endpoints):
            return p
    return None


def prompt_id(iota: P.Ref) -> str:
    """A prompt's external identity: the name of its channel ι, allocated once and never again,
    restores included (CEM G3), so no later prompt can take it."""
    (kind, parts), = iota["chan"].items()
    return ".".join([kind, *map(str, parts if isinstance(parts, list) else [parts])])


class SessionState(StdState):
    omit_defaults = (*StdState.omit_defaults, "effects")
    format: int = 3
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
    # SEL10 mirror (interaction-lifecycle.md R1–R7): {iota, question, status: pending|resolved|withdrawn,
    # allowed: whom U's own policy admits, fixed when the prompt was taken; responders, observers: the
    # question's own restrictions (None: none, and as responders); sent: the seq whose Respond is
    # written and not refused (R3); answer?, by?: as the service resolved it; settled?: its settling
    # number (R5)}
    prompts: list = []
    settled: int = 0  # prompts settled so far (R5: the last ``settled_prompts`` of them are kept)
    refused: int = 0
    descs: dict = {}  # the scoped services' descriptions (the Provider's), given to each Agent
    conversations: dict = {}  # id (the opening request's key) → {status: open|closing|closed, end}
    effects: list = []  # [{call_id, conversation, tool, req}]: reported uncertain, unresolved (external-effects.md X4)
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


REQUEST_EDGES = {"requests": [(ABSENT, "accepted"), (ABSENT, "done"),
                              ("done", ABSENT), ("accepted", ABSENT), ("dispatched", ABSENT)]}  # → ABSENT: a release
STARTS = ("task", "open")  # the requests that make an Agent
RELAYED = ("message", "stop", "close", "refresh", "resolve")  # calls to an open conversation's Agent
AFTER_END = ("respond",)  # the only requests admitted once ``end`` is (cleanup retries of ``end`` apart)
# ``file``: the session's own Workspace scope; ``write_…``: a file in parts (programs.md §10.1)
FILE_ACTIONS = ("read", "write", "list", "stat", "delete", "write_part", "write_end", "write_status", "write_cancel")
FILE_FIELDS = ("path", "encoding", "text", "data", "exclusive", "offset", "length", "upload", "size", "sha256")


def file_request(value: dict) -> dict | None:
    """A ``file`` request's call to the Workspace (``action`` and its fields), or None if malformed.
    The Workspace checks the path against the session's scope."""
    action = value.get("action")
    if action not in FILE_ACTIONS or not isinstance(value.get("path"), str):
        return None
    return {"op": action, **{k: value[k] for k in FILE_FIELDS if k in value}}


READS = ("read", "list")  # the file actions whose answer can be large


def room_to_read(g: Any) -> bool:
    lim, s = L.limits(), g.state
    return bounds.held(g.view) + L.outstanding(s.requests) + bounds.content() <= lim["bytes"] - lim["bytes_headroom"]


def file_due(g: Any) -> str | None:
    """The first ``file`` request, to dispatch or refuse now. A read waits while there is no room for
    its answer and another read is still to be answered; with none, it is refused (``quota``)."""
    s = g.state
    k = first(g, "accepted", "file")
    if k is None or s.requests[k]["file"]["op"] not in READS or room_to_read(g):
        return k
    waits = any(r["op"] == "file" and r["status"] == "dispatched" and r["file"]["op"] in READS for r in s.requests.values())
    return None if waits else k


EFFECTS_KEPT = 256  # unresolved effects listed per session (the oldest go first; the ledger keeps them all)
RESOLVE_FIELDS = ("call_id", "disposition", "evidence", "note")


def resolve_request(s: Any, value: dict) -> dict | None:
    """A ``resolve``'s fields for the Agent that holds the uncertainty, or None if malformed (the
    Agent bounds and checks them again)."""
    given = {k: value[k] for k in RESOLVE_FIELDS if value.get(k) is not None}
    ok = all(isinstance(v, str) and len(v) <= 1024 for v in given.values()) and "call_id" in given \
        and given.get("disposition") in ("happened", "not_happened")
    return given if ok else None


def note_uncertain(s: Any, r: dict, room: int, out: Any) -> None:
    """The effects an Agent's answer reports as uncertain, listed until resolved, also when the answer
    itself was too large to keep. ``room``: what was reserved for the answer to ``r``; the list takes
    what the answer left of it: a request is left out where it has none, and an effect that still has
    none (a standard Agent leaves enough) is in the answer and the ledger only."""
    left = room - bounds.size(r["out"])
    result = out.get("ok") if isinstance(out, dict) else None
    for u in (result.get("uncertain") or []) if isinstance(result, dict) else []:
        if isinstance(u, dict) and isinstance(u.get("call_id"), str) and all(e["call_id"] != u["call_id"] for e in s.effects):
            e = {"call_id": u["call_id"], "conversation": r.get("conversation"), "tool": u.get("tool"), "req": u.get("req")}
            e = e if bounds.size(e) <= left // 2 else {**e, "req": None}
            if bounds.size(e) <= left:
                left -= bounds.size(e)
                s.effects.append(e)
    s.effects = s.effects[-EFFECTS_KEPT:]


SETTINGS_MAX = 4096  # characters of a user's settings file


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
    ``accepted → deriving | ready → dispatched → done``, a response ``accepted → dispatched →
    done``, done only by the service's reply naming it (one never dispatched stays ``accepted``, one
    nobody replied to ``dispatched``, until its lane is released), and ``ready → done`` when
    the target refuses its initialization (``bad_target``). Prompts are a keyed machine by their
    channel ι, mirroring the service (interaction-lifecycle.md R1–R5): ``ABSENT → pending →
    resolved | withdrawn → ABSENT``. A task waits for ``R`` (its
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
                else L.release(s, u, value.get("lane"), value.get("below"), busy,
                               lambda r: settled_for_release(s.prompts, r)))
            if not taken:
                s.refused += 1
            return
        seq, lane, key = value.get("seq"), value.get("lane"), value.get("key")
        if u is None or (key is not None and not (isinstance(key, str) and P.is_key(key) and bounds.representable(key))) \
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
        asked = {k: v for k, v in value.items() if k != "assertion"}
        kept = bounds.representable(asked) and bounds.size(asked) <= most(op)
        if not (op == "end" and not s.ending) \
                and not L.room(s.requests, bounds.held(c.view), asked if kept else {"op": op, "action": "stat"}):
            s.refused += 1  # R9: nothing accepted is touched; the lane tells the number was refused
            L.mark(s.lanes[lane], seq, True)
            return
        L.mark(s.lanes[lane], seq, False)
        if not kept:  # none of it is kept: a value no commit can hold, or one too large
            s.requests[k] = {**entry, **own(P.refused("too_large" if bounds.representable(asked) else "bad_request"))}
            s.fresh.append(L.seq_mark(seq))
            return
        self.intake(s, k, value, u, entry, retry if cleanup else [])
        if settled_for_release(s.prompts, s.requests[k]):  # in this commit: not so in its view (R4)
            s.fresh.append(L.seq_mark(seq))

    @staticmethod
    def intake(s: Any, k: str, value: dict, u: str, entry: dict, retry: list) -> None:
        """The entry of an admitted request (I1), by what it asks."""
        op = value["op"]
        prompt = next((p for p in s.prompts if prompt_id(p["iota"]) == value.get("prompt")), None)
        if op == "resolve" and not isinstance(value.get("conversation"), str):  # named by its effect
            value = {**value, "conversation": next((e["conversation"] for e in s.effects
                                                    if e["call_id"] == value.get("call_id")), None)}
        conv = s.conversations.get(value.get("conversation")) if isinstance(value.get("conversation"), str) else None
        if retry:  # a refused cleanup asked again: only the refused ones, never an uncertain one
            for n in retry:
                s.closers[n].update(st="held")
            s.requests[k] = {**entry, "status": "accepted"}
        elif op == "task" and isinstance(value.get("text"), str):
            s.requests[k] = {**entry, "text": value["text"], "status": "accepted"}
        elif op == "open":
            s.requests[k] = {**entry, "status": "accepted"}
        elif op == "resolve" and resolve_request(s, value) is None:
            s.requests[k] = {**entry, **own(P.refused("bad_request"))}
        elif op == "resolve" and conv is None and value["conversation"] in {e["conversation"] for e in s.effects}:
            s.requests[k] = {**entry, **own(P.refused("closed"))}  # a one-shot task: its Agent has ended
        elif op in RELAYED and conv is None:
            s.requests[k] = {**entry, **own(P.refused("unknown_effect" if op == "resolve" else "unknown_conversation"))}
        elif op == "stop" and conv["status"] != "open":
            s.requests[k] = {**entry, **own(P.refused("already_stopped"))}
        elif op in RELAYED and conv["status"] != "open":
            s.requests[k] = {**entry, **own(P.refused("closed"))}
        elif op == "message" and not isinstance(value.get("text"), str):
            s.requests[k] = {**entry, **own(P.refused("bad_request"))}
        elif op in RELAYED:
            s.requests[k] = {**entry, "conversation": value["conversation"], "status": "accepted",
                             **({"text": value["text"]} if op == "message" else {}),
                             **({"resolve": resolve_request(s, value)} if op == "resolve" else {})}
        elif op == "file" and file_request(value) is not None:  # the principal's own (not delegable)
            s.requests[k] = {**entry, "file": file_request(value), "status": "accepted"}
        elif op == "end" and u == s.principal:
            s.ending = True
            s.requests[k] = {**entry, "status": "accepted"}
        elif op == "respond" and prompt is None:  # not in the record (e.g. dropped by a restore)
            s.requests[k] = {**entry, **own(P.refused("unknown_prompt"))}
        elif op == "respond" and u not in prompt["allowed"]:  # R7, U's own policy: not allowed to answer it
            s.requests[k] = {**entry, **own(P.refused("not_authorized"))}
        elif op == "respond" and not P.may_respond(prompt, u):
            # R7, the question's own restriction: a response must pass both (the service checks it again)
            s.requests[k] = {**entry, **own(P.refused("not_responder"))}
        elif op == "respond":  # R2, R3: accepted, whatever became of the question; written on ι by
            # ``dispatch_response`` if the question is pending, done only by the service's reply
            s.requests[k] = {**entry, "prompt": value["prompt"], "answer": value.get("answer"), "status": "accepted"}
        elif op == "delegate" and u == s.principal and isinstance(value.get("to"), str) \
                and not authz.allow(u, "delegate-to:" + value["to"]):  # e.g. outside u's tenants
            s.requests[k] = {**entry, **own(P.refused("denied"))}
        elif op == "delegate" and u == s.principal and isinstance(value.get("to"), str) \
                and isinstance(value.get("scope"), list) and value["scope"] \
                and all(q in DELEGABLE for q in value["scope"]):
            # I4: a delegation is added only by the admitted input whose decision it is; it
            # authorizes from the next commit on (R8)
            s.delegations.append([value["to"], sorted(set(value["scope"]))])
            s.fresh.append(L.delegation_mark(len(s.delegations) - 1))
            s.requests[k] = {**entry, **own(P.ok())}
        else:
            s.requests[k] = {**entry, **own(P.refused("bad_request"))}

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

    @handle(P.Prompt, when=lambda c, m: all(p["iota"] != P.ref(c.via) for p in c.state.prompts) and prompt_fits(c, m),
            moves={"prompts": [(ABSENT, "pending")]})
    def take_prompt(self, c: Any, m: P.Prompt) -> None:
        """R7: two separate restrictions, both recorded now. ``allowed``: U's own policy, the
        principal and the users holding a ``respond`` delegation in this commit's view (a later
        delegation does not widen it). ``responders``: the asker's restriction, carried by the
        prompt (None: none)."""
        only = {f: us if P.is_users(us) else [] for f, us in (("responders", m.responders), ("observers", m.observers))}
        c.state.prompts.append({"iota": P.ref(c.via), "question": m.question, "status": "pending",
                                "allowed": allowed_responders(c.state), **only, "sent": None,
                                "kind": m.kind, "about": m.about, "conversation": m.conversation})

    @handle(P.Resolved, moves={"prompts": [("pending", "resolved")], "requests": [("dispatched", "done")]},
            when=lambda c, m: told_on(c, m) is not None)
    def take_resolved(self, c: Any, m: P.Resolved) -> None:
        """R1, R3: the service's resolution, read on the ι it names: the prompt is resolved so, and
        the dispatched response it replies to is done with it. No other response is."""
        p = told_on(c, m)
        if p["status"] == "pending":
            settle(c.state, p, "resolved", answer=m.answer, by=m.by)
        answered(c.state, m.request, p, P.ok({"answer": m.answer, "by": m.by}))

    @handle(P.NotAdmitted, moves={"requests": [("dispatched", "done")]}, when=lambda c, m: told_on(c, m) is not None)
    def not_admitted(self, c: Any, m: P.NotAdmitted) -> None:
        """The service refused the dispatched response: that is its result, and the question, still
        pending, may be answered by another."""
        p = told_on(c, m)
        answered(c.state, m.request, p, P.refused(m.why))
        if p["sent"] == m.request:
            p["sent"] = None

    @handle(P.Resolved, when=lambda c, m: told_on(c, m) is None)
    def stray_resolved(self, c: Any, m: P.Resolved) -> None:
        """On no prompt's ι, or naming another than the one it came on: refused."""
        c.state.strays += 1

    @handle(P.NotAdmitted, when=lambda c, m: told_on(c, m) is None)
    def stray_not_admitted(self, c: Any, m: P.NotAdmitted) -> None:
        c.state.strays += 1

    @handle(P.Respond, when=lambda c, m: any(p["iota"] == P.ref(c.via.dual) for p in c.state.prompts))
    def own_response_back(self, c: Any, m: P.Respond) -> None:
        """R4: U's own ``Respond``, unread when the service gave its end of ι back: read, and
        nothing else (the service never read it, so it resolved nothing)."""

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
        r = c.state.requests[call["request"]]
        room = answer_most(r)
        r.update(answer_of(r, m.out))
        note_uncertain(c.state, r, room, m.out)

    @transition(moves={"requests": [("accepted", "dispatched")]}, when=lambda g: dispatchable(g) is not None)
    def dispatch_response(self, tx: Any) -> None:
        """R2, R3: the one ``Respond`` of the prompt, carrying the response's answer and responder."""
        key = dispatchable(tx)
        r = tx.state.requests[key]
        p = prompt_of(tx.state, r["prompt"])
        p["sent"] = int(key)
        r["status"] = "dispatched"
        tx.send(P.ep(p["iota"]), P.Respond(iota=p["iota"]["chan"], request=int(key), answer=r["answer"],
                                              principal=r["by"]))

    @transition(moves={"prompts": [("pending", "withdrawn")]}, when=lambda g: withdrawable(g) is not None)
    def withdraw_prompt(self, tx: Any) -> None:
        """R4: the asker is gone (the service returned its end of ι, nothing unread on it): the
        prompt is withdrawn. No response to it has a result; each observes the withdrawal."""
        settle(tx.state, withdrawable(tx), "withdrawn")

    @transition(moves={"prompts": [("resolved", ABSENT), ("withdrawn", ABSENT)]}, when=lambda g: droppable(g) is not None)
    def drop_prompt(self, tx: Any) -> None:
        """R5: the prompt goes, and ι with it: closed here, or U's end given back through ι so that
        the service closes it."""
        p = droppable(tx)
        tx.state.prompts.remove(p)
        e = P.ep(p["iota"])
        if e.dual in tx.view.endpoints:
            tx.close(e)
        else:
            tx.xfer(e, e)

    @transition(moves={"requests": [("accepted", "dispatched"), ("accepted", "done")]},
                when=lambda g: file_due(g) is not None)
    def file(self, tx: Any) -> None:
        """A file of the session's workspace scope: the call goes through the session's own scoped
        end, so the Workspace answers within the principal's scope only."""
        s = tx.state
        key = file_due(tx)
        r = s.requests[key]
        name = file_store(s)
        if name is None or not tx.owns(s.scoped[name]):
            r.update(own(P.refused("no_files")))
            return
        if r["file"]["op"] in READS and not room_to_read(tx):
            r.update(own(P.refused("quota")))  # R9: its answer has no room until something is released
            return
        r["status"] = "dispatched"
        Caller.send(tx, s.scoped[name], {**r["file"], "origin": s.session}, "file", request=key)
        r["file"] = brief(r["file"])  # kept: what was asked

    @handle(P.Reply, moves={"requests": [("dispatched", "done")]}, when=Caller.replies("file"))
    def file_answered(self, c: Any, m: P.Reply) -> None:
        call = Caller.take(c, m)
        r = c.state.requests[call["request"]]
        r.update(answer_of(r, m.out))

    @transition(moves={"requests": [("accepted", "deriving"), ("accepted", "ready")]},
                when=lambda g: g.owns(g.state.r) and first(g, "accepted", *STARTS) is not None)
    def derive(self, tx: Any) -> None:
        """Asks each scoped service for a new end of the same scope for the task's executor (SEL11
        W1: made by the service; the session keeps its own)."""
        key = first(tx, "accepted", *STARTS)
        r = tx.state.requests[key]
        held = [n for n, e in tx.state.scoped.items() if tx.owns(e)]
        r.update(status="ready" if not held else "deriving", ends={}, asked=len(held), todo=held)
        self.ask_derive(tx, key, r)

    @transition(when=lambda g: first_where(g.state.requests, lambda r: r.get("todo")) is not None)
    def derive_more(self, tx: Any) -> None:
        """The services one commit had no room to ask."""
        key = first_where(tx.state.requests, lambda r: r.get("todo"))
        self.ask_derive(tx, key, tx.state.requests[key])

    @staticmethod
    def ask_derive(tx: Any, key: str, r: dict) -> None:
        now = bounds.batch(bounds.held(tx.view), [L.ENTRY] * len(r["todo"])) if r["todo"] else 0
        for name in r["todo"][:now]:
            Caller.send(tx, tx.state.scoped[name], {"op": "derive"}, "derive", request=key, derive=name)
        r["todo"] = r["todo"][now:]
        if not r["todo"]:
            del r["todo"]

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
        Caller.send(tx, s.scoped[name], {"op": "read", "path": settings_path(s.target), "length": 4 * SETTINGS_MAX}, "settings", request=key)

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
            r.update(own(P.refused("bad_target")))  # the derived ends stay held, in r
            return
        r.pop("ends", None)
        f = tx.dup(tx.state.r)
        names: dict = {}

        def params(ends: Any) -> dict:
            names["conversation"] = conv = prompt_id(P.ref(ends.spawn.dual))
            named = self.agent_init(tx.state, conv, r["op"])
            return {**given, **{f: named[f] for f in ("home", "stream") if "home" in named}, "env": P.endpoint_env(P.ref(f)),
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
            r.update(own(P.ok({"conversation": conv})), conversation=conv)
            return
        r.update(status="dispatched", conversation=conv)
        Caller.send(tx, q_a, {"op": "task", "text": r["text"]}, "task", request=key)
        r["text"] = brief(r["text"])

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
            given["stream"] = stream.reference(s.session, conversation)  # the conversation's, not a secret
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
            r.update(own(P.refused("closed")))
            return
        if r["op"] == "close":
            conv["status"] = "closing"
        r["status"] = "dispatched"
        said = {"text": r["text"]} if r["op"] == "message" else {}
        if r["op"] == "resolve":  # who decides, and under what: the principal, or a delegation of the view
            said = {**r["resolve"], "by": r["by"], "under": "principal" if r["by"] == s.principal else "delegation"}
        Caller.send(tx, end, {"op": r["op"], **said}, "conv",
                    request=key)
        r.update({k: brief(r[k]) for k in ("text", "resolve") if k in r})

    @handle(P.Reply, moves={"requests": [("dispatched", "done")], "conversations": [("closing", "closed")]},
            when=Caller.replies("conv"))
    def conv_answered(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        r = s.requests[call["request"]]
        room = answer_most(r)
        r.update(answer_of(r, m.out))
        note_uncertain(s, r, room, m.out)
        if r["op"] == "resolve" and (P.outcome(m.out) == "ok" or m.out == P.refused("already_resolved")):
            s.effects = [e for e in s.effects if e["call_id"] != r["resolve"]["call_id"]]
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
                and not running(g.state)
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
                                               out=bounds.fit(m.out, 4 * bounds.SMALL, ran=True), retry=outcome == "refused")

    @transition(moves={"requests": [("accepted", "done")]},
                when=lambda g: first(g, "accepted", "end") is not None
                and all(v["status"] == "closed" for v in g.state.conversations.values())
                and not running(g.state)
                and all(c["st"] in SETTLED for c in g.state.closers.values()))
    def ended(self, tx: Any) -> None:
        """The session is ended either way; its answer says whether every cleanup was observed
        done. One refused or uncertain is ``cleanup_required``, with its answer: never ok alone."""
        left = {n: c["out"] for n, c in sorted(tx.state.closers.items()) if c["st"] != "settled"}
        tx.state.requests[first(tx, "accepted", "end")].update(
            own(P.ok({"cleanup_required": left} if left else {})))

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
