"""Interaction (``std.ui``), the Human executor: one question to a person, one answer (docs/spec/executors/interaction.md).

Part II of the specification, row by row: the handlers H1–H19 only change the state; the state functions ``serve`` and
``stopping`` (each running the steps of §5.1, ``steps``) show, answer, write notices, withdraw and tidy; ``ended``
terminates."""

from __future__ import annotations

import enum
from typing import Any, ClassVar

from entelia import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state
from entelia_std import bounds, jcs
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.record import Kept, Recorded, RecordState, St


# ---- what is shown (Part I §4.6) -------------------------------------------------------------------------


class Prompt(P.StdMessage, tag="prompt"):
    """``prompt {question, kind, about?, responders, observers, conversation, choices?}`` on ι. ``choices`` is written
    only when the asker gave them; absent, the kind's default applies (Part I §4.1), so a presenter that reads the
    shared ``Prompt`` still reads every question that names no choices of its own."""
    omit_defaults: ClassVar[tuple[str, ...]] = ("choices",)
    question: str
    responders: Any = None
    observers: Any = None
    kind: str = "question"
    about: Any = None
    conversation: Any = None
    choices: Any = None


class Show(P.StdMessage, tag="show"):
    """``show {text, observers, conversation}`` on the parent end: a one-way notice (``notify``, Part I §4.3)."""
    text: str
    observers: Any = None
    conversation: Any = None


# ---- what a request may say (Part I §4.1, §4.5): pure checks -------------------------------------------------

KINDS = ("question", "approve", "plan", "authorize")
DEFAULT_CHOICES: dict[str, list[str] | None] = {"question": None, "approve": ["approve", "deny"],
                                                "plan": ["approve", "deny"], "authorize": ["done", "deny"]}
ASK_FIELDS = frozenset({"op", "question", "kind", "about", "responders", "observers", "conversation", "choices"})
NOTIFY_FIELDS = frozenset({"op", "text", "observers", "conversation"})
APPROVE_FIELDS = frozenset({"tool", "binding", "operation", "revision", "input", "input_digest", "scope"})
STEP_FIELDS = frozenset({"tool", "reason", "binding", "operation", "revision", "scope", "range"})
REVISION = "1"  # of each operation (README §6): this file's contract
MAX_CHOICES, MAX_CHOICE_BYTES, MAX_NOTE_BYTES, MAX_STEPS, MAX_ONE_OF = 8, 64, 1024, 20, 16


def utf8(x: str) -> int:
    return len(x.encode("utf-8", "surrogatepass"))


def is_choices(c: Any) -> bool:
    """1 to 8 distinct non-empty strings, each at most 64 bytes."""
    return isinstance(c, list) and 1 <= len(c) <= MAX_CHOICES \
        and all(isinstance(x, str) and 0 < utf8(x) <= MAX_CHOICE_BYTES for x in c) and len(set(c)) == len(c)


def choices_of(req: dict) -> list[str] | None:
    """The answers a question allows: its own ``choices``, else its kind's; ``None``: any answer."""
    return req["choices"] if "choices" in req else DEFAULT_CHOICES[req.get("kind", "question")]


def fits(choices: list[str] | None, answer: Any) -> bool:
    """``answer`` is one a question with ``choices`` admits: any value with none, else ``{choice, note?}``."""
    if choices is None:
        return True
    return isinstance(answer, dict) and set(answer) in ({"choice"}, {"choice", "note"}) and answer["choice"] in choices \
        and ("note" not in answer or isinstance(answer["note"], str) and utf8(answer["note"]) <= MAX_NOTE_BYTES)


def digest(value: Any) -> str | None:
    """README §6's ``input_digest`` of ``value``: ``sha256:`` and the hex of its JCS form; ``None`` if it has none."""
    try:
        return "sha256:" + jcs.sha256(value)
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


def is_ask(req: dict) -> bool:
    kind = req.get("kind", "question")
    return set(req) <= ASK_FIELDS and isinstance(req.get("question"), str) and kind in KINDS \
        and is_about(kind, req.get("about")) and P.is_users(req.get("responders")) and P.is_users(req.get("observers")) \
        and isinstance(req.get("conversation"), str | None) and ("choices" not in req or is_choices(req["choices"]))


def is_notify(req: dict) -> bool:
    return set(req) <= NOTIFY_FIELDS and isinstance(req.get("text"), str) and P.is_users(req.get("observers")) \
        and isinstance(req.get("conversation"), str | None)


def described() -> dict:
    """``describe`` (Part I §4.4): the service's own constants."""
    return {"kinds": list(KINDS), "max_question_bytes": bounds.prompt(), "choices": True, "notify": True,
            "ops": {op: {"revision": REVISION} for op in ("ask", "notify", "describe")}}


# ---- the state (Part II §3) ------------------------------------------------------------------------------


class Phase(enum.Enum):
    OPEN = "open"
    STOPPING = "stopping"  # its presenter sent ``stop``
    ENDED = "ended"  # every end given back


class Question(State):
    """What an identity ι stands for: the call recorded under it."""
    via: Endpoint
    key: int | str
    withdrawn: bool = False  # its asker no longer waits


class Notice(State):
    """The notice owed on ι for a response read on it: at most one per ι (H12a)."""
    iota: Endpoint
    request: int | str
    said: dict  # ``{answer, by}``, the resolution; or ``{why}``, a response not admitted


class InteractionState(RecordState):
    omit_defaults = (*RecordState.omit_defaults, "questions", "notices", "phase")
    format: int = 3
    parent: Endpoint | None = None  # the end toward the presenter, fixed at creation
    questions: dict[Endpoint, Question] = {}  # by ι, as long as the call is recorded or ι is open
    notices: list[Notice] = []
    phase: Phase = Phase.OPEN


class UserInteraction(Recorded[InteractionState], StandardExecutor[InteractionState]):
    """One question to a person (SEL10). The commit of the intent allocates the question's identity ι: a channel made by
    ``duplicate`` across the parent end, whose far end the presenter receives with the prompt. A response read through
    ι, naming ι, by a user the recorded question admits, with an answer the question allows, resolves the call once.
    Nothing is invoked outside, so nothing is left to settle: a question withdrawn after it was shown is ``uncertain``."""

    type = "std.ui"
    OPS = frozenset({"ask", "notify", "describe"})
    INIT = ("parent",)
    HISTORY = (*Recorded.HISTORY, "questions")
    control_field = "phase"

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
        """H1, H1a, H2 (released), H3, H4; a call read on ι is no ask (R8)."""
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
        elif s.phase is not Phase.OPEN:
            self.answer_later(ctx, job, P.refused("ending"))                        # H1a: nothing is shown after ``stop``
        else:
            s.work.append(job)                                                      # H1

    @handle(P.Respond)
    def on_respond(self, ctx: HandlerContext[InteractionState], m: P.Respond) -> None:
        """H11–H13. SEL10's admission: the call recorded under ι is pending, its question admits the responder, and
        [new] the answer is one the question allows and fits in a question. Then ``intent`` becomes ``done``."""
        via = ctx.via
        assert via is not None  # a message came through an end
        s, q = ctx.state, ctx.state.questions.get(via)
        if q is None or not P.names_channel(via, m) or not P.is_key(m.request):
            s.strays += 1                                                           # H13
            return
        if any(n.iota == via for n in s.notices):
            ctx.defer()                     # H12a: until the notice owed on ι is written (by this activation's state function)
            return
        k = self.under(s, q)
        if k is None:                       # its result was released: T0 let the call go
            said = {"why": "unknown_prompt"}
        elif not P.may_respond(k.job.req, m.principal):
            said = {"why": "not_responder"}
        elif k.st is not St.INTENT:         # resolved already, or (unreachable: ι goes back only with nothing unread) withdrawn
            assert k.out is not None
            said = k.out["ok"] if P.outcome(k.out) == "ok" else {"why": "withdrawn"}
        elif bounds.size(m.answer) > bounds.prompt():
            said = {"why": "too_long"}
        elif not fits(choices_of(k.job.req), m.answer):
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
        elif s.phase is Phase.OPEN:         # H14
            for job in [j for j in s.work if self.entry(s, j) is None]:
                s.work.remove(job)
                self.answer_later(ctx, job, P.refused("ending"))
            ctx.enter(Phase.STOPPING)
        # H15: stopped already

    # ---- what it does (§5) ------------------------------------------------------------------------------

    @state(Phase.OPEN)
    def serve(self, ctx: TransitionContext[InteractionState]) -> None:
        self.steps(ctx)

    @state(Phase.STOPPING)
    def stopping(self, ctx: TransitionContext[InteractionState]) -> None:
        self.steps(ctx)
        if self.quiet(ctx) and not ctx.state.notices:
            self.give_back(ctx)             # C4
            ctx.enter(Phase.ENDED)

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[InteractionState]) -> None:
        if not ctx.view.endpoints:
            ctx.terminate()

    def steps(self, ctx: TransitionContext[InteractionState]) -> None:
        """§5.1 step 5, in order: owed replies (C0); each job (C1); notices (C2), before any ι is given back; then
        withdrawals, released entries, returned channels and pruned questions (C3, at return)."""
        s = ctx.state
        self.send_answers(ctx)
        self.keep_what_came(ctx)
        self.answer_known(ctx)                    # a notify or describe whose intent was committed and its answer not
        while s.work:
            job = s.work.pop(0)
            if not self.repeated(ctx, job):
                self.take(ctx, job)
            ctx.commit()
        self.send_notices(ctx)
        self.withdraw(ctx)
        self.drop_released(s)
        self.close_returned(ctx)
        s.questions = {iota: q for iota, q in s.questions.items() if ctx.owns(iota) or self.under(s, q)}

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
        if s.phase is not Phase.OPEN:       # H14 and H1a leave none: nothing is shown after ``stop``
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
            ctx.send(s.parent, Show(req["text"], req.get("observers"), req.get("conversation")))
            s.record.append(Kept(job))      # shown = recorded, as a question is (C1)
            ctx.commit()
            self.answer_known(ctx)                # C1': its ``ok`` (SEL4 T2: a non-repeatable result follows its intent)
        else:
            only = {f: None if (us := req.get(f)) is None else sorted(set(us)) for f in ("responders", "observers")}
            iota = ctx.duplicate(s.parent)
            ctx.send(iota, Prompt(req["question"], **only, kind=req.get("kind", "question"), about=req.get("about"),
                                  conversation=req.get("conversation"), choices=req.get("choices")))
            s.record.append(Kept(job))
            s.questions[iota] = Question(job.via, job.key)

    def answer_known(self, ctx: TransitionContext[InteractionState]) -> None:
        """Answers each ``notify`` and ``describe`` whose intent is recorded: a notice's ``show`` was written in the
        commit of its intent, and ``describe`` reads only constants, so its result is known."""
        for k in ctx.state.record:
            if k.st is St.INTENT and k.job.req["op"] != "ask":
                self.settle(ctx, k, P.ok() if k.job.req["op"] == "notify" else P.ok(described()))

    def withdraw(self, ctx: TransitionContext[InteractionState]) -> None:
        """Guard (d): the asker withdrew the question, or gave its end back (nobody waits for the answer, or can read
        one), or the service is stopped. ι goes back to the presenter through ι itself, which then holds both ends with
        nothing unread and takes the prompt as withdrawn. A response already written is read first, and resolves it
        instead. The entry stays ``UNCERTAIN`` (Formal's intent)."""
        s = ctx.state
        for iota, q in s.questions.items():
            k = self.under(s, q)
            if k is not None and k.st is St.INTENT and (q.withdrawn or s.phase is Phase.STOPPING or not self.there(ctx, q.via)) \
                    and ctx.owns(iota) and not ctx.view.unread(iota):
                ctx.transfer(iota, via=iota)
                self.settle(ctx, k, P.UNCERTAIN)

    def send_notices(self, ctx: TransitionContext[InteractionState]) -> None:
        """Each on its ι, once, in as many commits as they take (C2)."""
        s = ctx.state
        while s.notices:
            now = bounds.batch(bounds.size(s.to_value()), [bounds.size(n.to_value()) for n in s.notices])
            for n in s.notices[:now]:
                if ctx.owns(n.iota):
                    named = {"iota": P.ref(n.iota)["chan"], "request": n.request}
                    ctx.send(n.iota, P.NotAdmitted(**named, **n.said) if "why" in n.said else P.Resolved(**named, **n.said))
            s.notices = s.notices[now:]
            ctx.commit()

    @staticmethod
    def under(s: InteractionState, q: Question) -> Kept | None:
        return next((k for k in s.record if (k.job.via, k.job.key) == (q.via, q.key)), None)
