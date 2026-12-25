"""User Interaction (SEL10): questions to the session's user (SEL-03, interaction-lifecycle.md)."""

from __future__ import annotations

import enum

from entelia import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.record import Kept, Recorded, RecordState, St


class Phase(enum.Enum):
    OPEN = "open"
    STOPPING = "stopping"  # by its User executor, at the session's end
    ENDED = "ended"  # every end given back


class Question(State):
    """What an identity ι stands for: the call recorded under it."""
    via: Endpoint
    key: int | str
    withdrawn: bool = False  # its asker no longer waits (R4)


class Notice(State):
    """The reply to a response, to write on its ι (R2)."""
    iota: Endpoint
    request: int | str
    said: dict  # ``{answer, by}``, the resolution; or ``{why}``, a refusal


class InteractionState(RecordState):
    omit_defaults = (*RecordState.omit_defaults, "questions", "notices", "phase")
    format: int = 3
    parent: Endpoint | None = None  # the end toward the User executor
    questions: dict[Endpoint, Question] = {}  # by ι, as long as the call is recorded or ι is open
    notices: list[Notice] = []
    phase: Phase = Phase.OPEN


class UserInteraction(Recorded[InteractionState], StandardExecutor[InteractionState]):
    """A question to the session's user (SEL10). The commit of the intent allocates the request's identity
    ι: a channel made by ``dup`` across the end toward the User executor, which therefore receives
    the far end; the prompt is written on ι. A response read through ι, naming ι, by a user the
    recorded question admits (``mayRespond``) resolves the call once. Any other response changes
    nothing: one for a resolved call is told the resolution if its user is admitted; one by a user
    the question excludes is refused and told nothing more; one that names another channel, or
    comes on none of the service's ι, is counted as stray.

    Nothing is invoked, so H_NR is vacuous, and an unanswered question is no effect: it does not hold the end of the
    session; a notice does (I-12). Until it is answered, a repeated ``ask`` is told ``uncertain``."""

    type = "std.ui"
    OPS = frozenset({"ask"})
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
        return False                        # a question waits for a person: a copy meanwhile is told ``uncertain`` (``repeated``)

    def repeated(self, ctx: TransitionContext[InteractionState], job: Job) -> bool:
        k = self.entry(ctx.state, job)
        if k is not None and k.st is St.INTENT:
            self.reply(ctx, job, P.refused("conflict") if k.job != job else P.UNCERTAIN)
            return True
        return super().repeated(ctx, job)

    # ---- what arrives -----------------------------------------------------------------------------------

    @handle(P.Respond)
    def on_respond(self, ctx: HandlerContext[InteractionState], m: P.Respond) -> None:
        """SEL10's admission (``ResponseAdmitted``): the call recorded under ι is pending and its
        question admits the responder. Then its ``intent`` becomes ``done``."""
        via = ctx.via
        assert via is not None  # a message came through an end
        s, q = ctx.state, ctx.state.questions.get(via)
        if q is None or not P.names_channel(via, m) or not P.is_key(m.request):
            s.strays += 1
            return
        k = self.under(s, q)
        if k is None:  # its result was released: T0 let the call go
            said = {"why": "unknown_prompt"}
        elif not P.may_respond(k.job.req, m.principal):
            said = {"why": "not_responder"}
        else:
            if k.st is St.INTENT:
                k.st, k.out = St.DONE, P.ok({"answer": m.answer, "by": m.principal})
                self.answer_later(ctx, k.job, k.out)
            assert k.out is not None    # every state but INTENT has its answer
            said = k.out["ok"] if P.outcome(k.out) == "ok" else {"why": "withdrawn"}
        s.notices.append(Notice(via, m.request, said))

    @handle(P.Withdraw)
    def on_withdraw(self, ctx: HandlerContext[InteractionState], m: P.Withdraw) -> None:
        s, call = ctx.state, (ctx.via, m.key)
        for q in s.questions.values():
            if (q.via, q.key) == call:  # a settled call is left as it is
                q.withdrawn = True
                return
        for job in [j for j in s.work if (j.via, j.key) == call]:
            s.work.remove(job)          # read, and shown to nobody yet
            self.answer_later(ctx, job, P.refused("withdrawn"))
            return
        if any(P.is_call(c) and c.key == m.key for c in ctx.view.messages(ctx.via, P.Call)):
            ctx.defer()                 # its question is still unread

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[InteractionState], m: P.Stop) -> None:
        if ctx.via != ctx.state.parent:
            ctx.defer()
        elif ctx.state.phase is Phase.OPEN:
            ctx.enter(Phase.STOPPING)

    # ---- what it does -----------------------------------------------------------------------------------

    @state(Phase.OPEN)
    def serve(self, ctx: TransitionContext[InteractionState]) -> None:
        s = ctx.state
        self.send_answers(ctx)
        self.keep_what_came(ctx)
        while s.work:
            job = s.work.pop(0)
            if not self.repeated(ctx, job):
                self.ask(ctx, job)
            ctx.commit()
        self.send_notices(ctx)              # before ι is given away
        self.withdraw(ctx)
        self.drop_released(s)
        self.release_keys(ctx)
        self.close_returned(ctx)
        s.questions = {iota: q for iota, q in s.questions.items() if ctx.owns(iota) or self.under(s, q)}

    @state(Phase.STOPPING)
    def stopping(self, ctx: TransitionContext[InteractionState]) -> None:
        self.serve(ctx)
        if self.quiet(ctx) and not ctx.state.notices:
            self.give_back(ctx)
            ctx.enter(Phase.ENDED)

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[InteractionState]) -> None:
        if not ctx.view.endpoints:
            ctx.terminate()

    def ask(self, ctx: TransitionContext[InteractionState], job: Job) -> None:
        s, req = ctx.state, job.req
        question, conversation = req.get("question"), req.get("conversation")
        kind, about = req.get("kind", "question"), req.get("about")
        only = {f: req.get(f) for f in ("responders", "observers")}
        if not isinstance(question, str) or not ctx.owns(s.parent) or not all(map(P.is_users, only.values())) \
                or not P.is_about(kind, about) or not isinstance(conversation, str | None):
            self.reply(ctx, job, P.refused("bad_request"))
            return
        if bounds.size(req) > bounds.prompt():
            self.reply(ctx, job, P.refused("too_long"))
            return
        assert s.parent is not None         # ctx.owns(s.parent) above
        iota = ctx.duplicate(s.parent)
        ctx.send(iota, P.Prompt(question, **{f: None if us is None else sorted(set(us)) for f, us in only.items()},
                                kind=kind, about=about, conversation=conversation))
        s.record.append(Kept(job))
        s.questions[iota] = Question(job.via, job.key)

    def withdraw(self, ctx: TransitionContext[InteractionState]) -> None:
        """R4: the asker withdrew the question, or gave its end back (C6.5: nobody waits for the answer, or can read
        one), or the service is stopped. ι goes back to the User executor through ι itself, which then holds both ends with
        nothing unread and withdraws the prompt. A response already written is read first, and resolves it instead.
        The entry stays (T3: it is Formal's intent)."""
        s = ctx.state
        for iota, q in s.questions.items():
            k = self.under(s, q)
            if k is not None and k.st is St.INTENT and (q.withdrawn or s.phase is Phase.STOPPING or not self.there(ctx, q.via)) \
                    and ctx.owns(iota) and not ctx.view.unread(iota):
                ctx.transfer(iota, via=iota)
                self.settle(ctx, k, P.UNCERTAIN)

    def send_notices(self, ctx: TransitionContext[InteractionState]) -> None:
        """Each on its ι, once; a resolution while its call is recorded (``Announced``)."""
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
