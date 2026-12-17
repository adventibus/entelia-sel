"""The Agent (SEL13): a conversation, and the work it has others do.

The **control state** is the conversation's. **Work** and **children** live in tables of their own, because they
outlast it: a turn may end (Stop, Close) while a Tool still runs or a subagent is being made. ``tend`` moves
them on in every control state until they are settled.

What comes back late stays with the turn that asked: its event carries that ``turn`` and ``late``, and nothing
of the present turn changes. An effect nobody can vouch for is told to the user with the next answer,
whichever that is, the answer to ``close`` included.

With its last answer an Agent also gives the right to settle them: for each Tool a channel that can do only that.
One other executor gets them, whoever got that answer (``heir``): it asks for what did not fit (``unresolved``), and
nobody else is given any. The Agent does not end before it has them all. If it is gone, or a Tool gives no such
channel, the effects stay unsettled in the Tool's ledger and are the operator's to settle."""
import enum
import logging

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state
from entelia_agent.harness import APPROVED, UNCERTAIN_NOTE, answer as read_answer, call_question, effect_digest, resolution_note
from entelia_agent.resolution import RETRY
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.jcs import sha256

import harness                              # the prompt, the catalog: pure functions, as today
from entelia_std.keyed import Job, Service, ServiceState, mentioned

INFERENCES, PARALLEL, CHILDREN = 50, 8, 4
UNRESOLVED = 64                             # effects of unknown outcome: at the limit no tool is invoked


class Phase(enum.Enum):                     # of the conversation; what runs at once is in tables
    STARTING = "starting"
    IDLE = "idle"
    THINKING = "thinking"                   # the Model's turn
    ACTING = "acting"                       # the tools'
    CLOSING = "closing"
    ENDED = "ended"


class For:                                  # why we asked someone
    SETUP = "setup"
    MODEL = "model"
    APPROVAL = "approval"
    TOOL = "tool"
    CHILD = "child"
    TOLD = "told"
    CHECK = "check"
    RECORD = "record"
    RESOLVER = "resolver"
    REST = "rest"


class Status(enum.Enum):
    UNAPPROVED = "unapproved"
    ASKED = "asked"
    READY = "ready"
    SENT = "sent"
    DELEGATED = "delegated"


class Work(State):                          # one call the Model made, until its result
    cid: str
    turn: int
    tool: str
    service: str
    req: dict
    status: Status


class Step(enum.Enum):
    PROVISION = "provision"
    NARROW = "narrow"
    START = "start"
    RUN = "run"
    REST = "rest"                           # it answered, and has more unknown effects to tell
    RETURN = "return"                       # it answered, or was told to end: its end comes back


class Child(State):
    task: str
    prefix: str
    write: bool
    step: Step = Step.PROVISION
    waiting: bool = False                   # for the answer that moves ``step`` on
    stop: bool = False
    end: Endpoint | None = None
    files: Endpoint | None = None
    registry: Endpoint | None = None


class Turn(State):
    seq: int
    job: Job
    inferences: int = 0
    asked: bool = False
    stopped: bool = False
    end: str | None = None


class Unknown(State):
    """An effect whose outcome nobody told us. It stays until a person says what happened, the Tool finds
    that this can be said, and the Tool's ledger has it."""
    service: str
    req: dict
    digest: str
    call_id: str | None = None
    reported: bool = False
    asked: Job | None = None                # the ``resolve`` being looked at
    decision: dict | None = None            # ours, once committed; then the ledger is told
    end: Endpoint | None = None             # a resolver of its Tool; without one, the Tool's own channel
    asked_end: bool = False
    given: bool = False                     # ``end``, with our last answer: it is not ours to settle any more


class AgentState(ServiceState):
    format: int = 3
    phase: Phase = Phase.STARTING
    env_from: Endpoint | None = None        # the creator's channel, until it gave the environment
    env: Endpoint | None = None
    listed: bool = False
    services: dict = {}
    tools: dict[str, Endpoint] = {}
    approve: list[str] = []
    once: bool = False
    inbox: list[Job] = []
    turn: Turn | None = None
    turns: int = 0
    events: list[dict] = []
    next_event: int = 0
    work: dict[str, Work] = {}
    children: dict[str, Child] = {}
    uncertain: list[Unknown] = []
    closer: Job | None = None
    askers: list[Job] = []                  # ``unresolved``, not answered yet
    heir: Endpoint | None = None            # who got the last answer

    @property
    def running(self) -> Turn:
        assert self.turn is not None, "only while a turn runs"
        return self.turn


class Agent(Service[AgentState], StandardExecutor[AgentState]):
    type = "std.agent"
    control_field = "phase"
    OPS = frozenset({"message", "task", "stop", "close", "resolve", "unresolved"})
    HISTORY = ("links", "heir")

    # ---- the conversation ---------------------------------------------------------------------
    def asked(self, ctx: HandlerContext[AgentState], job):
        s, req = ctx.state, job.req
        closing = s.closer is not None or ctx.control in (Phase.CLOSING, Phase.ENDED)
        match req["op"]:
            case "stop":
                self.answer_later(ctx, job, P.ok({"stopped": self.stop_turn(s, "stopped")}))
            case "resolve":
                self.resolve_asked(ctx, job)
            case "unresolved" if s.heir != ctx.via:
                self.answer_later(ctx, job, P.refused("not_yours"))
            case "unresolved":
                s.askers.append(job)
            case "close" if not closing:
                s.closer = job              # answered last
                self.stop_turn(s, "closed")
            case _ if closing:
                self.answer_later(ctx, job, P.refused("closed"))
            case _ if not isinstance(req.get("text"), str):
                self.answer_later(ctx, job, P.refused("bad_request"))
            case _:
                if req["op"] == "task":
                    s.once = True
                    given = {n: t for n, t in req.get("tools", {}).items() if ctx.owns(P.ep(t["ep"]))}
                    s.tools |= {n: P.ep(t["ep"]) for n, t in given.items()}
                    s.services |= {n: t["desc"] for n, t in given.items()}
                s.inbox.append(job)         # served in the order they were accepted, which need not be that of sending

    @state(Phase.IDLE)
    def idle(self, ctx: TransitionContext[AgentState]):
        s = ctx.state
        self.tend(ctx)
        if s.closer is not None or s.once and s.turns and not s.inbox:
            return ctx.enter(Phase.CLOSING)
        if s.inbox:
            s.turn, s.turns = Turn(s.turns, s.inbox.pop(0)), s.turns + 1
            self.tell(s, "user", text=s.turn.job.req["text"])
            ctx.enter(Phase.THINKING)

    @state(Phase.THINKING)
    def think(self, ctx: TransitionContext[AgentState]):
        s = ctx.state
        self.tend(ctx)
        if s.running.end is None and s.running.inferences == INFERENCES and not s.running.asked:
            s.running.end = f"stopped after {INFERENCES} inference steps"
        if s.running.end is not None:
            return self.answer_turn(ctx)
        if not s.running.asked:
            s.running.asked = True
            s.running.inferences += 1
            self.call(ctx, s.tools["model"], harness.request(s), For.MODEL, str(s.running.seq))

    @state(Phase.ACTING)
    def act(self, ctx: TransitionContext[AgentState]):
        s = ctx.state
        self.tend(ctx)
        if s.running.end is not None:
            return self.answer_turn(ctx)
        for wid in list(s.work):
            self.advance(ctx, wid, s.work[wid])
        if not any(w.turn == s.running.seq for w in s.work.values()):
            ctx.enter(Phase.THINKING)

    def answer_turn(self, ctx: TransitionContext[AgentState]):
        s = ctx.state
        if s.once and s.work:
            return                          # a subagent answers once: with what became of everything it had sent,
        if s.once and not self.resolvers_here(ctx):
            return                          # and with the right to settle what nobody knows
        if s.running.stopped:
            ctx.commit()                    # the Model may have answered in the same commit: the stop came first, on record
        self.tell(s, "answer", text=s.running.end)
        self.tell_user(ctx, s.running.job, {"text": s.running.end}, last=s.once)
        s.turn = None
        ctx.enter(Phase.IDLE)

    def tell(self, s, kind, **what):
        s.events.append({"seq": s.next_event, "kind": kind, **what})
        s.next_event += 1

    def untold(self, s, last) -> list[Unknown]:
        return [u for u in s.uncertain if not u.reported or last and u.end is not None and not u.given]

    def tell_user(self, ctx: TransitionContext[AgentState], job, ok, last=False):
        """Answers, and names the effects of unknown outcome not told yet; the ``last`` answer also gives the
        channels to settle them. They may take half of it, and the text is shortened to the rest. What does not fit
        is counted (``more``). Told and given is only what is in a message that is sent, in the same commit."""
        s, limit = ctx.state, bounds.result() - 256
        if not self.there(ctx, job.via):
            return
        page, named, spent = [], [], 0
        ends: dict[Endpoint, list] = {}
        untold = self.untold(s, last)
        for u in untold:                    # each at least by its name; ``digest`` stands for a request left out
            name = None if u.reported else {"op": u.req["op"], "service": u.service, "call_id": u.call_id, "digest": u.digest}
            end = u.end if last and not u.given else None
            cost = (bounds.size(name) if name else 0) + (bounds.size([u.call_id, P.ref(end)]) + 16 if end else 0)
            if spent + cost > limit // 2:
                break
            spent += cost
            page.append(u)
            if name:
                named.append((u, name))
            if end:
                ends.setdefault(end, []).append(u.call_id)
        for i, (u, name) in enumerate(named):
            whole = {**u.req, "service": u.service, "call_id": u.call_id}
            if spent + bounds.size(whole) <= limit // 2:
                named[i], spent = (u, whole), spent + bounds.size(whole) - bounds.size(name)
        more = len(untold) - len(page) if last else 0
        rest = {**({"uncertain": [n for _, n in named]} if named else {}), **({"more": more} if more else {}),
                **({"resolvers": [{"ep": P.ref(e), "calls": c} for e, c in ends.items()]} if ends else {})}
        out = bounds.fit(P.ok(ok), limit - spent, ran=True)
        for end in ends:
            if ctx.owns(end):               # else an answer before gave it, for others of its calls
                ctx.transfer(end, via=job.via)
        self.reply(ctx, job, P.ok({**out["ok"], **rest}) if rest else out)
        for u in page:
            u.reported, u.given = True, u.given or last and u.end is not None
        if last:
            s.heir = job.via

    def resolvers_here(self, ctx: TransitionContext[AgentState]) -> bool:
        """Asks each Tool for a channel that can only check and settle our unknown effects there. ``True``: there is
        nothing to wait for. One that a subagent gave us is given on as it is. A Tool that refuses leaves the effect to
        the operator, as the ledger has it."""
        s = ctx.state
        due: dict[str, list[Unknown]] = {}
        for u in s.uncertain:
            if u.end is None and not u.asked_end and u.call_id and u.service in s.tools:
                due.setdefault(u.service, []).append(u)
        for service, us in due.items():
            self.call(ctx, s.tools[service], {"op": "resolver", "calls": [u.call_id for u in us], "rights": ["check", "settle"]}, For.RESOLVER)
            for u in us:
                u.asked_end = True
        return all(c.purpose != For.RESOLVER for c in s.calls.values())

    def inherit(self, ctx: HandlerContext[AgentState], out) -> bool:
        """A subagent's unknown effects, and the channels to settle them, are ours now. Whether it has more."""
        ok = out.get("ok") or {}
        ends = {c: end for r in ok.get("resolvers", []) if ctx.owns(end := P.ep(r["ep"])) for c in r["calls"]}
        for u in ok.get("uncertain", []):
            req = {k: v for k, v in u.items() if k not in ("service", "call_id", "digest")}
            ctx.state.uncertain.append(Unknown(u["service"], req, u.get("digest") or effect_digest(u["service"], req), u["call_id"]))
        for u in ctx.state.uncertain:
            u.end = ends.get(u.call_id, u.end)
        return bool(ok.get("more"))

    # ---- what happened to an effect of unknown outcome (external-effects.md X4) ------------------
    def unknown(self, s, call_id) -> Unknown | None:
        return next((u for u in s.uncertain if u.call_id == call_id and call_id), None)

    def resolve_asked(self, ctx: HandlerContext[AgentState], job):
        s, req = ctx.state, job.req
        u = self.unknown(s, req.get("call_id"))
        if req.get("disposition") not in RETRY or not isinstance(req.get("by"), str) or bounds.size(req) > 8192:
            return self.answer_later(ctx, job, P.refused("bad_request"))
        if u is None or u.decision is not None or u.given:
            return self.answer_later(ctx, job, P.refused("unknown_effect" if u is None else "handed_over" if u.given else "already_resolved"))
        if u.asked is not None:
            return ctx.defer()              # it waits for the decision being made
        u.asked = job

    def resolve_effects(self, ctx: TransitionContext[AgentState]):
        s, out = ctx.state, {(c.purpose, c.about) for c in ctx.state.calls.values()}
        for u in s.uncertain:
            if u.decision is not None and (For.RECORD, u.call_id) not in out:
                self.call(ctx, u.end or s.tools[u.service], {"op": "record_resolution", "call_id": u.call_id, "resolution": u.decision},
                          For.RECORD, u.call_id)
            elif u.asked is not None and u.decision is None and (For.CHECK, u.call_id) not in out:
                q = u.asked.req
                self.call(ctx, u.end or s.tools[u.service], {"op": "check_effect", "call_id": u.call_id, "disposition": q["disposition"],
                                                    "evidence": q.get("evidence")}, For.CHECK, u.call_id)

    def checked(self, ctx: HandlerContext[AgentState], u, out):
        """Whether it may be said. The commit that answers the user is the decision."""
        s, job, u.asked = ctx.state, u.asked, None
        got = out["ok"] if P.outcome(out) == "ok" else {"why": out.get("refused", "unknown_call")}
        if not got.get("allowed"):
            return self.answer_later(ctx, job, P.refused(got.get("why", "unknown_call")))
        q = job.req
        u.decision = {"resolution_id": sha256([u.call_id, P.ref(job.via), job.key]), "call_id": u.call_id, "disposition": q["disposition"],
                      "by": q["by"], "at": got["at"], "evidence": q.get("evidence"), "note": q.get("note"), "basis": got["basis"],
                      "retry": RETRY[q["disposition"]]}
        self.tell(s, "user", resolves=u.call_id, text=resolution_note({"service": u.service, "req": u.req}, u.decision, got.get("result")))
        self.answer_later(ctx, job, P.ok({"resolution": u.decision}))

    def stop_turn(self, s, why) -> bool:
        """Nothing new is started; what was already sent is still waited for, and recorded."""
        if s.turn is None or s.turn.end is not None:
            return False
        s.turn.end, s.turn.stopped = why, True
        for wid, w in list(s.work.items()):
            if w.status in (Status.UNAPPROVED, Status.ASKED, Status.READY):
                self.result(s, wid, P.refused("stopped"))
        for c in s.children.values():
            c.stop = True
        return True

    # ---- answers, by what was asked -----------------------------------------------------------
    def answered(self, ctx: HandlerContext[AgentState], key, call, out):
        s = ctx.state
        match call.purpose:
            case For.SETUP:
                self.set_up(ctx, call.about, out)
            case For.MODEL if s.turn is not None and str(s.turn.seq) == call.about and s.turn.end is None:
                self.model_answered(ctx, out)
            case For.APPROVAL if call.about in s.work:
                said = str((out.get("ok") or {}).get("answer", "")).strip().lower()
                if said in APPROVED:
                    s.work[call.about].status = Status.READY
                else:
                    self.result(s, call.about, P.refused("not_approved"))
            case For.TOOL:
                self.result(s, call.about, out)
            case For.CHILD:
                self.child_answered(ctx, call.about, out)
            case For.REST:
                c = s.children[call.about]
                c.waiting, c.step = False, Step.REST if self.inherit(ctx, out) else Step.RETURN
            case For.CHECK:
                self.checked(ctx, self.unknown(s, call.about), out)
            case For.RECORD if P.outcome(out) == "ok" or out == P.refused("already_resolved"):     # by the operator, then
                s.uncertain = [u for u in s.uncertain if u is not self.unknown(s, call.about)]
            case For.RECORD:                # it stays, the same call stays blocked, and it may be resolved again
                for u in s.uncertain:
                    if u.call_id == call.about:
                        u.decision = None
            case For.RESOLVER if ctx.owns(end := P.ep(P.ok_end(out))):
                for u in s.uncertain:
                    if u.call_id in call.req["calls"]:
                        u.end = end

    def model_answered(self, ctx: HandlerContext[AgentState], out):
        s = ctx.state
        s.running.asked = False
        a = read_answer(out)
        if "end" in a:
            s.running.end = a["end"]
            return
        calls = [{**c, "id": f"c{s.next_event}_{i}"} for i, c in enumerate(a["calls"])]
        self.tell(s, "assistant", text=a["text"], calls=calls)
        for c in calls:
            self.plan(s, c)
        ctx.enter(Phase.ACTING)

    # ---- tools --------------------------------------------------------------------------------
    def plan(self, s, c):
        """One call of the Model becomes a piece of work, or at once a result."""
        tool, inp = harness.catalog(s).get(c["name"]), c["input"]
        w = Work(c["id"], s.running.seq, c["name"], "", {}, Status.READY)
        s.work[c["id"]] = w
        if tool is None:
            return self.result(s, w.cid, P.refused("unknown_tool"))
        full = len(s.uncertain) >= UNRESOLVED       # a subagent may bring its own
        if tool["service"] == "agents":
            if not isinstance(inp, dict) or not isinstance(inp.get("task"), str) or not isinstance(inp.get("prefix"), str):
                return self.result(s, w.cid, P.refused("bad_request"))
            if full:
                return self.result(s, w.cid, P.refused("unresolved_effects"))
            if len(s.children) >= CHILDREN:
                return self.result(s, w.cid, P.refused("too_many_subagents"))
            s.children[w.cid] = Child(inp["task"], inp["prefix"], inp.get("write") is True)
            w.status = Status.DELEGATED
            return
        if not isinstance(inp, dict):
            return self.result(s, w.cid, P.refused("bad_request"))
        w.service, w.req = tool["service"], {**inp, "op": tool["op"]}
        if any(u.digest == effect_digest(w.service, w.req) for u in s.uncertain):
            return self.result(s, w.cid, P.refused("uncertain_not_repeated"))
        if full:
            return self.result(s, w.cid, P.refused("unresolved_effects"))
        if harness.named(s.approve, w.tool):
            w.status = Status.UNAPPROVED

    def advance(self, ctx: TransitionContext[AgentState], wid, w):
        s = ctx.state
        match w.status:
            case Status.UNAPPROVED if "ui" not in s.tools:
                self.result(s, wid, P.refused("not_approved: no one to ask"))
            case Status.UNAPPROVED:
                self.call(ctx, s.tools["ui"], {"op": "ask", "kind": "approve", "question": call_question(w.tool, w.req),
                                                  "about": {"tool": w.tool, "input": w.req}}, For.APPROVAL, wid)
                w.status = Status.ASKED     # for a minute or a month; no Worker is held
                ctx.commit()
            case Status.READY if sum(x.status is Status.SENT for x in s.work.values()) < PARALLEL:
                self.call(ctx, s.tools[w.service], w.req, For.TOOL, wid)
                w.status = Status.SENT
                ctx.commit()                # after a crash, none is sent twice

    def result(self, s, wid, out):
        w = s.work.pop(wid)
        if P.outcome(out) == "uncertain":   # never repeated, and told to the user
            s.uncertain.append(Unknown(w.service, w.req, effect_digest(w.service, w.req), P.uncertain_call(out)))
            out = {"uncertain": UNCERTAIN_NOTE}
        late = s.turn is None or s.turn.seq != w.turn or s.turn.end is not None
        self.tell(s, "result", cid=w.cid, turn=w.turn, content=self.bounded(out), **({"late": True} if late else {}))

    # ---- subagents ----------------------------------------------------------------------------
    def advance_child(self, ctx: TransitionContext[AgentState], cid, c):
        s = ctx.state
        if c.stop and not c.waiting and c.step in (Step.PROVISION, Step.NARROW, Step.START):
            if cid in s.work:
                self.result(s, cid, P.refused("stopped"))
            if c.end is None:
                del s.children[cid]
                return
            self.call(ctx, c.end, {"op": "close"}, For.TOLD)
            c.step = Step.RETURN
        match c.step:
            case Step.PROVISION if not c.waiting:
                self.call(ctx, s.tools["agents"], {"op": "prov", "type": "std.agent", "def": {"once": True}}, For.CHILD, cid)
                c.waiting = True
            case Step.NARROW if not c.waiting:          # a new end, limited by the Workspace itself
                self.call(ctx, s.tools["workspace"], {"op": "narrow", "prefix": c.prefix, "mode": "rw" if c.write else "r"},
                          For.CHILD, cid)
                c.waiting = True
            case Step.START:
                self.start_child(ctx, cid, c)
            case Step.RUN if c.stop:
                self.call(ctx, c.end, {"op": "stop"}, For.TOLD)
                c.stop = False
            case Step.REST if not c.waiting:
                self.call(ctx, c.end, {"op": "unresolved"}, For.REST, cid)
                c.waiting = True
            case Step.RETURN if ctx.owns(c.end.dual):   # it has ended
                if c.registry is not None:
                    ctx.send(c.registry, P.Stop())
                del s.children[cid]                     # housekeeping closes the channels

    def start_child(self, ctx: TransitionContext[AgentState], cid, c):
        """One commit: its own registry with new ends to what it may use, its environment, its
        files, and its task. From here on it exists whatever happens to us."""
        s = ctx.state
        given = {n: ctx.duplicate(e) for n, e in s.tools.items() if n not in ("workspace", "ui", "agents")}
        c.registry = ctx.spawn("std.registry", lambda me: {
            "table": {n: {"end": P.ref(e), "desc": s.services.get(n)} for n, e in given.items()}, "admins": [P.ref(me)]})
        for e in given.values():
            ctx.transfer(e, via=c.registry)
        env = ctx.duplicate(c.registry)
        ctx.transfer(env, via=c.end)
        ctx.send(c.end, P.Env(P.ref(env)))
        ctx.transfer(c.files, via=c.end)
        self.call(ctx, c.end, {"op": "task", "text": c.task, "tools": {"workspace": {"ep": P.ref(c.files), "desc": s.services["workspace"]}}}, For.CHILD, cid)
        c.step, c.waiting = Step.RUN, True

    def child_answered(self, ctx: HandlerContext[AgentState], cid, out):
        s = ctx.state
        c, end = s.children[cid], P.ep(P.ok_end(out))
        c.waiting = False
        match c.step:
            case Step.PROVISION if ctx.owns(end):
                c.end, c.step = end, Step.NARROW
            case Step.PROVISION:
                del s.children[cid]
                self.result(s, cid, out)
            case Step.NARROW if ctx.owns(end):
                c.files, c.step = end, Step.START
            case Step.NARROW:
                c.stop = True               # it exists already: it is told to close
                self.result(s, cid, out)
            case Step.RUN:
                c.step = Step.REST if self.inherit(ctx, out) else Step.RETURN
                if "ok" in out:             # the tool's result: the channels are for us, not for the Model
                    out = P.ok({k: v for k, v in out["ok"].items() if k not in ("resolvers", "more")})
                self.result(s, cid, out)

    # ---- the beginning and the end ------------------------------------------------------------
    @handle(P.Env)
    def on_env(self, ctx: HandlerContext[AgentState], m):
        if ctx.via != ctx.state.env_from or not ctx.owns(P.ep(m.ep)):
            return ctx.defer()
        ctx.state.env = P.ep(m.ep)

    @state(Phase.STARTING)
    def start(self, ctx: TransitionContext[AgentState]):
        s = ctx.state
        self.tend(ctx)
        ctx.commit()                        # SEL5.4: the notice goes through a committed environment
        if s.closer is not None:            # told to close before it ever got one
            return ctx.enter(Phase.CLOSING)
        if s.env is None:
            return
        if not s.listed:
            s.listed = True
            ctx.send(s.env, P.Member())
            self.call(ctx, s.env, {"op": "list"}, For.SETUP, "list")
        for n in s.services:
            if n not in s.tools and all(c.about != n for c in s.calls.values()):
                self.call(ctx, s.env, {"op": "resolve", "name": n, "budget": 3}, For.SETUP, n)
        if not s.calls:
            ctx.enter(Phase.IDLE)

    def set_up(self, ctx: HandlerContext[AgentState], about, out):
        s = ctx.state
        if about == "list":
            s.services = {**(dict(out["ok"]["entries"]) if P.outcome(out) == "ok" else {}), **s.services}
        elif ctx.owns(end := P.ep(P.ok_end(out))):
            s.tools[about] = end
        else:
            del s.services[about]

    @state(Phase.CLOSING)
    def closing(self, ctx: TransitionContext[AgentState]):
        s = ctx.state
        self.tend(ctx)
        for job in s.inbox:
            self.reply(ctx, job, P.refused("closed"))
        s.inbox = []
        if s.work or s.children or not self.quiet(ctx) or not self.resolvers_here(ctx):
            return
        for job in [*([s.closer] if s.closer else []), *s.askers]:
            if s.heir in (None, job.via) or not self.there(ctx, s.heir):
                self.tell_user(ctx, job, {}, last=True)
            else:                           # someone else has had the last answer, and gets the rest of it
                self.reply(ctx, job, P.ok({}))
        s.closer, s.askers = None, []
        if left := self.untold(s, last=True):
            if s.heir is not None and self.there(ctx, s.heir):
                return                      # it asks for them; until then they are kept here
            logging.getLogger("entelia_std").warning("%s: nobody is there to tell of %d effects of unknown outcome; the operator has them in the ledger: %s",
                                                     self.type, len(left), [u.call_id for u in left])
        if s.listed and s.env is not None:
            ctx.send(s.env, P.Leave())
        self.give_back(ctx)
        ctx.enter(Phase.ENDED)

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[AgentState]):
        if not ctx.view.endpoints:
            ctx.terminate()

    def needs(self, s):
        jobs = [*s.inbox, *(j for j in (s.turn and s.turn.job, s.closer, *s.askers, *(u.asked for u in s.uncertain)) if j)]
        return super().needs(s) | {s.env, s.env_from} | set(s.tools.values()) | {j.via for j in jobs} \
            | mentioned([j.req for j in jobs]) | {u.end for u in s.uncertain} | {e for c in s.children.values() for e in (c.end, c.files, c.registry)}

    def waiting(self, s):
        return [*s.answers, *s.inbox, *s.askers]

    def closed(self, s, ends):
        super().closed(s, ends)
        if s.heir in ends:
            s.heir = None

    def tend(self, ctx: TransitionContext[AgentState]):
        for cid in list(ctx.state.children):
            self.advance_child(ctx, cid, ctx.state.children[cid])
        self.resolve_effects(ctx)
        super().tend(ctx)
