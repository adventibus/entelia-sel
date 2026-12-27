"""Model (SEL16): inference as a Tool (docs/spec/executors/model.md). The request and result are the inference contract
(``protocol``), the same for every backend. The executor selects its backend: its state names the
``target`` (driver and service or endpoint), the ``model`` and its ``options``; the Worker running it
connects (``targets``: its configuration's services, adapters and secrets; no fallback). One Model
Worker serves executors on different backends.

What changes what is sent or answered is committed state, fixed when the executor is made (F1): ``limits``,
``retry_s``, ``fallback``, the management end ``manage``, and what the backend guarantees of a call
(``dedup_ttl_ms``, ``effect_deadline_ms``); never a Worker's configuration. A passing failure is retried within
``retry_s`` from the committed ``Retry.since``, and a call waiting for its next attempt never holds up the others.

Control states (``step``; model.md §II.5), one responsibility each, its own on the library (``entelia_std.tool``):
``SERVE`` (each call attempted once), ``RECOVER`` and ``ADOPT``; ``RETRY`` (each due ``Retry`` attempted again, or given up at its bound); ``ENDING``
(after ``Stop`` through ``manage``: the waiting calls refused, then every end given back); ``ENDED``."""

from __future__ import annotations

import logging
import time
from typing import Any, Protocol

from entelia.errors import ActivationOver
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, RetryLater, State, TransitionContext, handle, state

from entelia_std import decimals, runtime, timing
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
TICK_MS = 5_000     # TODO(model.md change 2): the longest rest while a Retry waits, until RETRY keeps a Wait for it


def now_ms() -> int:
    """The Worker's clock, in ms: when a passing failure was seen (a backend fact, like the ledger's ``at``)."""
    return int(time.time() * 1000)


class ModelBackend(Protocol):
    effect: str  # what a request sent again may do (``targets.Promise``)

    def __init__(self, cfg: dict[str, Any], conn: dict[str, Any]) -> None: ...  # as ``targets.resolve`` makes one
    def infer(self, model: str, request: dict) -> dict: ...
    # optional: the same result, its text given to ``on_delta`` as it is generated
    # def infer_stream(self, model: str, request: dict, on_delta: Callable[[str], None]) -> dict: ...
    # optional: what a creator copies into ``limits`` (never read by the executor)
    # def limits(self, model: str) -> dict: ...


def poster(stream: Any) -> Any:
    """A request's stream (``{ref, turn}``) as a poster of deltas, if this Worker is configured to
    stream (``stream_url`` and the ``stream_key`` secret); else None. Never a failure."""
    from entelia_std import credentials
    from entelia_std import stream as S
    cfg = runtime.config()
    if not isinstance(stream, dict) or S.session_of(stream.get("ref")) is None or not cfg.get("stream_url"):
        return None
    try:
        key = credentials.secret("stream_key", cfg)
    except Exception:  # noqa: BLE001 — the store unreachable: no stream, the inference is the same
        return None
    return S.Poster(cfg["stream_url"], key, stream["ref"], stream.get("turn")) if key else None


class Retry(State):
    """A call waiting out a passing failure (model.md §II.3)."""
    via: Endpoint
    key: int | str
    since: int                      # its first passing failure (ms): the bound counts from here, on every Worker
    next: int                       # the earliest time of its next attempt (ms)
    last: str = "unavailable"       # what a passed bound answers it: ``rate_limited`` after a 429, else ``unavailable``
    landed: bool = False            # an attempt may have taken effect (a non-read class, lost after sending): then ``uncertain``


_COUNT = {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]}
LIMITS_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "context_tokens": _COUNT, "output_tokens": _COUNT,
    "input_parts": {"type": "array", "items": {"enum": list(PART_TYPES)}},
    "tools": {"type": "boolean"}, "streaming": {"type": "boolean"}}}
RETRY_S_SCHEMA = {"type": "integer", "minimum": 1, "maximum": 86_400}
MS_SCHEMA = {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]}


class ModelState(ToolState):
    omit_defaults = (*ToolState.omit_defaults, "step", "retrying", "stopping")
    format: int = 6
    step: str = SERVE  # the control state: SERVE, RECOVER, ADOPT, RETRY, ENDING, ENDED
    target: dict = {"driver": "scripted"}  # which backend: driver, and service or endpoint (targets)
    model: str = "echo"  # the model, by its backend's name for it
    options: dict = {}  # maxTokens, temperature (a backend without one refuses it)
    effect: str = "read"  # what a request sent again may do (``Model.serve_call``); a creator may ask for a stricter class
    limits: dict = {}  # context_tokens, output_tokens, input_parts, tools, streaming: as the creator gave them
    retry_s: int = 600  # the bound on retrying passing failures, from a call's first one
    fallback: bool = False  # whether the provider's own fallback may be asked for
    manage: Endpoint | None = None  # the management end: ``describe`` and ``Stop`` only; never lent
    dedup_ttl_ms: int | None = None  # how long the backend knows an idempotency key (``deduplicated``): the creator's,
    #                                  or the driver's promise taken with the class at a call's first serving
    effect_deadline_ms: int | None = None  # after it the backend guarantees a call can land no more, if the creator says so
    stopping: bool = False  # ``Stop`` came through ``manage`` (M8a)
    retrying: list[Retry] = []  # one per call in ``work`` that waits out a passing failure


class Model(ToolService[ModelState]):
    """Inference (SEL16). What a repeated request does, only the driver knows: it says so
    (``targets.Promise``), and nothing is assumed of one that does not.

    The executor keeps the strictest class it has had: its creator's, or any its driver promised before a call.
    So what was promised when a call was made holds for it, on every Worker and with every later driver."""

    type = "std.model"
    control_field = "step"
    effect = "nonrepeatable"  # of the type: the most any driver may need; an executor's own is in its state
    OPS = frozenset({"infer"})
    INIT = ("target", "model", "options", "effect", "limits", "retry_s", "fallback", "manage", "dedup_ttl_ms",
            "effect_deadline_ms")
    HISTORY = (*ToolService.HISTORY, "manage")      # the management end never keeps its channel open: it leaves with it
    PARAM_SCHEMAS = {"effect": {"type": "string", "enum": list(CLASSES)}, "limits": LIMITS_SCHEMA, "retry_s": RETRY_S_SCHEMA,
                     "dedup_ttl_ms": MS_SCHEMA, "effect_deadline_ms": MS_SCHEMA}
    PARAMS = {"model": {"type": "string", "maxLength": 64}, "target": targets.TARGET_SCHEMA,
              "options": {"type": "object", "additionalProperties": False,
                          "properties": {"maxTokens": {"type": "integer", "minimum": 1, "maximum": 200000},
                                         "temperature": decimals.SCHEMA}},
              "limits": LIMITS_SCHEMA, "retry_s": RETRY_S_SCHEMA, "fallback": {"type": "boolean"}}
    FIXED = ("target", "model", "options", "limits", "retry_s", "fallback", "effect_deadline_ms")
    retain_results = False

    def check_worker(self, worker: runtime.StdWorker) -> None:
        if any(promise.effect != "read" for promise in targets.promises(worker.cfg)):
            super().check_worker(worker)

    def check(self, before: ModelState | None, after: ModelState) -> bool:
        if not (super().check(before, after) and after.effect in CLASSES and len(after.retrying) <= 32
                and all(any((j.via, j.key) == (r.via, r.key) for j in after.work) for r in after.retrying)):
            return False
        return before is None or stricter(before.effect, after.effect) == after.effect \
            and all(getattr(before, f) == getattr(after, f) for f in self.FIXED) \
            and after.manage in (before.manage, None) and before.dedup_ttl_ms in (None, after.dedup_ttl_ms) \
            and (not before.stopping or after.stopping) and (after.stopping or after.step not in (ENDING, ENDED))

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
        s.retrying = [r for r in s.retrying if r.via not in ends]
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
                "fallback": s.fallback, **base}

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

    # ---- what it does (§II.5) --------------------------------------------------------------------------------

    def next_call(self, s: ModelState) -> Job | None:
        """``SERVE`` serves the oldest call with no ``Retry``: one that waits for its next attempt is ``RETRY``'s, and
        holds up nobody."""
        return next((j for j in s.work if self.retry_of(s, j) is None), None)

    # ---- its own states on the library (tool.md §II.12 items 1–3): SERVE, RECOVER, ADOPT ------------------------

    @state(SERVE)
    def serving(self, ctx: TransitionContext[ModelState]):
        """Serve each call in ``work``, one commit per call (tool.md §II.3.1).
        Waits for: calls, answers owed, a Wait's ``woke``. Sends: each call's reply; a resolver end with its ``ok``.
        Next: ``RECOVER`` when a lost activation left an intent; what ``select`` names; else rests."""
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
        self.rest_retrying(ctx)               # TODO(model.md change 2)

    def select(self, ctx: TransitionContext[ModelState]) -> str | None:
        """``SERVE`` (d), a pure lookup: a ``Retry`` due (or whose caller is gone) → ``RETRY``; ``stopping`` with only
        waiting calls left → ``ENDING``; the adoption due → ``ADOPT``."""
        s, now = ctx.state, now_ms()
        if any(r.next <= now or not self.there(ctx, r.via) for r in s.retrying) and not s.stopping:
            return RETRY
        if s.stopping and len(s.work) == len(s.retrying):
            return ENDING
        return ADOPT if self.adopt_wanted(ctx) else None

    def rest_retrying(self, ctx: TransitionContext[ModelState]) -> None:
        """TODO(model.md change 2): ``RETRY`` is to keep a Wait for the earliest ``Retry.next`` (Pattern B). Until then,
        with a ``Retry`` waiting, the rest carries ``RetryLater(min(time until it, TICK_MS))`` as before (README §8a of
        d0172a4); with none, it rests with no hint."""
        s = ctx.state
        if s.retrying and not s.stopping:
            left = min(r.next for r in s.retrying) - now_ms()
            ctx.commit()
            raise RetryLater(TICK_MS if left <= 0 else max(1, min(left, TICK_MS)), "a Retry is pending")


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
        until, back = self.adopt_plan(ctx, now)
        for w in back:                      # cancelled: its end back (one already back with its ``woke`` is only dropped)
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            self.untrack(s, w)
        if until is not None:
            wid = self.next_wait_id(s, ADOPTION)
            self.track(s, wid, ctx.spawn("std.wait", {"until_ms": until, "id": wid}), until, now)
        ctx.enter(SERVE)

    @state(RETRY)
    def retrying_(self, ctx: TransitionContext[ModelState]) -> None:
        """Attempt again each job whose ``Retry.next`` has come, or give it up at its bound (§II.5.2).
        Waits for: ``Retry.next``. Sends: the reply of each job answered or given up. Next: ``SERVE``."""
        s = ctx.state
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        now = now_ms()
        due = sorted((r for r in s.retrying if r.next <= now or not self.there(ctx, r.via)), key=lambda r: r.since)
        for retry in due:
            if s.stopping:                  # (b) the waiting calls are ``ENDING``'s
                break
            job = next(j for j in s.work if (j.via, j.key) == (retry.via, retry.key))
            if not self.there(ctx, job.via) or now - retry.since >= self.bound_ms(s, job):
                self.give_up(ctx, job, retry)                       # (a) nobody waits any more, or the bound has passed
            elif (failed := self.try_once(ctx, job)) is not None:   # (c) a passing failure again: a later attempt
                retry.last, retry.landed = failed[0], retry.landed or failed[1]
                retry.next = now + min(max(now - retry.since, PAUSE_MS[0]), PAUSE_MS[1])
            else:
                s.work.remove(job)
                s.retrying.remove(retry)
            ctx.commit()
        ctx.enter(SERVE)

    @state(ENDING)
    def ending(self, ctx: TransitionContext[ModelState]) -> None:
        """After ``Stop`` through ``manage``: refuse the calls waiting between attempts, then give every end back
        (§II.5.3). Waits for: nothing owed. Sends: ``refused(ending)``; every end given back. Next: ``SERVE`` (something
        to serve), ``ENDED``."""
        s = ctx.state
        if s.answers or any(self.retry_of(s, j) is None for j in s.work) or self.lost_intents(s):
            return ctx.enter(SERVE)                                 # (a)
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        if s.retrying:                                              # (b) its last attempt changed nothing, or ``uncertain``
            for retry in list(s.retrying):
                job = next(j for j in s.work if (j.via, j.key) == (retry.via, retry.key))
                self.give_up(ctx, job, retry, "ending")
            return ctx.commit()
        for e in list(ctx.view.endpoints):                          # (c) calling, resolver and ``manage``
            if not ctx.owns(e.dual):
                ctx.transfer(e, via=e)
            elif e.sign == "+":             # a channel whose other end came back: closed
                ctx.close(e)
                self.closed(s, {e, e.dual})
        ctx.enter(ENDED)

    @state(ENDED)
    def ended(self, ctx: TransitionContext[ModelState]) -> None:
        """Terminate in the first commit of an activation with no end in view (§II.5.4); else rest."""
        if not ctx.view.endpoints:
            ctx.terminate()

    @staticmethod
    def retry_of(s: ModelState, job: Job) -> Retry | None:
        return next((r for r in s.retrying if (r.via, r.key) == (job.via, job.key)), None)

    def bound_ms(self, s: ModelState, job: Job) -> int:
        return 1000 * min(s.retry_s, job.req.get("wait_s", s.retry_s))

    def serve_call(self, ctx: TransitionContext[ModelState], job: Job) -> None:
        """``SERVE`` 7.1–7.5: an ``infer`` attempted once; a passing failure leaves the job in ``work`` with a ``Retry``."""
        s = ctx.state
        if job.req["op"] != "infer":
            return super().serve_call(ctx, job)
        if self.repeated(ctx, job):
            return
        promise = targets.promise(s.target, runtime.config())   # its first serving: the class the call is recorded under
        s.effect = stricter(s.effect, promise.effect)
        if s.effect == "deduplicated" and s.dedup_ttl_ms is None:
            s.dedup_ttl_ms = promise.dedup_ttl_ms
        if s.effect == "nonrepeatable":
            return super().serve_call(ctx, job)                 # an intent, then one attempt (tool.md §II.5)
        if self.over_bound(s, job):
            self.reply(ctx, job, P.refused("unresolved_effects"))
            return
        if (failed := self.try_once(ctx, job)) is not None:     # 7.4: no second attempt here, and no bound decision
            now = now_ms()
            s.work.append(job)
            s.retrying.append(Retry(job.via, job.key, now, now + PAUSE_MS[0], *failed))

    def try_once(self, ctx: TransitionContext[ModelState], job: Job) -> tuple | None:
        """One attempt of a repeatable class, its answer settled; ``(last, landed)`` for a passing failure, with nothing
        recorded of the attempt."""
        s = ctx.state
        self.reachable(s, job)
        k = Kept(job)
        s.record.append(k)
        out = self.attempt(ctx, k)
        if isinstance(out, tuple):
            s.record.remove(k)
            return out
        if out is None or P.outcome(out) == "uncertain":
            ctx.commit()                    # ``uncertain`` is said only of an intent already committed
            self.recover(ctx, k) if out is None else self.settle(ctx, k, out)
        else:
            self.settle(ctx, k, out)
        return None

    def attempt(self, ctx: TransitionContext[ModelState], k: Kept) -> dict | tuple | None:
        """One attempt, mapped as §II.6 says: an answer; ``(last, landed)`` for a passing failure; ``None`` where the
        ledger allows no further attempt (an expired idempotency key)."""
        s, job = ctx.state, k.job
        if s.effect == "read":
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
        call = self.ledger_call(s, k)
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

    def give_up(self, ctx: TransitionContext[ModelState], job: Job, retry: Retry, why: str | None = None) -> None:
        """Answers a waiting call without another attempt: ``refused(why or retry.last)`` where no attempt may have
        landed, else ``uncertain`` with its call's name, after an intent committed."""
        s = ctx.state
        s.work.remove(job)
        s.retrying.remove(retry)
        k = Kept(job)
        s.record.append(k)
        if not retry.landed:
            return self.settle(ctx, k, P.refused(why or retry.last))
        call = self.ledger_call(s, k)
        k.call_id = call.call_id
        ctx.commit()
        call.told("uncertain", list(runtime.current_commit()))
        self.settle(ctx, k, P.uncertain(k.call_id))

    def invoke(self, s: ModelState, job: Job) -> dict:
        """The inference: ``ok`` with a result of the contract, or one of the backend's failures (§II.6) raised."""
        req = job.req
        backend: ModelBackend = targets.resolve(s.target, runtime.config())
        body = {"system": req.get("system", ""), "messages": req["messages"], "tools": req.get("tools", []),
                "options": s.options, "fallback": s.fallback}
        stream = getattr(backend, "infer_stream", None)  # optional (``ModelBackend``)
        live = poster(req.get("stream")) if stream is not None else None
        try:
            out = stream(s.model, body, live.delta) if stream is not None and live else backend.infer(s.model, body)
        finally:
            if live:
                live.end()
        try:
            return P.ok(readable(out))
        except ValueError as e:
            raise targets.Unreadable(f"not a result of the contract: {e}") from None
