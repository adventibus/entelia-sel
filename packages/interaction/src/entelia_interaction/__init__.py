"""Interaction (``std.ui``), the Human executor: one question to a person, one answer (docs/spec/executors/interaction.md).

Part II of the specification, row by row: the handlers H1–H18 only change the state. Control states (``step``; §5), one
responsibility each: ``SERVE`` shows each asked question once and serves ``notify``, ``describe`` and repeats;
``RESOLVE`` writes the owed notices; ``WITHDRAW`` withdraws the questions nobody waits for, or whose expiry has come;
``WAKE`` keeps the ``std.wait``s that wake it for the expiries (timing.md Pattern B); ``ENDING`` gives every end back
once ``stop`` was read (``stopping``); ``ENDED`` terminates. The bookkeeping ``upkeep`` (K) runs at the top of each
and starts nothing. No state rests with a hint."""

from __future__ import annotations

from typing import Any

from entelia import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state
from entelia_std import bounds, decimals, jcs, timing
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.record import Kept, Recorded, RecordState, St
from entelia_std.timing import WaitRec


# ---- what is shown (Part I §4.6): the shared messages ``P.Prompt`` (``choices``, ``select``, ``expires_at`` written only
# when given), ``P.Show`` and ``P.Expired``

# ---- what a request may say (Part I §4.1, §4.5): pure checks -------------------------------------------------

KINDS = ("question", "approve", "plan", "authorize")
DEFAULT_CHOICES: dict[str, list[str] | None] = {"question": None, "approve": ["approve", "deny"],
                                                "plan": ["approve", "deny"], "authorize": ["done", "deny"]}
ASK_FIELDS = frozenset({"op", "question", "kind", "about", "responders", "observers", "conversation", "choices", "select",
                        "expiry_ms"})
NOTIFY_FIELDS = frozenset({"op", "text", "observers", "conversation"})
APPROVE_FIELDS = frozenset({"tool", "binding", "operation", "revision", "input", "input_digest", "scope"})
STEP_FIELDS = frozenset({"tool", "reason", "binding", "operation", "revision", "scope", "range"})
# of each operation (README §6): this file's contract. v0.1 changed what ``ask`` takes and does (``select``, ``expiry_ms``,
# ``refused(expired)``) and what ``describe`` says (``select``, ``expiry``); ``notify`` is as it was (interaction.md change 7)
REVISIONS = {"ask": "2", "notify": "1", "describe": "2"}
MAX_CHOICES, MAX_CHOICE_BYTES, MAX_NOTE_BYTES, MAX_STEPS, MAX_ONE_OF = 8, 64, 1024, 20, 16
SELECT = ("one", "many")
EXPIRY_MS = 600_000                 # a shown question's default expiry (README §8b): a policy default, fixed at creation
MIN_EXPIRY_MS, MAX_EXPIRY_MS = 1_000, 30 * 24 * 3_600_000      # an ``ask``'s own ``expiry_ms``: 1 s to 30 days
MAX_WAITS = 2                       # tracked Waits (timing.md rule B5)


def utf8(x: str) -> int:
    return len(x.encode("utf-8", "surrogatepass"))


def is_choices(c: Any) -> bool:
    """1 to 8 distinct non-empty strings, each at most 64 bytes."""
    return isinstance(c, list) and 1 <= len(c) <= MAX_CHOICES \
        and all(isinstance(x, str) and 0 < utf8(x) <= MAX_CHOICE_BYTES for x in c) and len(set(c)) == len(c)


def choices_of(req: dict) -> list[str] | None:
    """The answers a question allows: its own ``choices``, else its kind's; ``None``: any answer."""
    return req["choices"] if "choices" in req else DEFAULT_CHOICES[req.get("kind", "question")]


def fits(choices: list[str] | None, answer: Any, select: str = "one") -> bool:
    """``answer`` is one a question with ``choices`` admits: any value with none; else ``{choice, note?}``, or under
    ``select: "many"`` ``{choices: [...], note?}`` with one or more distinct entries of ``choices``."""
    if choices is None:
        return True
    picked = "choices" if select == "many" else "choice"
    if not isinstance(answer, dict) or set(answer) not in ({picked}, {picked, "note"}) \
            or "note" in answer and not (isinstance(answer["note"], str) and utf8(answer["note"]) <= MAX_NOTE_BYTES):
        return False
    if select != "many":
        return answer["choice"] in choices
    many = answer["choices"]
    return isinstance(many, list) and len(many) >= 1 and all(isinstance(c, str) and c in choices for c in many) \
        and len(set(many)) == len(many)


def digest(value: Any) -> str | None:
    """README §6's ``input_digest`` of ``value``: ``sha256:`` and the hex of its JCS form; ``None`` if it has none. The
    JCS form is of the JSON value: a number the codec carries (``decimals``) is written as the JSON number it is, as
    every asker computes it (the Agent's ``harness.input_digest``), never as the object that carries it."""
    try:
        return "sha256:" + jcs.sha256(decimals.plain(value))
    except (TypeError, ValueError):
        return None


def is_digest(x: Any) -> bool:
    return isinstance(x, str) and len(x) == 71 and x.startswith("sha256:") and all(c in "0123456789abcdef" for c in x[7:])


def is_scope(x: Any) -> bool:
    return x is None or isinstance(x, (str, dict))


def is_expires(e: Any) -> bool:
    """``{uses: int ≥ 1, until?: str}``, ``uses`` 1 when absent (B2: by uses and by turn, never by time)."""
    return isinstance(e, dict) and set(e) <= {"uses", "until"} \
        and ("uses" not in e or type(e["uses"]) is int and e["uses"] >= 1) \
        and ("until" not in e or isinstance(e["until"], str))


def texts(d: dict, *fields: str) -> bool:
    return all(isinstance(d.get(f), str) for f in fields)


def is_approval(about: Any) -> bool:
    """§4.5: every field of the call it approves, the whole input (no ``cut``), and the digest of exactly that input."""
    return isinstance(about, dict) and APPROVE_FIELDS <= set(about) <= APPROVE_FIELDS | {"expires"} \
        and texts(about, "tool", "binding", "operation", "revision") and is_scope(about["scope"]) \
        and ("expires" not in about or is_expires(about["expires"])) \
        and is_digest(about["input_digest"]) and digest(about["input"]) == about["input_digest"]


def is_bound(b: Any) -> bool:
    """One field of a plan's ``range``: ``{is: v}``, ``{one_of: [v, …]}`` (≤ 16), ``{under: path}``, or ``{any: reason}``
    with a reason (B1: no bare ``"any"``; whether the operation allows it for the field is the asker's check)."""
    if not isinstance(b, dict) or len(b) != 1:
        return False
    (how, v), = b.items()
    return how == "is" or how == "one_of" and isinstance(v, list) and 1 <= len(v) <= MAX_ONE_OF \
        or how == "under" and isinstance(v, str) or how == "any" and isinstance(v, str) and v.strip() != ""


def is_step(x: Any) -> bool:
    return isinstance(x, dict) and set(x) == STEP_FIELDS and texts(x, "tool", "reason", "binding", "operation", "revision") \
        and is_scope(x["scope"]) and isinstance(x["range"], dict) and all(isinstance(f, str) and is_bound(b) for f, b in x["range"].items())


def is_plan(about: Any) -> bool:
    return isinstance(about, dict) and {"plan"} <= set(about) <= {"plan", "expires"} \
        and isinstance(about["plan"], list) and 1 <= len(about["plan"]) <= MAX_STEPS and all(map(is_step, about["plan"])) \
        and ("expires" not in about or is_expires(about["expires"]))


def is_about(kind: Any, about: Any) -> bool:
    """``about`` has exactly the fields of ``kind`` (Part I §4.1)."""
    if kind == "question":
        return about is None
    if kind == "approve":
        return is_approval(about)
    if kind == "plan":
        return is_plan(about)
    return kind == "authorize" and isinstance(about, dict) and set(about) == {"service", "url"} \
        and texts(about, "service", "url") and about["url"].startswith(("https://", "http://"))


def is_expiry(x: Any) -> bool:
    """An ``ask``'s own ``expiry_ms``: 1 000 … ``MAX_EXPIRY_MS``, or ``None`` (it never expires)."""
    return x is None or type(x) is int and MIN_EXPIRY_MS <= x <= MAX_EXPIRY_MS


def is_ask(req: dict) -> bool:
    kind, select = req.get("kind", "question"), req.get("select", "one")
    return set(req) <= ASK_FIELDS and isinstance(req.get("question"), str) and kind in KINDS \
        and is_about(kind, req.get("about")) and P.is_users(req.get("responders")) and P.is_users(req.get("observers")) \
        and isinstance(req.get("conversation"), str | None) and ("choices" not in req or is_choices(req["choices"])) \
        and select in SELECT and (select == "one" or kind == "question" and "choices" in req) \
        and ("expiry_ms" not in req or is_expiry(req["expiry_ms"]))


def is_notify(req: dict) -> bool:
    return set(req) <= NOTIFY_FIELDS and isinstance(req.get("text"), str) and P.is_users(req.get("observers")) \
        and isinstance(req.get("conversation"), str | None)


def described(expiry_ms: int | None = EXPIRY_MS) -> dict:
    """``describe`` (Part I §4.4): the service's own constants, and its expiry setting as fixed at creation."""
    return {"kinds": list(KINDS), "max_question_bytes": bounds.prompt(), "choices": True, "notify": True,
            "select": list(SELECT), "expiry": {"default_ms": expiry_ms, "max_ms": MAX_EXPIRY_MS},
            "ops": {op: {"revision": r} for op, r in REVISIONS.items()}}


# ---- the state (Part II §3) ------------------------------------------------------------------------------


SERVE, RESOLVE, WITHDRAW, WAKE, ENDING, ENDED = "SERVE", "RESOLVE", "WITHDRAW", "WAKE", "ENDING", "ENDED"   # its control states (§5)


class Question(State):
    """What an identity ι stands for: the call recorded under it."""
    omit_defaults = ("withdrawn", "expires_at")
    via: Endpoint
    key: int | str
    withdrawn: bool = False  # its asker no longer waits
    expires_at: int | None = None  # when it expires unanswered (ms since the epoch, Worker clock), fixed when shown; None: never


class Notice(State):
    """The notice owed on ι for a response read on it: at most one per ι (H12a)."""
    iota: Endpoint
    request: int | str
    said: dict  # ``{answer, by}``, the resolution; or ``{why}``, a response not admitted


class InteractionState(RecordState):
    omit_defaults = (*RecordState.omit_defaults, "questions", "notices", "step", "stopping", "waits", "wait_seq",
                     "last_spawn_ms", "max_waits")
    format: int = 6
    parent: Endpoint | None = None  # the end toward the presenter, fixed at creation
    expiry_ms: int | None = EXPIRY_MS  # a shown question's default expiry; None: questions never expire unless they say so
    questions: dict[Endpoint, Question] = {}  # by ι, as long as the call is recorded or ι is open
    notices: list[Notice] = []
    step: str = SERVE
    stopping: bool = False  # ``stop`` was read from ``parent`` (H14)
    waits: list[WaitRec] = []  # the tracked Waits it spawned for expiries (timing.md III.1)
    wait_seq: int = 0  # the last Wait's ``id``
    last_spawn_ms: int | None = None  # when ``WAKE`` last spawned a Wait (rule B3)
    max_waits: int = MAX_WAITS  # the bound of tracked Waits (rule B5); fixed at creation


class UserInteraction(Recorded[InteractionState], StandardExecutor[InteractionState]):
    """One question to a person (SEL10). The commit of the intent allocates the question's identity ι: a channel made by
    ``duplicate`` across the parent end, whose far end the presenter receives with the prompt. A response read through
    ι, naming ι, by a user the recorded question admits, with an answer the question allows, resolves the call once.
    Nothing is invoked outside, so nothing is left to settle: a question withdrawn after it was shown is ``uncertain``."""

    type = "std.ui"
    OPS = frozenset({"ask", "notify", "describe"})
    INIT = ("parent", "expiry_ms")
    PARAM_SCHEMAS = {"expiry_ms": {"anyOf": [{"type": "integer", "minimum": 1, "maximum": MAX_EXPIRY_MS}, {"type": "null"}]}}
    HISTORY = (*Recorded.HISTORY, "questions")
    control_field = "step"

    def check(self, before: InteractionState | None, after: InteractionState) -> bool:
        timed = (after.expiry_ms is None or type(after.expiry_ms) is int and 0 < after.expiry_ms <= MAX_EXPIRY_MS) \
            and type(after.max_waits) is int and after.max_waits >= 1 and len(after.waits) <= after.max_waits
        return super().check(before, after) and timed and (before is None or not before.stopping or after.stopping) \
            and (before is None or (before.expiry_ms, before.max_waits) == (after.expiry_ms, after.max_waits)) \
            and (after.stopping or after.step not in (ENDING, ENDED)) and (before is None or before.step != ENDED or after.step == ENDED)

    def room(self, req: dict) -> int:
        return bounds.SMALL + bounds.prompt()

    def needs(self, s: InteractionState) -> set:
        return super().needs(s) | {s.parent} | {n.iota for n in s.notices}

    def untold(self, s: InteractionState, k: Kept) -> bool:
        return super().untold(s, k) or any((q := s.questions[n.iota]).via == k.job.via and q.key == k.job.key for n in s.notices)

    def undecided(self, s: InteractionState, job: Job) -> bool:
        return False                        # a copy of a pending question is taken by ``asked`` (H4), not left unread

    # ---- what arrives (§4) ------------------------------------------------------------------------------

    def asked(self, ctx: HandlerContext[InteractionState], job: Job) -> None:
        """H1, H1w, H1a, H2 (released), H3, H4; a call read on ι is no ask (R8)."""
        s = ctx.state
        k = self.entry(s, job)
        if job.via in s.questions:
            s.strays += 1
        elif type(job.key) is int and job.key < s.low.get(job.via, 0):
            self.answer_later(ctx, job, P.refused("released"))                     # H2
        elif k is not None and k.st is St.INTENT and k.job == job:
            pass                                                                    # H4: its one reply is the resolution or withdrawal
        elif k is not None:
            s.work.append(job)                                                      # H3: from the record, or ``conflict``
        elif self.withdraw_unread(ctx, job):
            self.answer_later(ctx, job, P.refused("withdrawn"))                     # H1w: in either reading order
        elif s.stopping:
            self.answer_later(ctx, job, P.refused("ending"))                        # H1a: nothing is shown after ``stop``
        else:
            s.work.append(job)                                                      # H1

    @staticmethod
    def withdraw_unread(ctx: HandlerContext[InteractionState], job: Job) -> bool:
        """A ``withdraw {key}`` of the call is unread on its end (interaction.md §7: an ``ask`` and its ``withdraw`` read
        in one activation are one outcome, whatever the order they are offered in)."""
        return any(isinstance(m, P.Withdraw) and m.key == job.key for m in ctx.view.messages(job.via, P.Withdraw))

    @handle(P.Respond)
    def on_respond(self, ctx: HandlerContext[InteractionState], m: P.Respond) -> None:
        """H11–H13. SEL10's admission: the call recorded under ι is pending, its question admits the responder, and
        [new] the answer is one the question allows and fits in a question. Then ``intent`` becomes ``done``."""
        via = ctx.via
        assert via is not None  # a message came through an end
        s, q = ctx.state, ctx.state.questions.get(via)
        if q is None or not (P.names_channel(via, m) or P.names_end(via, m)) or not P.is_key(m.request):
            s.strays += 1                                                           # H13
            return
        if any(n.iota == via for n in s.notices):
            ctx.defer()                     # H12a: until the notice owed on ι is written (by this activation's state function)
            return
        k = self.under(s, q)
        if not P.names_channel(via, m):     # ι named by an endpoint reference, not by its channel's name (§4.4)
            said = {"why": "bad_request"}
        elif k is None:                     # its result was released: T0 let the call go
            said = {"why": "unknown_prompt"}
        elif not P.may_respond(k.job.req, m.principal):
            said = {"why": "not_responder"}
        elif k.st is not St.INTENT:         # resolved already, or (unreachable: ι goes back only with nothing unread) withdrawn
            assert k.out is not None
            said = k.out["ok"] if P.outcome(k.out) == "ok" else {"why": "withdrawn"}
        elif bounds.size(m.answer) > bounds.prompt():
            said = {"why": "too_long"}
        elif not fits(choices_of(k.job.req), m.answer, k.job.req.get("select", "one")):
            said = {"why": "bad_answer"}
        else:
            k.st, k.out = St.DONE, P.ok({"answer": m.answer, "by": m.principal})
            self.answer_later(ctx, k.job, k.out)
            said = k.out["ok"]
        s.notices.append(Notice(via, m.request, said))

    @handle(P.Withdraw)
    def on_withdraw(self, ctx: HandlerContext[InteractionState], m: P.Withdraw) -> None:
        """H6–H9: only calls made through this end."""
        s, call = ctx.state, (ctx.via, m.key)
        for q in s.questions.values():
            if (q.via, q.key) == call:      # H6; a resolved one is left as it is (``withdraw`` takes only an intent)
                q.withdrawn = True
                return
        for job in [j for j in s.work if (j.via, j.key) == call]:
            s.work.remove(job)              # H7: read, and shown to nobody yet
            self.answer_later(ctx, job, P.refused("withdrawn"))
            return
        if any(P.is_call(c) and c.key == m.key for c in ctx.view.messages(ctx.via, P.Call)):
            ctx.defer()                     # H8: until its ``ask`` is read
        # H9: an unknown key changes nothing

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[InteractionState], m: P.Stop) -> None:
        """H14–H16: only from the parent end; a call read and not shown yet never will be."""
        s = ctx.state
        if ctx.via != s.parent:
            s.strays += 1                   # H16
        elif not s.stopping:                # H14: a withdrawn call is ``withdrawn``, whatever was read first
            for job in [j for j in s.work if self.entry(s, j) is None]:
                s.work.remove(job)
                self.answer_later(ctx, job, P.refused("withdrawn" if self.withdraw_unread(ctx, job) else "ending"))
            s.stopping = True
        # H15: stopped already

    @handle(P.Woke)
    def on_woke(self, ctx: HandlerContext[InteractionState], m: P.Woke) -> None:
        """H17: a tracked Wait's ``woke`` drops its record and marks nothing expired (``WITHDRAW`` compares
        ``expires_at`` with the clock, timing.md rule B4); one that matches none (stale, or crossing a cancel) is a stray."""
        s = ctx.state
        w = next((w for w in s.waits if w.ep == ctx.via and w.id == m.id), None) if P.is_woke(m) else None
        if w is None:
            s.strays += 1
        else:
            s.waits.remove(w)

    # ---- what it does (§5) ------------------------------------------------------------------------------

    @state(SERVE)
    def serve(self, ctx: TransitionContext[InteractionState]) -> None:
        """§5.1: show each asked question once on its own ι, with its ``expires_at``; serve ``notify``, ``describe`` and
        repeats. Waits for: calls (H1, H3), responses, a Wait's ``woke``. Sends: a prompt on a new ι, ``show``, replies.
        Next: ``RESOLVE``, ``WITHDRAW``, ``WAKE``, ``ENDING`` by (d); else rests with no hint."""
        s = ctx.state
        self.upkeep(ctx)                    # (a)
        self.answer_known(ctx)              # a notify or describe whose intent was committed and its answer not
        while s.work:                       # (b) C1, one per job
            job = s.work.pop(0)
            if not self.repeated(ctx, job):
                self.take(ctx, job)
            ctx.commit()
        self.upkeep(ctx)
        if s.notices:                       # (d) notices go before any ι is given back
            return ctx.enter(RESOLVE)
        if self.withdrawable(ctx):
            return ctx.enter(WITHDRAW)
        if self.wake_plan(s, timing.clock()) != timing.NOTHING:
            return ctx.enter(WAKE)
        if s.stopping and self.quiet(ctx):
            return ctx.enter(ENDING)

    @state(RESOLVE)
    def resolving(self, ctx: TransitionContext[InteractionState]) -> None:
        """§5.2: write each owed notice on its ι, once, in as many commits as they take (C2).
        Waits for: responses read. Sends: ``resolved``, ``not_admitted``. Next: ``SERVE``."""
        s = ctx.state
        self.upkeep(ctx)
        while s.notices:
            now = bounds.batch(bounds.size(s.to_value()), [bounds.size(n.to_value()) for n in s.notices])
            for n in s.notices[:now]:
                if ctx.owns(n.iota):
                    named = {"iota": P.ref(n.iota)["chan"], "request": n.request}
                    ctx.send(n.iota, P.NotAdmitted(**named, **n.said) if "why" in n.said else P.Resolved(**named, **n.said))
            s.notices = s.notices[now:]
            if s.notices:
                ctx.commit()
        ctx.enter(SERVE)

    @state(WITHDRAW)
    def withdrawing(self, ctx: TransitionContext[InteractionState]) -> None:
        """§5.3: withdraw the questions nobody waits for, or whose expiry has come: ι goes back to the presenter through
        ι itself, which then holds both ends with nothing unread and takes the prompt as withdrawn (after ``expired
        {iota}`` on ι, as expired). A withdrawn one stays ``UNCERTAIN`` (Formal's intent) and is answered ``uncertain``;
        an expired one is ``DONE`` with ``refused(expired)``. Waits for: a withdrawn question, a gone asker, ``stop``,
        ``expires_at``. Sends: ``expired``; ι given back; the reply. Next: ``SERVE`` (first, if a notice was recorded
        meanwhile)."""
        s = ctx.state
        self.upkeep(ctx)
        if s.notices:
            return ctx.enter(SERVE)
        now = timing.clock()                # read once
        for iota, k in self.withdrawable(ctx, now):
            q = s.questions[iota]
            if self.nobody_waits(ctx, q):
                ctx.transfer(iota, via=iota)
                self.settle(ctx, k, P.UNCERTAIN)
            else:                           # its own expiry is the only reason it ends
                ctx.send(iota, P.Expired(iota=P.ref(iota)["chan"]))
                ctx.transfer(iota, via=iota)
                self.settle(ctx, k, P.refused("expired"))
        ctx.enter(SERVE)                    # C3

    @state(WAKE)
    def waking(self, ctx: TransitionContext[InteractionState]) -> None:
        """§5, ``WAKE``: keep the Waits for the questions' expiries: spawn one for the earliest uncovered ``expires_at``,
        give back those no longer needed (timing.md rules B3, B5, B6). Waits for: nothing. Sends: spawns a ``std.wait``;
        gives a tracked one's end back. Next: ``SERVE``."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        until, back, earlier = self.wake_plan(s, now)
        for w in back:                      # cancelled: its end back (one already back with its ``woke`` is only dropped)
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            s.waits = [x for x in s.waits if x != w]
        if until is not None:
            s.wait_seq += 1
            s.waits.append(WaitRec(s.wait_seq, ctx.spawn("std.wait", timing.wait_init(until, s.wait_seq)), until))
            s.last_spawn_ms = now
        if earlier is not None:             # B3: the newest tracked Wait moved to an earlier due, no new Wait
            w, t = earlier
            ctx.send(w.ep, P.Earlier(t))
            s.waits = timing.retimed(s.waits, w, t)
        ctx.enter(SERVE)

    @state(ENDING)
    def ending(self, ctx: TransitionContext[InteractionState]) -> None:
        """§5.4: give every end back once ``stop`` was read and nothing is left, the live Waits' ends too (a cancel,
        timing.md rule B7). Next: ``ENDED`` (C4), or ``SERVE``."""
        s = ctx.state
        self.upkeep(ctx)
        if s.work or s.answers or s.notices or self.withdrawable(ctx) or not self.quiet(ctx):
            return ctx.enter(SERVE)
        self.give_back(ctx)
        s.waits = []
        ctx.enter(ENDED)

    @state(ENDED)
    def ended(self, ctx: TransitionContext[InteractionState]) -> None:
        """§5.5: terminate with no end in view."""
        if not ctx.view.endpoints:
            ctx.terminate()

    def upkeep(self, ctx: TransitionContext[InteractionState]) -> None:
        """K: owed replies (C0), what was read, released entries, returned channels, pruned questions. Starts nothing."""
        s = ctx.state
        self.send_answers(ctx)
        self.keep_what_came(ctx)
        self.drop_released(s)
        self.close_returned(ctx)
        s.questions = {iota: q for iota, q in s.questions.items() if ctx.owns(iota) or self.under(s, q)}

    def nobody_waits(self, ctx: TransitionContext[InteractionState], q: Question) -> bool:
        """Withdrawn by its asker, the asker's end gone, or the service stopped."""
        return q.withdrawn or ctx.state.stopping or not self.there(ctx, q.via)

    def withdrawable(self, ctx: TransitionContext[InteractionState], now: int | None = None) -> list[tuple[Endpoint, Kept]]:
        """The pending questions nobody waits for, or whose ``expires_at`` has come, with ι held and nothing unread on
        it (a response already written is read first, and resolves it instead, even after its time)."""
        s, out = ctx.state, []
        now = timing.clock() if now is None else now
        for iota, q in s.questions.items():
            k = self.under(s, q)
            if k is not None and k.st is St.INTENT \
                    and (self.nobody_waits(ctx, q) or q.expires_at is not None and now >= q.expires_at) \
                    and ctx.owns(iota) and not ctx.view.unread(iota):
                out.append((iota, k))
        return out

    def wake_plan(self, s: InteractionState, now: int) -> timing.Plan:
        """``timing.wait_plan`` over the expiries of the pending questions not withdrawn. Pure."""
        expiries = [q.expires_at for q in s.questions.values()
                    if not q.withdrawn and (k := self.under(s, q)) is not None and k.st is St.INTENT]
        return timing.wait_plan(expiries, s.waits, s.max_waits, s.last_spawn_ms or 0, now, timing.slice_ms())

    def repeated(self, ctx: TransitionContext[InteractionState], job: Job) -> bool:
        k = self.entry(ctx.state, job)
        if k is not None and k.st is St.INTENT:
            if k.job != job:
                self.reply(ctx, job, P.refused("conflict"))
            return True                     # the same request: its one reply comes with the resolution (H4)
        return super().repeated(ctx, job)

    def take(self, ctx: TransitionContext[InteractionState], job: Job) -> None:
        """One job of ``work``, not a repeat: shown and recorded together, or answered (C1)."""
        s, req, op = ctx.state, job.req, job.req["op"]
        if s.stopping:                      # H14 and H1a leave none: nothing is shown after ``stop``
            self.reply(ctx, job, P.refused("ending"))
        elif op == "describe":
            s.record.append(Kept(job))      # SEL4 T1: an ``ok`` is a recorded result; T2: after its intent
            ctx.commit()
            self.answer_known(ctx)
        elif not (is_ask(req) if op == "ask" else is_notify(req)) or not ctx.owns(s.parent):
            self.reply(ctx, job, P.refused("bad_request"))
        elif bounds.size(req) > bounds.prompt():
            self.reply(ctx, job, P.refused("too_long"))
        elif op == "notify":
            ctx.send(s.parent, P.Show(req["text"], req.get("observers"), req.get("conversation")))
            s.record.append(Kept(job))      # shown = recorded, as a question is (C1)
            ctx.commit()
            self.answer_known(ctx)                # C1': its ``ok`` (SEL4 T2: a non-repeatable result follows its intent)
        else:
            only = {f: None if (us := req.get(f)) is None else sorted(set(us)) for f in ("responders", "observers")}
            expiry = req["expiry_ms"] if "expiry_ms" in req else s.expiry_ms
            expires_at = None if expiry is None else timing.clock() + expiry
            iota = ctx.duplicate(s.parent)
            ctx.send(iota, P.Prompt(req["question"], **only, kind=req.get("kind", "question"), about=req.get("about"),
                                  conversation=req.get("conversation"), choices=req.get("choices"), select=req.get("select"),
                                  expires_at=expires_at))
            s.record.append(Kept(job))
            s.questions[iota] = Question(job.via, job.key, expires_at=expires_at)

    def answer_known(self, ctx: TransitionContext[InteractionState]) -> None:
        """Answers each ``notify`` and ``describe`` whose intent is recorded: a notice's ``show`` was written in the
        commit of its intent, and ``describe`` reads only constants, so its result is known."""
        for k in ctx.state.record:
            if k.st is St.INTENT and k.job.req["op"] != "ask":
                self.settle(ctx, k, P.ok() if k.job.req["op"] == "notify" else P.ok(described(ctx.state.expiry_ms)))

    @staticmethod
    def under(s: InteractionState, q: Question) -> Kept | None:
        return next((k for k in s.record if (k.job.via, k.job.key) == (q.via, q.key)), None)
