"""Model (SEL16): inference as a Tool (docs/spec/executors/model.md). The request and result are the inference contract
(``protocol``), the same for every backend. The executor selects its backend: its state names the
``target`` (driver and service or endpoint), the ``model`` and its ``options``; the Worker running it
connects (``targets``: its configuration's services, adapters and secrets; no fallback). One Model
Worker serves executors on different backends.

What changes what is sent or answered is committed state, fixed when the executor is made (F1): ``limits``,
``retry_s``, ``max_attempts``, ``budget``, ``fallback``, the management end ``manage``, and what the backend guarantees
of a call (``dedup_ttl_ms``, ``effect_deadline_ms``); never a Worker's configuration. **Attempts are counted in committed
state** (model.md §6): before each backend call the call's ``Try.attempts`` is committed, so an attempt a lost Worker
made counts too, and a call gets at most ``max_attempts``. A passing failure is retried within ``retry_s`` from the
committed ``Try.since``; a call waiting for its next attempt never holds up the others, and its next attempt is woken by
a ``std.wait`` that ``RETRY`` keeps (timing.md Pattern B). The ``budget`` is a limit on **confirmed usage**, not a cost
cap: ``spent`` counts only what recorded answers' ``usage`` said (the usage of an answer that was lost, cut or never
reported, or of a Worker that crashed mid-call, is not counted), and a spent ``budget`` refuses before anything is
sent. ``max_attempts`` bounds the uncounted attempts.

Control states (``step``; model.md §II.5), one responsibility each, its own on the library (``entelia_std.tool``):
``SERVE`` (each new call served once: an ``infer`` attempted once), ``RECOVER`` and ``ADOPT``; ``RETRY`` (each due
``Try`` attempted again, or given up at its bound; the retry Wait kept); ``ENDING`` (after ``Stop`` through ``manage``:
the waiting calls answered and every Wait given back, then every end given back); ``ENDED``. A waiting state rests
with no hint."""

from __future__ import annotations

import decimal
import logging
from decimal import Decimal
from typing import Any, Protocol

from entelia.errors import ActivationOver
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, State, TransitionContext, handle, state

from entelia_std import bounds, decimals, effects, runtime, timing
from entelia_std import protocol as P
from entelia_std.jcs import sha256
from entelia_std.keyed import Job
from entelia_std.record import Kept
from entelia_std.tool import ADOPT, ADOPTION, CLASSES, RECOVER, SERVE, NotSent, Rejected, ToolService, ToolState, stricter

from . import targets
from .protocol import PART_TYPES, input_parts, readable, request_error

log = logging.getLogger("entelia_model")

SETTLING = frozenset({"check_effect", "record_resolution", "unsettled"})    # still served after ``Stop`` (non-read classes)
PAUSE_MS = (1_000, 60_000)          # the pause before the next attempt grows with the time waited, within these
RETRY, ENDING, ENDED = "RETRY", "ENDING", "ENDED"     # Model's own control states (model.md §II.5)
RETRYING = "retry"                  # the duty a retry Wait is for: its ``id`` is ``retry:<n>``
MAX_ATTEMPTS = 16                   # the default most attempts of one call (model.md §9)
TRYING = 32                         # calls with an attempt counted, at most (``work`` holds no more)


class ModelBackend(Protocol):
    effect: str  # what a request sent again may do (``targets.Promise``)

    def __init__(self, cfg: dict[str, Any], conn: dict[str, Any]) -> None: ...  # as ``targets.resolve`` makes one
    def infer(self, model: str, request: dict) -> dict: ...
    # optional: the same result, its text given to ``on_delta`` as it is generated
    # def infer_stream(self, model: str, request: dict, on_delta: Callable[[str], None]) -> dict: ...
    # optional: what a creator copies into ``limits`` (never read by the executor)
    # def limits(self, model: str) -> dict: ...


def poster(stream: Any, attempt: int) -> Any:
    """A request's stream (``{ref, turn}``) as a poster of one attempt's deltas, each marked with ``attempt`` (when it
    started, Worker-clock ms), if this Worker is configured to stream (``stream_url`` and the ``stream_key`` secret);
    else None. Never a failure."""
    from entelia_std import credentials
    from entelia_std import stream as S
    cfg = runtime.config()
    if not isinstance(stream, dict) or S.session_of(stream.get("ref")) is None or not cfg.get("stream_url"):
        return None
    try:
        key = credentials.secret("stream_key", cfg)
    except Exception:  # noqa: BLE001 — the store unreachable: no stream, the inference is the same
        return None
    return S.Poster(cfg["stream_url"], key, stream["ref"], stream.get("turn"), attempt) if key else None


class Try(State):
    """An ``infer`` job in ``work`` with an attempt counted (model.md §II.4). ``next`` is null while an attempt is under
    way: one found so at an activation's start is an attempt a lost Worker left, which counts and may have landed.
    ``effect`` and ``dedup_ttl_ms`` are what the call was recorded under at its first attempt: every later attempt, a lost
    Worker's recovery and the class its ledger row and ``uncertain`` answer carry read them, never the executor's values
    now nor a Worker's configuration."""
    via: Endpoint
    key: int | str
    attempts: int                   # attempts counted so far, each committed before its backend call
    since: int                      # its first attempt (ms, Worker clock): the bound counts from here, on every Worker
    next: int | None = None         # the earliest time of its next attempt (ms); null while one is under way
    last: str = "unavailable"       # what a passed bound answers it: ``rate_limited`` after a 429, else ``unavailable``
    landed: bool = False            # an attempt may have taken effect (a non-read class): giving up is then ``uncertain``
    effect: str = "read"            # the class the call is recorded under, taken at its first attempt; never changes
    dedup_ttl_ms: int | None = None  # the backend's guarantee taken with it (``deduplicated``); never changes


class Spent(State):
    """The confirmed usage (model.md §6): what recorded answers' ``usage`` counted, input and output tokens, and those
    tokens priced at the budget's prices (a decimal text). Usage no recorded answer reported is not in it: this is not
    what the backend may bill."""
    tokens: int = 0
    priced: str = "0"


_COUNT = {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]}
LIMITS_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "context_tokens": _COUNT, "output_tokens": _COUNT,
    "input_parts": {"type": "array", "items": {"enum": list(PART_TYPES)}},
    "tools": {"type": "boolean"}, "streaming": {"type": "boolean"}}}
RETRY_S_SCHEMA = {"anyOf": [{"type": "integer", "minimum": 1, "maximum": 86_400}, {"type": "null"}]}
ATTEMPTS_SCHEMA = {"type": "integer", "minimum": 1, "maximum": 64}
DECIMAL = {"type": "string", "pattern": "^(0|[1-9][0-9]{0,17})([.][0-9]{1,12})?$"}
BUDGET_SCHEMA = {"anyOf": [{"type": "null"}, {"type": "object", "additionalProperties": False, "properties": {
    "tokens": {"type": "integer", "minimum": 1}, "priced": DECIMAL,
    "price": {"type": "object", "additionalProperties": False, "required": ["input", "output"],
              "properties": {"input": DECIMAL, "output": DECIMAL}}}}]}
MS_SCHEMA = {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]}


def is_decimal(v: Any) -> bool:
    return isinstance(v, str) and len(v) <= 32 and v.replace(".", "", 1).isdigit() and not v.startswith(".") \
        and not v.endswith(".") and (v == "0" or not v.startswith("0") or v.startswith("0."))


def budget_ok(b: Any) -> bool:
    """A ``Budget`` (model.md §4.2), a limit on confirmed usage: ``{tokens?, priced?, price?}``, ``priced`` only with its
    prices; or none."""
    if b is None:
        return True
    if not isinstance(b, dict) or not set(b) <= {"tokens", "priced", "price"}:
        return False
    price = b.get("price")
    return ("tokens" not in b or type(b["tokens"]) is int and b["tokens"] >= 1) \
        and ("priced" not in b or is_decimal(b["priced"]) and price is not None) \
        and (price is None or isinstance(price, dict) and set(price) == {"input", "output"} and all(map(is_decimal, price.values())))


class ModelState(ToolState):
    omit_defaults = (*ToolState.omit_defaults, "step", "trying", "stopping", "spent")
    format: int = 8
    step: str = SERVE  # the control state: SERVE, RECOVER, ADOPT, RETRY, ENDING, ENDED
    target: dict = {"driver": "scripted"}  # which backend: driver, and service or endpoint (targets)
    model: str = "echo"  # the model, by its backend's name for it
    options: dict = {}  # maxTokens, temperature (a backend without one refuses it)
    effect: str = "read"  # what a request sent again may do (``Model.serve_call``); a creator may ask for a stricter class
    limits: dict = {}  # context_tokens, output_tokens, input_parts, tools, streaming: as the creator gave them
    retry_s: int | None = 600  # the bound on retrying passing failures, from a call's first attempt; null: retrying off
    max_attempts: int = MAX_ATTEMPTS  # the most attempts of one call, lost Workers' included
    budget: dict | None = None  # the executor's limit on confirmed usage: ``{tokens?, priced?, price?}``; not a cost cap
    spent: Spent = Spent()  # the confirmed usage: what recorded answers' ``usage`` counted; only grows
    fallback: bool = False  # whether the provider's own fallback may be asked for
    manage: Endpoint | None = None  # the management end: ``describe`` and ``Stop`` only; never lent
    dedup_ttl_ms: int | None = None  # how long the backend knows an idempotency key (``deduplicated``): the creator's,
    #                                  or the driver's promise taken with the class at a call's first serving
    effect_deadline_ms: int | None = None  # after it the backend guarantees a call can land no more, if the creator says so
    stopping: bool = False  # ``Stop`` came through ``manage`` (M8a)
    trying: list[Try] = []  # one per ``infer`` job in ``work`` with an attempt counted


class Model(ToolService[ModelState]):
    """Inference (SEL16). What a repeated request does, only the driver knows: it says so
    (``targets.Promise``), and nothing is assumed of one that does not.

    The executor keeps the strictest class it has had: its creator's, or any its driver promised before a call.
    So what was promised when a call was made holds for it, on every Worker and with every later driver."""

    type = "std.model"
    control_field = "step"
    effect = "nonrepeatable"  # of the type: the most any driver may need; an executor's own is in its state
    OPS = frozenset({"infer"})
    INIT = ("target", "model", "options", "effect", "limits", "retry_s", "max_attempts", "budget", "fallback", "manage",
            "dedup_ttl_ms", "effect_deadline_ms")
    HISTORY = (*ToolService.HISTORY, "manage")      # the management end never keeps its channel open: it leaves with it
    PARAM_SCHEMAS = {"effect": {"type": "string", "enum": list(CLASSES)}, "limits": LIMITS_SCHEMA, "retry_s": RETRY_S_SCHEMA,
                     "max_attempts": ATTEMPTS_SCHEMA, "budget": BUDGET_SCHEMA, "dedup_ttl_ms": MS_SCHEMA,
                     "effect_deadline_ms": MS_SCHEMA}
    PARAMS = {"model": {"type": "string", "maxLength": 64}, "target": targets.TARGET_SCHEMA,
              "options": {"type": "object", "additionalProperties": False,
                          "properties": {"maxTokens": {"type": "integer", "minimum": 1, "maximum": 200000},
                                         "temperature": decimals.SCHEMA}},
              "limits": LIMITS_SCHEMA, "retry_s": RETRY_S_SCHEMA, "max_attempts": ATTEMPTS_SCHEMA, "budget": BUDGET_SCHEMA,
              "fallback": {"type": "boolean"}}
    FIXED = ("target", "model", "options", "limits", "retry_s", "max_attempts", "budget", "fallback", "effect_deadline_ms")
    retain_results = False

    def check_worker(self, worker: runtime.StdWorker) -> None:
        if any(promise.effect != "read" for promise in targets.promises(worker.cfg)):
            super().check_worker(worker)

    def check(self, before: ModelState | None, after: ModelState) -> bool:
        if not (super().check(before, after) and after.effect in CLASSES and len(after.trying) <= TRYING
                and type(after.max_attempts) is int and 1 <= after.max_attempts <= 64
                and (after.retry_s is None or type(after.retry_s) is int and 1 <= after.retry_s <= 86_400)
                and budget_ok(after.budget) and type(after.spent.tokens) is int and after.spent.tokens >= 0
                and is_decimal(after.spent.priced)
                and all(1 <= t.attempts <= after.max_attempts and t.effect in CLASSES and t.effect != "nonrepeatable"
                        for t in after.trying)
                and all(any((j.via, j.key) == (t.via, t.key) for j in after.work) for t in after.trying)):
            return False
        return before is None or stricter(before.effect, after.effect) == after.effect \
            and all(getattr(before, f) == getattr(after, f) for f in self.FIXED) \
            and after.spent.tokens >= before.spent.tokens and Decimal(after.spent.priced) >= Decimal(before.spent.priced) \
            and after.manage in (before.manage, None) and before.dedup_ttl_ms in (None, after.dedup_ttl_ms) \
            and (not before.stopping or after.stopping) and (after.stopping or after.step not in (ENDING, ENDED)) \
            and all((t.since, t.effect, t.dedup_ttl_ms) == (b.since, b.effect, b.dedup_ttl_ms)
                    for t in after.trying for b in before.trying if (t.via, t.key) == (b.via, b.key))

    def class_of(self, s: ModelState) -> str:
        return s.effect

    def dedup_ttl_ms(self, s: ModelState) -> int | None:
        return s.dedup_ttl_ms

    def effect_deadline_ms(self, s: ModelState) -> int | None:
        return s.effect_deadline_ms

    def target(self, s: ModelState, job: Job) -> dict:
        return {"target": s.target, "model": s.model}

    def identified(self, req: dict) -> dict:
        return {k: v for k, v in req.items() if k != "stream"}  # where its text is shown as it comes

    def shown(self, req: dict) -> dict:
        return {"op": req["op"]}  # a conversation is not kept a second time

    def reachable(self, s: ModelState, job: Job) -> None:
        targets.resolve(s.target, runtime.config())  # Unresolvable: no intent, no answer

    def closed(self, s: ModelState, ends: set) -> None:
        super().closed(s, ends)
        s.trying = [t for t in s.trying if t.via not in ends]
        if s.manage in ends:
            s.manage = None

    # ---- describe (§4.2) ------------------------------------------------------------------------------------

    @staticmethod
    def limits_of(s: ModelState) -> dict:
        lim = s.limits
        return {"context_tokens": lim.get("context_tokens"), "output_tokens": lim.get("output_tokens"),
                "input_parts": input_parts(lim), "tools": lim.get("tools", True), "streaming": lim.get("streaming", True)}

    def revision(self, s: ModelState, op: str) -> str:
        """Changes exactly when the model, a limit, the options or the class does (README §6)."""
        return "sha256:" + sha256({"op": op, "model": s.model, "limits": self.limits_of(s), "options": s.options,
                                   "class": s.effect})

    def described(self, s: ModelState) -> dict:
        base = super().described(s)
        base["effects"]["repeat_safe"] = ["infer"] if s.effect == "read" else []   # a second charge excluded (§6)
        return {"model": s.model, **self.limits_of(s), "options": s.options, "retry_s": s.retry_s,
                "max_attempts": s.max_attempts, "budget": s.budget, "spent": {"tokens": s.spent.tokens, "priced": s.spent.priced},
                "fallback": s.fallback, **base, "timed": {"retry_s": s.retry_s, "adopt_ms": s.adopt_ms}}

    # ---- what arrives (§II.4) -------------------------------------------------------------------------------

    def asked(self, ctx: HandlerContext[ModelState], job: Job) -> None:
        """M1–M5, M11–M13, after the envelope (H1–H7)."""
        s, op = ctx.state, job.req["op"]
        if op == "reconcile":                                                             # M5: not offered (§4.3)
            return self.answer_later(ctx, job, P.refused("unknown_op"))
        if s.manage is not None and job.via == s.manage and op != "describe":            # M11
            return self.answer_later(ctx, job, P.refused("not_permitted"))
        if s.stopping:
            k = self.entry(s, job)
            if k is not None and k.job == job or op in SETTLING and s.effect != "read":     # M12
                return super().asked(ctx, job)
            return self.answer_later(ctx, job, P.refused("ending"))                       # M13
        if op == "infer" and (why := request_error(job.req, s.retry_s, s.limits)):          # M2
            return self.answer_later(ctx, job, P.refused(why))
        super().asked(ctx, job)                                                           # M1, M3, M4

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[ModelState], m: P.Stop) -> None:
        s = ctx.state
        if s.manage is not None and ctx.via == s.manage and not s.stopping:               # M8a
            s.stopping = True
        else:                                                                             # M8: read, no effect
            s.strays += 1

    # ---- pure lookups ---------------------------------------------------------------------------------------

    def next_call(self, s: ModelState) -> Job | None:
        """``SERVE`` serves the oldest call with no ``Try``: one with an attempt counted is ``RETRY``'s, and holds up
        nobody."""
        return next((j for j in s.work if self.try_of(s, j) is None), None)

    @staticmethod
    def try_of(s: ModelState, job: Job) -> Try | None:
        return next((t for t in s.trying if (t.via, t.key) == (job.via, job.key)), None)

    @staticmethod
    def job_of(s: ModelState, t: Try) -> Job:
        return next(j for j in s.work if (j.via, j.key) == (t.via, t.key))

    def due(self, ctx: TransitionContext[ModelState], t: Try, now: int) -> bool:
        """A ``Try`` to look at now: its next attempt has come, a lost Worker left one under way, or its caller is gone."""
        return t.next is None or t.next <= now or not self.there(ctx, t.via)

    def retry_plan(self, ctx: TransitionContext[ModelState], now: int) -> timing.Plan:
        """The retry Wait to spawn and those to give back: ``wait_plan`` over every ``Try.next``, none while ``stopping``."""
        s = ctx.state
        return self.wait_plan(ctx, RETRYING, [] if s.stopping else [t.next for t in s.trying], now)

    def bound_ms(self, s: ModelState, job: Job) -> int:
        """The retry bound of this call: ``min(retry_s, wait_s)``, as the request recorded it; none with retrying off."""
        return 0 if s.retry_s is None else 1000 * min(s.retry_s, job.req.get("wait_s", s.retry_s))

    @staticmethod
    def exhausted(s: ModelState) -> bool:
        """The ``budget`` is spent: the confirmed usage has reached it (model.md §6). Usage no recorded answer reported
        is not counted, so this bounds confirmed usage, never the bill."""
        b = s.budget
        return b is not None and ("tokens" in b and s.spent.tokens >= b["tokens"]
                                  or "priced" in b and Decimal(s.spent.priced) >= Decimal(b["priced"]))

    # ---- its own states on the library (tool.md §II.12 items 1–3): SERVE, RECOVER, ADOPT ------------------------

    @state(SERVE)
    def serving(self, ctx: TransitionContext[ModelState]):
        """Serve each new call in ``work`` once, one commit per call (tool.md §II.3.1); an ``infer`` gets one attempt.
        Waits for: calls, answers owed, a Wait's ``woke``. Sends: each call's reply; a resolver end with its ``ok``.
        Next: ``RECOVER`` when a lost activation left an intent; what ``select`` names; else rests, no hint. Never spawns."""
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

    def select(self, ctx: TransitionContext[ModelState]) -> str | None:
        """``SERVE`` (d), a pure lookup, in order: a ``Try`` due, or the retry Wait to change → ``RETRY`` (not while
        ``stopping``); ``stopping`` with only calls with a ``Try`` left → ``ENDING``; the adoption due → ``ADOPT``."""
        s, now = ctx.state, timing.clock()
        if not s.stopping and (any(self.due(ctx, t, now) for t in s.trying) or self.retry_plan(ctx, now) != timing.NOTHING):
            return RETRY
        if s.stopping and len(s.work) == len(s.trying):
            return ENDING
        return ADOPT if self.adopt_wanted(ctx) else None

    @state(RECOVER)
    def recovering(self, ctx: TransitionContext[ModelState]):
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
    def adopting(self, ctx: TransitionContext[ModelState]):
        """Adopt the operator's ledger resolutions for orphans, and keep the Wait for the next look (timing.md
        Pattern B). Waits for: ``adopt_next``. Sends: nothing to a caller; spawns a ``std.wait``, or gives a tracked
        one's end back. Next: ``SERVE``."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        if self.adopt_due(ctx, now):        # an unusable ledger: NotHere, nothing committed; another activation looks
            self.adopt_found(ctx)
            s.adopt_next = now + s.adopt_ms
        self.keep_wait(ctx, ADOPTION, *self.adopt_plan(ctx, now), now)
        ctx.enter(SERVE)

    @state(RETRY)
    def retrying_(self, ctx: TransitionContext[ModelState]) -> None:
        """Attempt again each due ``Try``, or give it up at its bound; then keep the retry Wait for the earliest
        ``Try.next`` (timing.md Pattern B). Waits for: ``Try.next``. Sends: the reply of each job answered or given up;
        spawns a ``std.wait``, or gives a tracked one's end back. Next: ``SERVE``."""
        s = ctx.state
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        self.count_lost(s)
        now = timing.clock()
        for t in sorted((t for t in s.trying if self.due(ctx, t, now)), key=lambda t: t.since):
            if s.stopping:                  # (a) the waiting calls are ``ENDING``'s
                break
            job = self.job_of(s, t)
            if not self.there(ctx, job.via) or now - t.since >= self.bound_ms(s, job) or t.attempts >= s.max_attempts:
                self.give_up(ctx, job, t)                           # (b) nobody waits, the bound passed, or no attempt left
            elif self.exhausted(s):
                self.give_up(ctx, job, t, "budget_exhausted")       # (c) ``uncertain`` instead if one may have landed
            else:                                                   # (d)
                self.reachable(s, job)      # a Worker that cannot reach the backend counts no attempt
                t.attempts, t.next = t.attempts + 1, None
                ctx.commit()                # (1) the attempt counts from here, on every Worker
                self.try_once(ctx, job, t)
            ctx.commit()                    # (2) answered, given up, or its next attempt
        now = timing.clock()
        self.keep_wait(ctx, RETRYING, *self.retry_plan(ctx, now), now)
        ctx.enter(SERVE)

    @state(ENDING)
    def ending(self, ctx: TransitionContext[ModelState]) -> None:
        """After ``Stop`` through ``manage``: answer the calls waiting between attempts and give back every Wait, then
        give every end back (§II.5). Waits for: nothing owed. Sends: ``refused(ending)`` (``uncertain`` where an attempt
        may have landed); every Wait's end and every end given back. Next: ``SERVE`` (something to serve), ``ENDED``."""
        s = ctx.state
        if s.answers or any(self.try_of(s, j) is None for j in s.work) or self.lost_intents(s):
            return ctx.enter(SERVE)                                 # (a)
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        if s.trying or s.waits:                                     # (b)
            self.count_lost(s)
            for t in list(s.trying):
                self.give_up(ctx, self.job_of(s, t), t, "ending")
            self.keep_wait(ctx, None, None, list(s.waits), None, timing.clock())
            ctx.commit()
        for e in list(ctx.view.endpoints):                          # (c) calling, resolver and ``manage``
            if not ctx.owns(e):             # closed with its other end just before
                continue
            if not ctx.owns(e.dual):
                ctx.transfer(e, via=e)
            elif e.sign == "+":             # a channel whose other end came back: closed
                ctx.close(e)
                self.closed(s, {e, e.dual})
        ctx.enter(ENDED)

    @state(ENDED)
    def ended(self, ctx: TransitionContext[ModelState]) -> None:
        """Terminate in the first commit of an activation with no end in view (§II.5); else rest."""
        if not ctx.view.endpoints:
            ctx.terminate()

    # ---- the steps the states take --------------------------------------------------------------------------

    def keep_wait(self, ctx: TransitionContext[ModelState], duty: str | None, until: int | None, back: list, earlier,
                  now: int) -> None:
        """What a ``wait_plan`` said, done by the state that owns the duty: each Wait given back (its end over itself;
        one already back with its ``woke`` is only dropped), and the new one spawned and tracked."""
        s = ctx.state
        for w in back:
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            self.untrack(s, w)
        if until is not None and duty is not None:
            wid = self.next_wait_id(s, duty)
            self.track(s, wid, ctx.spawn("std.wait", {"until_ms": until, "id": wid}), until, now)
        if earlier is not None:             # B3: the newest tracked Wait moved to an earlier due, no new Wait
            self.retime(ctx, *earlier)

    def count_lost(self, s: ModelState) -> None:
        """A ``Try`` with no ``next`` at an activation's start is an attempt a lost Worker left: it is counted already,
        and may have landed (a non-read class)."""
        for t in s.trying:
            if t.next is None and t.effect != "read":
                t.landed = True

    def serve_call(self, ctx: TransitionContext[ModelState], job: Job) -> None:
        """``SERVE``, one call: an ``infer`` gets its ``Try`` committed, then one attempt (§II.5 steps 1–6)."""
        s = ctx.state
        if job.req["op"] != "infer":
            return super().serve_call(ctx, job)
        if self.repeated(ctx, job):                                 # 1
            return
        promise = targets.promise(s.target, runtime.config())       # 2: the class the call is recorded under
        s.effect = stricter(s.effect, promise.effect)
        if s.effect == "deduplicated" and s.dedup_ttl_ms is None:
            s.dedup_ttl_ms = promise.dedup_ttl_ms
        if self.exhausted(s):                                       # 3: nothing sent
            k = Kept(job)
            s.record.append(k)
            return self.settle(ctx, k, P.refused("budget_exhausted"))
        if s.effect == "nonrepeatable":
            return super().serve_call(ctx, job)                     # 4: an intent, then one attempt (tool.md §II.5)
        if self.over_bound(s, job):
            return self.reply(ctx, job, P.refused("unresolved_effects"))
        self.reachable(s, job)              # 5: a Worker that cannot reach the backend commits nothing
        t = Try(job.via, job.key, attempts=1, since=timing.clock(), effect=s.effect, dedup_ttl_ms=s.dedup_ttl_ms)
        s.work.append(job)
        s.trying.append(t)
        ctx.commit()                        # (1) the attempt counts from here, on every Worker
        self.try_once(ctx, job, t)          # 6: no second attempt here, and no spawn

    def try_once(self, ctx: TransitionContext[ModelState], job: Job, t: Try) -> None:
        """One attempt of a repeatable class, its ``Try`` committed with ``attempts`` counted. An answer is settled and
        the job and its ``Try`` leave; a passing failure sets ``next`` (``last``, ``landed``), or is answered at once as a
        passed bound would be when retrying is off or no attempt is left."""
        s = ctx.state
        k = Kept(job)
        s.record.append(k)
        out = self.attempt(ctx, k, t)
        if isinstance(out, tuple):
            s.record.remove(k)
            t.last, t.landed = out[0], t.landed or out[1]
            if s.retry_s is None or t.attempts >= s.max_attempts:
                return self.give_up(ctx, job, t)
            now = timing.clock()
            t.next = now + (PAUSE_MS[0] if t.attempts == 1 else min(max(now - t.since, PAUSE_MS[0]), PAUSE_MS[1]))
            return
        s.work.remove(job)
        s.trying.remove(t)
        if out is None or P.outcome(out) == "uncertain":
            ctx.commit()                    # ``uncertain`` is said only of an intent already committed
            self.recover(ctx, k, t) if out is None else self.settle(ctx, k, out, t)
        else:
            self.settle(ctx, k, out, t)

    def attempt(self, ctx: TransitionContext[ModelState], k: Kept, t: Try) -> dict | tuple | None:
        """One attempt, mapped as §II.5.1 says: an answer; ``(last, landed)`` for a passing failure; ``None`` where the
        ledger allows no further attempt (an expired idempotency key). Interpreted against the call's recorded class
        (``t.effect``), never the executor's now."""
        s, job = ctx.state, k.job
        if t.effect == "read":
            try:
                return self.invoke(s, job)
            except (ActivationOver, runtime.NotHere):
                raise
            except NotSent:
                return ("unavailable", False)
            except Rejected as e:
                return ("rate_limited", False) if e.kind == "rate_limited" else P.refused(e.kind)
            except Exception as e:
                if self.lost(e):
                    return ("unavailable", False)
                log.warning("unreadable answer (%s): %s: %s", s.model, type(e).__name__, str(e)[:300])
                return P.refused("bad_response")
        call = self.ledger_call(s, k, t)
        k.call_id = call.call_id
        if not self.reserve(s, call):
            return None
        commit = list(runtime.current_commit())
        try:
            return call.run(lambda: self.invoke(s, job), commit)
        except (ActivationOver, runtime.NotHere):
            raise
        except NotSent:
            call.told("done", commit)
            return ("unavailable", False)
        except Rejected as e:
            call.told("done", commit)
            return ("rate_limited", False) if e.kind == "rate_limited" else P.refused(e.kind)
        except Exception as e:
            if self.lost(e):
                return ("unavailable", True)
            log.warning("unreadable answer (%s): %s: %s", s.model, type(e).__name__, str(e)[:300])
            call.told("uncertain", commit)
            return P.uncertain(k.call_id)

    @staticmethod
    def lost(e: Exception) -> bool:
        """Sent, then no answer, and it may pass: ``Lost``, or a transport failure of a driver that does not say."""
        return isinstance(e, targets.Lost) or not isinstance(e, targets.Unknown) and runtime.transient(e)

    def give_up(self, ctx: TransitionContext[ModelState], job: Job, t: Try, why: str | None = None) -> None:
        """Answers a call with a ``Try`` without another attempt: ``refused(why or t.last)`` where no attempt may have
        landed, else ``uncertain`` with its call's name, after an intent committed."""
        s = ctx.state
        s.work.remove(job)
        s.trying.remove(t)
        k = Kept(job)
        s.record.append(k)
        if not t.landed:
            return self.settle(ctx, k, P.refused(why or t.last), t)
        call = self.ledger_call(s, k, t)
        k.call_id = call.call_id
        ctx.commit()
        call.told("uncertain", list(runtime.current_commit()))
        self.settle(ctx, k, P.uncertain(k.call_id), t)

    def ledger_call(self, s: ModelState, k: Kept, t: Try | None = None):
        """The ledger's record of a call; one with a ``Try`` under the class and the backend's guarantee recorded at
        its first attempt, never the executor's values now (model.md §II.4)."""
        call = super().ledger_call(s, k)
        if t is not None:
            call.class_ = t.effect
            call.limits = {n: v for n, v in {**call.limits, "dedup_ttl_ms": t.dedup_ttl_ms}.items() if v is not None}
        return call

    def recover(self, ctx: TransitionContext[ModelState], k: Kept, t: Try | None = None) -> None:
        """An intent this activation did not make (tool.md §II.3.1): ``uncertain``; a call with a ``Try`` under its
        recorded class."""
        if t is None:
            return super().recover(ctx, k)
        with effects.reported():
            self.ledger_call(ctx.state, k, t).unsettled(list(runtime.current_commit()))
        self.settle(ctx, k, P.uncertain(k.call_id), t)

    def settle(self, ctx: TransitionContext[ModelState], k: Kept, out: dict, t: Try | None = None) -> None:
        """The answer recorded is the answer sent; an ``infer`` answer's ``usage`` grows ``spent`` in the same commit. A
        call with a ``Try`` is fitted by its recorded class (an answer too large is cut only if it may have run)."""
        if k.job.req["op"] == "infer" and P.outcome(out) == "ok":
            self.spend(ctx.state, out["ok"].get("usage") if isinstance(out["ok"], dict) else None)
        if t is not None:
            out = bounds.fit(out, self.answer_room(k.job.req), ran=t.effect != "read")
        super().settle(ctx, k, out)

    @staticmethod
    def spend(s: ModelState, usage: Any) -> None:
        """``spent`` grown by one recorded answer's ``usage``: its input and output tokens, and those priced at the
        budget's prices. An answer that reported nothing adds nothing."""
        if not isinstance(usage, dict):
            return
        given, made = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
        price = (s.budget or {}).get("price")
        priced = s.spent.priced
        if price:
            with decimal.localcontext() as c:
                c.prec = 60
                total = Decimal(priced) + (Decimal(price["input"]) * given + Decimal(price["output"]) * made) / 1_000_000
                priced = format(total.normalize(), "f") if total else "0"
        s.spent = Spent(tokens=s.spent.tokens + given + made, priced=priced)

    def invoke(self, s: ModelState, job: Job) -> dict:
        """The inference: ``ok`` with a result of the contract, or one of the backend's failures (§II.5.1) raised. A
        streamed attempt's events carry its mark; one that does not become an ``ok`` ends ``abandoned``."""
        req = job.req
        backend: ModelBackend = targets.resolve(s.target, runtime.config())
        body = {"system": req.get("system", ""), "messages": req["messages"], "tools": req.get("tools", []),
                "options": s.options, "fallback": s.fallback}
        stream = getattr(backend, "infer_stream", None)  # optional (``ModelBackend``)
        live = poster(req.get("stream"), timing.clock()) if stream is not None else None
        answered = False
        try:
            out = stream(s.model, body, live.delta) if stream is not None and live else backend.infer(s.model, body)
            try:
                got = P.ok(readable(out))
            except ValueError as e:
                raise targets.Unreadable(f"not a result of the contract: {e}") from None
            answered = True
            return got
        finally:
            if live:
                live.end(abandoned=not answered)
