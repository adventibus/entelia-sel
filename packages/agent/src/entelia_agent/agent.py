"""The General Agent (SEL13, SEL14; docs/spec/agent.md): one long-lived Agent per conversation.

Its only interaction is through Engine steps, every external one a call to a service (H_pure, H_svc). Its control state is
the conversation's: ``STARTING → IDLE ⇄ WORKING``, any of them ``→ CLOSING → ENDED``. What outlasts a turn is in tables,
moved on in every phase by ``tend``: what it looks for (``discovery``), the transcript (``context``), the Model's calls
(``tools``), subagents (``children``) and effects of unknown outcome (``effects``). ``harness`` is pure: what the Model is
told, how its answer is read, and the catalog of tools built from service descriptions.

**Model selection** (SEL16's two patterns): an existing Model service by its name in the environment registry
(``{"mode": "service", "name": "model"}``, the default), or a new Model from a provider found there
(``{"mode": "provision", "provider": name, "def": {...}}``)."""

from __future__ import annotations

import logging

from entelia.standard import HandlerContext, StandardExecutor, TransitionContext, state
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Job, Pending, Service, mentioned

from . import harness
from .children import Children
from .context import Context, archiving, compactable, crowded, freeing, overfull, tell
from .discovery import Discovery, prepared
from .effects import Effects
from .harness import LIMITS, limits
from .state import AgentState, For, Phase, Stage, Status, Turn, environment, outstanding
from .tools import Tools, roomy, stop_turn

log = logging.getLogger("entelia_agent")

MODEL_SOURCE = {"oneOf": [
    {"type": "object", "properties": {"mode": {"const": "service"}, "name": {"type": "string", "maxLength": 128}},
     "required": ["mode", "name"], "additionalProperties": False},
    {"type": "object", "properties": {"mode": {"const": "provision"}, "provider": {"type": "string", "maxLength": 128}, "def": {"type": "object"}},
     "required": ["mode", "provider", "def"], "additionalProperties": False}]}
LIMITS_SCHEMA = {"type": "object", "additionalProperties": False,
                 "properties": {k: {"type": "integer", "minimum": 0, "maximum": 1000000} for k in LIMITS}}
TOOL_NAMES = {"type": "array", "maxItems": 64, "items": {"type": "string", "maxLength": 128}}
MESSAGES = ("message", "task", "refresh")   # served one at a time, in the order they were accepted
WAITING = 32                                # requests read and not answered yet, at most


class Agent(Discovery, Context, Tools, Children, Effects, Service[AgentState], StandardExecutor[AgentState]):
    type = "std.agent"
    control_field = "phase"
    OPS = frozenset({*MESSAGES, "stop", "close", "resolve", "unresolved"})
    INIT = ("model_source", "tools", "descs", "home", "skills", "limits", "once", "stream", "approve", "preapproved", "env")
    PARAMS = {"model_source": MODEL_SOURCE, "limits": LIMITS_SCHEMA, "once": {"type": "boolean"}, "approve": TOOL_NAMES, "preapproved": TOOL_NAMES}
    PARAM_SCHEMAS = {"env": P.ENV_SCHEMA}
    LIMIT = staticmethod(bounds.state)
    HISTORY = ("links", "heir", "tools", "env")

    # ---- its states -------------------------------------------------------------------------------------------------

    def check(self, before: AgentState | None, after: AgentState) -> bool:
        s, t = after, after.turn
        if before is None:
            return super().check(None, s) and P.env_kind(s.env) != "invalid"
        new = [c for k, c in s.calls.items() if k not in before.calls]
        called = {c["id"] for e in s.events if e["kind"] == "assistant" for c in e["calls"]}
        return (s.phase is Phase.WORKING) == (t is not None) \
            and (before.phase not in (Phase.CLOSING, Phase.ENDED) or s.phase in (Phase.CLOSING, Phase.ENDED)) \
            and sum(c.purpose == For.INFER for c in s.calls.values()) <= 1 and sum(c.purpose == For.SUMMARY for c in s.calls.values()) <= 1 \
            and (prepared(s) or all(c.purpose != For.INFER for c in new)) \
            and sorted(c.about for c in s.calls.values() if c.purpose == For.INVOKE) == sorted(n for n, w in s.work.items() if w.status is Status.SENT) \
            and (t is None or not t.stopped or all(w.status in (Status.SENT, Status.DELEGATED) for w in s.work.values() if w.turn == t.seq)) \
            and s.summary_through <= s.archived_through and all(e["seq"] > s.summary_through for e in s.events) \
            and all(e["cid"] in called for e in s.events if e["kind"] == "result") \
            and {u.call_id for u in before.uncertain if u.call_id} <= {*s.settled, *(u.call_id for u in s.uncertain)}

    def waiting(self, s: AgentState) -> list:
        one = (s.refresh, s.turn.job if s.turn is not None else None, s.closer, *(u.asked for u in s.uncertain))
        return [*s.answers, *s.inbox, *s.askers, *(j for j in one if j is not None)]

    def room(self, req: dict) -> int:
        """A ``resolve`` is kept four times over: as asked, as decided, in the transcript, and in its answer."""
        return bounds.SMALL + {"resolve": 4 * bounds.RESOLUTION, "stop": 0}.get(req["op"], bounds.answer())

    def full(self, s: AgentState, req: dict) -> bool:
        return len(self.waiting(s)) >= WAITING or self.taken(s, req) > self.LIMIT()

    def needs(self, s: AgentState) -> set:
        jobs = [j for j in self.waiting(s) if isinstance(j, Job)]
        needed = super().needs(s) | {j.via for j in jobs} | mentioned([j.req for j in jobs]) | {u.end for u in s.uncertain if not u.given} \
            | {e for c in s.children.values() for e in (c.end, c.files, c.auth, c.registry)}
        return needed if s.phase is Phase.CLOSING else needed | {*s.tools.values(), *mentioned(s.env)}

    def closed(self, s: AgentState, ends: set) -> None:
        super().closed(s, ends)
        s.tools = {n: e for n, e in s.tools.items() if e not in ends}
        if s.heir in ends:
            s.heir = None

    # ---- what is asked ----------------------------------------------------------------------------------------------

    def asked(self, ctx: HandlerContext[AgentState], job: Job) -> None:
        s, req = ctx.state, job.req
        match req["op"]:
            case "stop":
                self.answer_later(ctx, job, P.ok({"stopped": self.stop(ctx, "stopped")}))
            case "resolve":
                self.resolve_asked(ctx, job)
            case "unresolved" if s.heir is None or s.heir != ctx.via:
                self.answer_later(ctx, job, P.refused("not_yours"))
            case "unresolved":
                s.askers.append(job)
            case "close" if s.closer is not None or s.phase is Phase.CLOSING and not s.once:
                self.answer_later(ctx, job, P.refused("closing"))
            case "close":                   # answered last, when everything it holds is returned
                self.stop(ctx, "closed")
                s.closer = job
                for x in s.started:         # whatever is still started, of any turn
                    x.due = True
            case _ if (why := self.turned_down(s, req)) is not None:
                if req["op"] == "task" and s.turn is None and not s.inbox:
                    s.once = s.answered = True      # the one task it would have had: it ends
                self.answer_later(ctx, job, P.refused(why))
            case op:
                if op == "task":
                    self.take_task(ctx, req)
                s.inbox.append(job)

    @staticmethod
    def turned_down(s: AgentState, req: dict) -> str | None:
        lim = limits(s)
        if req["op"] != "refresh" and not isinstance(req.get("text"), str):
            return "bad_request"
        if s.closer is not None or s.phase is Phase.CLOSING:
            return "closed"
        if req["op"] != "refresh" and len(req["text"]) > lim["message_chars"]:
            return "too_long"
        # backpressure: what is accepted leaves room for what serving it takes
        return "busy" if len(s.inbox) >= lim["inbox"] or bounds.size(s.to_value()) + bounds.size(req) > bounds.state() // 2 else None

    @staticmethod
    def take_task(ctx: HandlerContext[AgentState], req: dict) -> None:
        """It makes the conversation one-shot; a parent's also gives the ends it transferred with it."""
        s, given, descs, allow = ctx.state, req.get("tools"), req.get("descs"), req.get("allow")
        s.once = True
        if isinstance(given, dict):
            s.tools |= {n: e for n, r in given.items() if ctx.owns(e := P.ep(r))}
        if isinstance(descs, dict):
            s.descs = {**s.descs, **{n: d for n, d in descs.items() if isinstance(d, dict)}}
        if isinstance(allow, list):
            s.allow = [n for n in allow if isinstance(n, str)]

    def stop(self, ctx: HandlerContext[AgentState], why: str) -> bool:
        s = ctx.state
        if s.refresh is not None:
            self.answer_later(ctx, s.refresh, P.refused(why))
            s.refresh = None
            return True
        return stop_turn(s, why)

    # ---- answers, by what was asked ---------------------------------------------------------------------------------

    def answered(self, ctx: HandlerContext[AgentState], key: int, call: Pending, out: dict) -> None:
        s, about = ctx.state, call.about
        match call.purpose:
            case For.LOOKUP:
                self.looked_up(ctx, about, out)
            case For.MODEL:
                self.model_made(ctx, out)
            case For.LIST:
                self.listed(s, out)
            case For.TOOLS:
                self.tools_listed(s, about, out)
            case For.SKILLS:
                self.skills_listed(s, out)
            case For.SKILL:
                self.skill_read(s, about, call.req["path"], out)
            case For.ARCHIVE:
                self.archived(s, int(about), out)
            case For.SUMMARY:
                self.summarized(s, int(about), out)
            case For.INFER if s.turn is not None and str(s.turn.seq) == about and s.turn.end is None:
                self.inferred(s, out)       # else its turn is over: nobody thinks about it any more
            case For.APPROVE:
                self.approved(s, about, out)
            case For.AUTHORIZE:
                self.consented(s, about, out)
            case For.CREDENTIAL:
                self.credential(s, about, out)
            case For.INVOKE:
                self.invoked(s, key, about, out)
            case For.STOP_STARTED:
                self.stop_answered(s, about, call.req, out)
            case For.PROVISION | For.NARROW | For.DERIVE | For.TASK | For.REST:
                self.child_answered(ctx, about, out)
            case For.RESOLVER:
                self.resolver_given(ctx, call.req["calls"], out)
            case For.CHECK:
                self.checked(ctx, about, out)
            case For.RECORD:
                self.recorded(s, about, out)
        s.withdrawn = [k for k in s.withdrawn if k != key]

    def inferred(self, s: AgentState, out: dict) -> None:
        """The Model's answer: calls to make, or the turn's end."""
        a, t, most = harness.answer(out), s.running, limits(s)["turn_tool_calls"]
        if "end" in a:
            t.end = a["end"]
            return
        calls = [{"id": f"c{s.next_seq}_{i}", "name": c["name"], "input": c["input"]} for i, c in enumerate(a["calls"])]
        tell(s, "assistant", text=a["text"], calls=calls)
        if t.calls + len(calls) > most:
            for c in calls:                 # each has its result: a round without is never whole, and could not be compacted
                tell(s, "result", cid=c["id"], content=P.refused("not_run"))
            t.end = f"stopped after {most} tool calls"
            return
        t.calls += len(calls)
        tools = harness.catalog(s)
        for c in calls:
            self.plan(s, c, tools.get(c["name"]))

    # ---- what it does -----------------------------------------------------------------------------------------------

    def tend(self, ctx: TransitionContext[AgentState]) -> None:
        """What goes on whatever the conversation does."""
        closing = ctx.state.phase is Phase.CLOSING
        if not closing:
            self.discover(ctx)
        self.withdraw(ctx)
        self.stop_started(ctx)
        self.advance_children(ctx)
        self.settle_effects(ctx)
        self.archive(ctx)
        if not closing:
            self.compact(ctx)
        super().tend(ctx)

    @state(Phase.STARTING)
    def start(self, ctx: TransitionContext[AgentState]) -> None:
        """``InitReady`` = EnvReady ∧ WorkspaceReady ∧ ModelReady ∧ DiscoveryReady; or it failed, and every message is
        refused. Also between turns, for a ``refresh``: the ends already held stay, and nothing is inferred until then."""
        s = ctx.state
        self.tend(ctx)
        if s.closer is not None or s.once and s.answered:
            return ctx.enter(Phase.CLOSING)
        if s.failed is None and s.inbox and prepared(s) and "workspace" not in s.tools:
            s.failed = "no workspace"       # neither the creation nor a task gave one
        if s.failed is None and not (prepared(s) and ctx.owns(s.tools.get("workspace"))):
            return
        if s.refresh is not None:
            job, s.refresh = s.refresh, None
            found = {"services": sorted(s.services), "tools": sorted(harness.catalog(s)), "skills": sorted(k["name"] for k in s.skill_index)}
            self.reply(ctx, job, bounds.fit(P.ok(found), bounds.answer(), ran=True))
        ctx.enter(Phase.IDLE)

    @state(Phase.IDLE)
    def idle(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        self.tend(ctx)
        while s.inbox and s.closer is None:
            job = s.inbox[0]
            if s.failed is not None:
                self.turn_away(ctx, f"init_failed: {s.failed}")
            elif job.req["op"] == "refresh":
                s.refresh = s.inbox.pop(0)
                s.found, s.services, s.mcp, s.skill_index, s.missing, s.skills_more = {}, {}, {}, [], {}, 0
                return ctx.enter(Phase.STARTING)
            elif overfull(s) and freeing(s):
                return                      # nothing more can be held until it has
            else:
                for e in s.events:          # an archive the Workspace refused is tried again, and so is a summary
                    if e["arch"] == "failed":
                        e["arch"] = "new"
                s.compact_failed = -2
                if not overfull(s):
                    s.turn = Turn(s.inbox.pop(0), s.next_seq)
                    tell(s, "user", text=job.req["text"])
                    return ctx.enter(Phase.WORKING)
                self.turn_away(ctx, "context_full")
        if s.closer is not None or s.once and s.answered:
            ctx.enter(Phase.CLOSING)

    def turn_away(self, ctx: TransitionContext[AgentState], why: str) -> None:
        s = ctx.state
        self.reply(ctx, s.inbox.pop(0), P.refused(why))
        s.answered = s.answered or s.once
        ctx.commit()

    @state(Phase.WORKING)
    def work(self, ctx: TransitionContext[AgentState]) -> None:
        s = ctx.state
        self.tend(ctx)
        self.work_on(ctx)
        if s.running.end is None and not self.busy(s):
            self.think(ctx)
        if s.running.end is not None:
            self.answer_turn(ctx)

    @staticmethod
    def busy(s: AgentState) -> bool:
        """Something of the turn is outstanding: a call, an inference or a summary."""
        return any(w.turn == s.running.seq for w in s.work.values()) or outstanding(s, For.INFER) or outstanding(s, For.SUMMARY)

    def think(self, ctx: TransitionContext[AgentState]) -> None:
        """The complete request (system, skills, tool schemas, summary, window) goes to the Model, if it is within its
        budget; while something can still bring it there, it waits."""
        s, t, most = ctx.state, ctx.state.running, limits(ctx.state)["turn_inferences"]
        if compactable(s) or crowded(s) and archiving(s):
            return
        if not (harness.fits(s) and roomy(s)):
            if not archiving(s):
                t.end = "the context is full"
        elif t.inferences >= most:
            t.end = f"stopped after {most} inference steps"
        elif ctx.owns(s.tools.get("model")):
            t.inferences += 1
            # its deltas may be shown as they come: never committed, the answer is
            self.call(ctx, s.tools["model"], {**harness.request(s), **({"stream": {"ref": s.stream, "turn": t.seq}} if s.stream else {})},
                      For.INFER, str(t.seq))

    def answer_turn(self, ctx: TransitionContext[AgentState]) -> None:
        """Its final text, or why it ended, with every effect of unknown outcome not told yet. A one-shot Agent answers once:
        with what became of everything it had sent, and with the right to settle what nobody knows."""
        s, t = ctx.state, ctx.state.running
        assert t.end is not None
        if s.once and (s.work or outstanding(s, For.STOP_STARTED) or any(c.stage is not Stage.RETURN for c in s.children.values())
                       or not self.resolvers_here(ctx)):
            return
        if t.stopped:
            ctx.commit()                    # the Model may have answered in the same commit: the stop came first, on record
        tell(s, "answer", text=t.end)
        said: dict = {"text": t.end}
        if bounds.size(t.end) > bounds.answer() // 2:   # its reader commits it too: the whole is in the transcript
            kept = bounds.cut(t.end, bounds.answer() // 2)
            said = {"text": kept, "truncated": {"chars": len(t.end), "kept": len(kept)}}
        s.turn = None
        self.tell_user(ctx, t.job, said, last=s.once)
        s.answered = s.once
        ctx.enter(Phase.CLOSING if s.once else Phase.IDLE)

    @state(Phase.CLOSING)
    def closing(self, ctx: TransitionContext[AgentState]) -> None:
        """When nothing it began is left: the last answers, the leave notice (SEL5.4), and every end to the owner of its
        other end (C6.5)."""
        s = ctx.state
        self.tend(ctx)
        for job in s.inbox:
            self.reply(ctx, job, P.refused("closed"))
        s.inbox = []
        if s.work or s.children or any(x.due for x in s.started if self.here(ctx, x.service)) \
                or any(u.asked is not None or u.decision is not None and u.unrecorded is None for u in s.uncertain) \
                or archiving(s) or not self.quiet(ctx) or not self.resolvers_here(ctx):
            return
        for job in [*([s.closer] if s.closer is not None else []), *s.askers]:
            if s.heir is None or s.heir == job.via or not self.there(ctx, s.heir):
                self.tell_user(ctx, job, {}, last=True)
            else:                           # someone else has had the last answer, and gets the rest of it
                self.reply(ctx, job, P.ok())
        s.closer, s.askers = None, []
        if left := self.untold(s, last=True):
            if s.heir is not None and self.there(ctx, s.heir):
                return                      # it asks for them; until then they are kept here
            log.warning("%s: nobody is there to tell of %d effects of unknown outcome; the operator has them in the ledger: %s",
                        self.type, len(left), [u.call_id for u in left])
        env = environment(s)
        if s.joined and env is not None and self.there(ctx, env):
            ctx.send(env, P.Leave())
        self.give_back(ctx)
        ctx.enter(Phase.ENDED)

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[AgentState]) -> None:
        if not ctx.view.endpoints:
            ctx.terminate()
