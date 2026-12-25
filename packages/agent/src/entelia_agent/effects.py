"""Effects of unknown outcome (docs/spec/agent.md §5.6a; proposals/external-effects.md X4): told, settled once, and never
repeated by us.

A ``resolve`` says what happened. The Tool is asked whether that can be said; **the commit that answers is the decision**
(C-c); then the Tool's ledger is told, until it has it. Until then the effect stays in ``uncertain``, so the same call is
not made again. Nothing is repeated by a resolution: after it the Model may make a new call, with a new key.

With its last answer an Agent also gives the right to settle what is left: for each Tool a channel that can do only that.
One other executor gets them, whoever got that answer (``heir``). It asks for what did not fit (``unresolved``), and the
Agent does not end before it has them all. If it is gone, or a Tool gives no such channel, the effects stay unsettled in
the Tool's ledger, and are the operator's to settle."""

from __future__ import annotations

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, TransitionContext
from entelia_std import bounds, resolution
from entelia_std import protocol as P
from entelia_std.keyed import Job, Service

from . import harness
from .context import tell
from .state import AgentState, For, Phase, Unknown, outstanding

SETTLED_KEPT = 64                           # settled effects remembered, to say ``already_resolved``; after that: ``unknown_effect``


def room() -> int:
    """What the unknown effects may take of an answer. Its reader keeps a list of them too: the text has half of
    ``bounds.answer``, they a quarter, and that list a quarter."""
    return bounds.answer() // 4


class Effects(Service[AgentState]):
    @staticmethod
    def unknown(s: AgentState, call_id: str) -> Unknown | None:
        return next((u for u in s.uncertain if u.call_id == call_id), None)

    # ---- said what happened -----------------------------------------------------------------------------------------

    def resolve_asked(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s, req = ctx.state, job.req
        if not resolution.well_formed(req) or not isinstance(req.get("by"), str) or bounds.size(req) > bounds.RESOLUTION - bounds.SMALL:
            return self.answer_later(ctx, job, P.refused("bad_request"))
        u = self.unknown(s, req["call_id"])
        if req["call_id"] in s.settled or u is not None and u.decision is not None:
            return self.answer_later(ctx, job, P.refused("already_resolved"))
        if u is None:
            return self.answer_later(ctx, job, P.refused("unknown_effect"))
        if s.closer is not None or s.phase is Phase.CLOSING:
            return self.answer_later(ctx, job, P.refused("closed"))
        if u.asked is not None:
            return ctx.defer()              # it waits for the decision being made
        u.asked = job

    def settle_effects(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        for u in self.paced(ctx, [u for u in s.uncertain if u.asked is not None or u.decision is not None and u.unrecorded is None],
                            lambda u: bounds.RESOLUTION):
            end = u.end or s.tools.get(u.service)
            assert u.call_id is not None, "only an effect with a name can be resolved"
            if end is None or not ctx.owns(end):
                if u.asked is not None:
                    job, u.asked = u.asked, None
                    self.reply(ctx, job, P.refused("no_service"))
            elif u.decision is not None:
                if not outstanding(s, For.RECORD, u.call_id):
                    self.call(ctx, end, {"op": "record_resolution", "call_id": u.call_id, "resolution": u.decision}, For.RECORD, u.call_id)
            elif u.asked is not None and not outstanding(s, For.CHECK, u.call_id):
                self.call(ctx, end, {"op": "check_effect", "call_id": u.call_id, "disposition": u.asked.req["disposition"],
                                     "evidence": u.asked.req.get("evidence")}, For.CHECK, u.call_id)

    def checked(self, ctx: HandlerContext[AgentState], call_id: str, out: dict) -> None:
        s, u = ctx.state, self.unknown(ctx.state, call_id)
        assert u is not None and u.asked is not None, "nothing settles it while it is looked at"
        job, u.asked = u.asked, None
        got = resolution.looked_up(out)
        if not got.get("allowed"):
            if got["why"] == "already_resolved":        # e.g. in a history a restore removed: that decision stands
                self.note_settled(s, u)
            return self.answer_later(ctx, job, P.refused(got["why"]))
        u.decision = resolution.decide([call_id, P.ref(job.via), job.key], job.req, got)
        tell(s, "user", resolves=call_id, text=harness.resolution_note(u, u.decision, got.get("result")))
        self.answer_later(ctx, job, P.ok({"resolution": u.decision}))

    def recorded(self, s: AgentState, call_id: str, out: dict) -> None:
        """The ledger has it: the effect is settled. Refused, the decision stays, and the call stays blocked."""
        u = self.unknown(s, call_id)
        assert u is not None and u.decision is not None
        if P.outcome(out) == "ok" or out == P.refused("already_resolved"):
            self.note_settled(s, u)
        else:                               # its texts go: the transcript has them
            u.unrecorded = str(out.get("refused", P.outcome(out)))
            u.decision = {k: v for k, v in u.decision.items() if k not in ("evidence", "note")}

    @staticmethod
    def note_settled(s: AgentState, u: Unknown) -> None:
        s.uncertain.remove(u)
        s.settled = [*s.settled, u.call_id or ""][-SETTLED_KEPT:]

    # ---- told, and handed over --------------------------------------------------------------------------------------

    @staticmethod
    def untold(s: AgentState, last: bool) -> list[Unknown]:
        return [u for u in s.uncertain if not u.reported or last and u.end is not None and not u.given]

    def tell_user(self, ctx: TransitionContext[AgentState], job: Job, said: dict, last: bool = False) -> None:
        """Answers ``said``, with the effects of unknown outcome not told yet; the ``last`` answer also gives the channels to
        settle them. Each is at least named; its request is left out where it has no room. What does not fit at all is told
        with the next answer, and in the last one counted (``more``). Told and given is only what is in a message that is
        sent, in the same commit."""
        s, left = ctx.state, room()
        if not self.there(ctx, job.via):
            return
        page: list[tuple[Unknown, dict | None]] = []
        ends: dict[Endpoint, list[str]] = {}
        untold = self.untold(s, last)
        for u in untold:
            name = None if u.reported else {"tool": u.service, **({"call_id": u.call_id} if u.call_id else {}), **({"digest": u.digest} if last else {})}
            end = u.end if last and not u.given else None
            cost = (bounds.size(name) + 1 if name else 0) + (bounds.size([u.call_id, P.ref(end)]) + 16 if end else 0)
            if cost > left:
                break
            left -= cost
            page.append((u, name))
            if end is not None and u.call_id:
                ends.setdefault(end, []).append(u.call_id)
        for u, name in page:
            if name is not None and (cost := bounds.size({"req": u.req})) <= left:
                name["req"], left = u.req, left - cost
        out = dict(said)
        if named := [name for _, name in page if name is not None]:
            out["uncertain"] = named
        if ends:
            out["resolvers"] = [{"ep": P.ref(e), "calls": calls} for e, calls in ends.items()]
        if last and len(page) < len(untold):
            out["more"] = len(untold) - len(page)
        for end in ends:
            if ctx.owns(end):               # else an answer before gave it, for others of its calls
                ctx.transfer(end, via=job.via)
        self.reply(ctx, job, P.ok(out))
        for u, _ in page:
            u.reported, u.given = True, u.given or last and u.end is not None
        if last:
            s.heir = job.via

    def resolvers_here(self, ctx: TransitionContext[AgentState]) -> bool:
        """Asks each Tool for a channel that can only check and settle our unknown effects there. ``True``: there is nothing
        to wait for. One that a subagent gave us is given on as it is."""
        s = ctx.state
        due: dict[str, list[Unknown]] = {}
        for u in s.uncertain:
            if u.end is None and not u.asked_end and u.call_id and u.unrecorded is None and self.here(ctx, u.service):
                due.setdefault(u.service, []).append(u)
        for service, us in due.items():
            for u in us:
                u.asked_end = True
            self.call(ctx, s.tools[service], {"op": "resolver", "calls": [u.call_id for u in us], "rights": ["check", "settle"]},
                      For.RESOLVER, service)
        return not outstanding(s, For.RESOLVER)

    def here(self, ctx: TransitionContext[AgentState], service: str) -> bool:
        end = ctx.state.tools.get(service)
        return end is not None and self.there(ctx, end)

    @staticmethod
    def resolver_given(ctx: HandlerContext[AgentState], calls: list[str], out: dict) -> None:
        """A Tool that refuses leaves them to the operator, as its ledger has them."""
        end = P.ep(P.ok_end(out))
        if ctx.owns(end):
            for u in ctx.state.uncertain:
                if u.call_id in calls:
                    u.end = end
