"""Model (SEL16): inference as a Tool (docs/spec/executors/model.md). The request and result are the inference contract
(``protocol``), the same for every backend. The executor selects its backend: its state names the
``target`` (driver and service or endpoint), the ``model`` and its ``options``; the Worker running it
connects (``targets``: its configuration's services, adapters and secrets; no fallback). One Model
Worker serves executors on different backends.

What changes what is sent or answered is committed state, fixed when the executor is made (F1): ``limits``,
``retry_s``, ``fallback``, the management end ``manage``, and what the backend guarantees of a call
(``dedup_ttl_ms``, ``effect_deadline_ms``); never a Worker's configuration. A passing failure is retried within
``retry_s`` from the committed ``Retry.since``, and a call waiting for its next attempt never holds up the others.
``Stop`` through ``manage`` ends the executor (control state ``STOPPING``)."""

from __future__ import annotations

import enum
import logging
import time
from typing import Any, Protocol

from entelia.errors import ActivationOver
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, RetryLater, State, TransitionContext, handle, state

from entelia_std import decimals, runtime
from entelia_std import protocol as P
from entelia_std.jcs import sha256
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from entelia_std.tool import CLASSES, NotSent, Rejected, ToolService, ToolState, stricter

from . import targets
from .protocol import PART_TYPES, input_parts, readable, request_error

log = logging.getLogger("entelia_model")

SETTLING = frozenset({"check_effect", "record_resolution", "unsettled"})    # still served after ``Stop`` (non-read classes)
PAUSE_MS = (1_000, 60_000)          # the pause before the next attempt grows with the time waited, within these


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


class Phase(enum.Enum):
    OPEN = "open"
    STOPPING = "stopping"           # ``Stop`` accepted through ``manage``: what was read is answered, then every end goes back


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
    omit_defaults = (*ToolState.omit_defaults, "retrying", "phase")
    format: int = 4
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
    phase: Phase = Phase.OPEN
    retrying: list[Retry] = []  # one per call in ``work`` that waits out a passing failure


class Model(ToolService[ModelState]):
    """Inference (SEL16). What a repeated request does, only the driver knows: it says so
    (``targets.Promise``), and nothing is assumed of one that does not.

    The executor keeps the strictest class it has had: its creator's, or any its driver promised before a call.
    So what was promised when a call was made holds for it, on every Worker and with every later driver."""

    type = "std.model"
    effect = "nonrepeatable"  # of the type: the most any driver may need; an executor's own is in its state
    OPS = frozenset({"infer"})
    INIT = ("target", "model", "options", "effect", "limits", "retry_s", "fallback", "manage", "dedup_ttl_ms",
            "effect_deadline_ms")
    HISTORY = (*ToolService.HISTORY, "manage")      # the management end never keeps its channel open: it leaves with it
    control_field = "phase"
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
            and (before.phase is Phase.OPEN or after.phase is Phase.STOPPING)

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
        if s.phase is Phase.STOPPING:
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
        if s.manage is not None and ctx.via == s.manage and s.phase is Phase.OPEN:        # M8a
            ctx.enter(Phase.STOPPING)
        else:                                                                             # M8: read, no effect
            s.strays += 1

    # ---- what it does (§II.5, §II.5a) -----------------------------------------------------------------------

    @state(Phase.OPEN)
    def serving(self, ctx: TransitionContext[ModelState]) -> None:
        """``serve`` of model.md §II.5 (the shared ``serve``'s name is the stateless Tool's own)."""
        s = ctx.state
        self.serve_read(ctx)
        if s.work:                          # every call left waits for its next attempt
            ctx.commit()
            raise RetryLater(max(1, min(r.next for r in s.retrying) - now_ms()), "a model call waits for its next attempt")

    @state(Phase.STOPPING)
    def stopping(self, ctx: TransitionContext[ModelState]) -> None:
        s = ctx.state
        if not ctx.view.endpoints:
            ctx.terminate()
            return
        waiting = [(j, r) for j in s.work if (r := self.retry_of(s, j)) is not None]
        if waiting:                         # its last attempt changed nothing, or (non-read) it is answered ``uncertain``
            for job, retry in waiting:
                self.give_up(ctx, job, retry, "ending")
            ctx.commit()
            return
        if not s.answers and not s.work and not any(k.st is St.INTENT for k in s.record):
            self.give_back_all(ctx)
            return
        self.serve_read(ctx)

    def serve_read(self, ctx: TransitionContext[ModelState]) -> None:
        """The steps of the shared ``serve``: answers owed, intents of an earlier activation, every call due, clean-up."""
        s = ctx.state
        self.send_answers(ctx)
        self.keep_what_came(ctx)
        for k in [k for k in s.record if k.st is St.INTENT]:
            self.recover(ctx, k)            # an earlier activation's: this one has made none yet
            ctx.commit()
        while (job := self.next_due(s)) is not None:
            self.serve_call(ctx, job)
            ctx.commit()
        self.told_by_the_operator(ctx)
        self.drop_released(s)
        self.end_resolvers(ctx)
        self.release_keys(ctx)
        self.close_returned(ctx)

    def give_back_all(self, ctx: TransitionContext[ModelState]) -> None:
        """Every end to its holder through itself (calling, resolver and ``manage``); a channel whose other end came back
        is closed. The record stays as it is until the executor ends (its keys were not released); unsettled calls stay
        in the ledger, where the operator settles them."""
        for e in list(ctx.view.endpoints):
            if not ctx.owns(e.dual):
                ctx.transfer(e, via=e)
            elif e.sign == "+":
                ctx.close(e)
                self.closed(ctx.state, {e, e.dual})

    @staticmethod
    def retry_of(s: ModelState, job: Job) -> Retry | None:
        return next((r for r in s.retrying if (r.via, r.key) == (job.via, job.key)), None)

    def next_due(self, s: ModelState) -> Job | None:
        """The oldest call with no ``Retry``, or whose next attempt is due: one that waits is passed over."""
        now = now_ms()
        return next((j for j in s.work if (r := self.retry_of(s, j)) is None or r.next <= now), None)

    def bound_ms(self, s: ModelState, job: Job) -> int:
        return 1000 * min(s.retry_s, job.req.get("wait_s", s.retry_s))

    def serve_call(self, ctx: TransitionContext[ModelState], job: Job) -> None:
        s = ctx.state
        if job.req["op"] != "infer":
            s.work.remove(job)
            return super().serve_call(ctx, job)
        retry = self.retry_of(s, job)
        if retry is None:
            if self.repeated(ctx, job):
                s.work.remove(job)
                return
            promise = targets.promise(s.target, runtime.config())   # its first serving: the class the call is recorded under
            s.effect = stricter(s.effect, promise.effect)
            if s.effect == "deduplicated" and s.dedup_ttl_ms is None:
                s.dedup_ttl_ms = promise.dedup_ttl_ms
            if s.effect == "nonrepeatable":
                s.work.remove(job)
                return super().serve_call(ctx, job)             # an intent, then one attempt (tool.md §II.5)
            if self.over_bound(s, job):
                s.work.remove(job)
                self.reply(ctx, job, P.refused("unresolved_effects"))
                return
        elif not self.there(ctx, job.via) or now_ms() - retry.since >= self.bound_ms(s, job):
            return self.give_up(ctx, job, retry)                # nobody waits any more, or the bound has passed
        self.reachable(s, job)
        k = Kept(job)
        s.record.append(k)
        out = self.attempt(ctx, k)
        if isinstance(out, tuple):                              # a passing failure: nothing recorded of the attempt
            s.record.remove(k)
            return self.passed(ctx, job, retry, *out)
        s.work.remove(job)
        if retry is not None:
            s.retrying.remove(retry)
        if out is None or P.outcome(out) == "uncertain":
            ctx.commit()                    # ``uncertain`` is said only of an intent already committed
            return self.recover(ctx, k) if out is None else self.settle(ctx, k, out)
        self.settle(ctx, k, out)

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

    def passed(self, ctx: TransitionContext[ModelState], job: Job, retry: Retry | None, last: str, landed: bool) -> None:
        """A passing failure: its ``Retry`` (``since`` kept from the first), or the answer of a passed bound."""
        s, now = ctx.state, now_ms()
        if retry is None:
            retry = Retry(job.via, job.key, now, now)
            s.retrying.append(retry)
        retry.last, retry.landed = last, retry.landed or landed
        if now - retry.since >= self.bound_ms(s, job):
            return self.give_up(ctx, job, retry)
        retry.next = now + min(max(now - retry.since, PAUSE_MS[0]), PAUSE_MS[1])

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
