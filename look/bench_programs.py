"""The same system twice: ``BENCH=old`` is SEL as it is (Agent, Registry and Tools as rule systems), ``BENCH=new`` the
prototypes. The user, what the model says, what the tools answer and which executors there are is the same in both."""
import os
import time

from entelia.raw import Endpoint
from entelia.standard import Message, StandardExecutor, State, handle, on_input, state
from entelia_std import protocol as P

NEW = os.environ["BENCH"] == "new"
PAD = "x" * int(os.environ.get("BENCH_PAD", "0"))         # more text in each question


class Ask(Message, tag="ask"):
    texts: list


class UserState(State):
    end: Endpoint
    todo: list = []
    next: int = 0
    sent: int = 0                           # microseconds
    took: list = []
    wrong: list = []


class User(StandardExecutor[UserState]):
    """Asks one question after the other, and notes how long each answer took."""
    type = "t.user"

    @on_input(Ask)
    def ask(self, ctx, m):
        ctx.state.todo = [*ctx.state.todo, *m.texts]

    @state
    def talk(self, ctx):
        s = ctx.state
        if s.todo and not s.sent:
            s.sent = time.time_ns() // 1000
            ctx.send(s.end, P.Call(s.next, {"op": "message", "text": s.todo[0] + (" " + PAD if PAD else "")}))

    @handle(P.Reply)
    def reply(self, ctx, m):
        s = ctx.state
        s.took = [*s.took, time.time_ns() // 1000 - s.sent]
        if "ok" not in m.out or not m.out["ok"]["text"].startswith("done"):
            s.wrong = [*s.wrong, str(m.out)[:200]]
        s.todo, s.next, s.sent = s.todo[1:], s.next + 1, 0


def says(req):
    """The model: what it does is the first word of the question."""
    ms = req["messages"]
    at = max(i for i, m in enumerate(ms) if m["role"] == "user")
    what, n = ms[at]["text"].split(" ")[0], sum(m["role"] == "tool" for m in ms[at:])
    calls = {"two": [("workspace__write", {"path": "a"}), ("workspace__write", {"path": "b"})], "one": [("workspace__write", {"path": "c"})],
             "child": [("agents__delegate" if NEW else "agent__delegate", {"task": "one", "prefix": "/x", "write": True})]}.get(what, [])
    if calls and n == 0:
        return P.ok({"text": "", "calls": [{"id": f"c{i}", "name": a, "input": b} for i, (a, b) in enumerate(calls)], "stop": "tool"})
    return P.ok({"text": f"done {what} {n}", "calls": [], "stop": "end"})


if NEW:
    import entelia.packages as packages
    from entelia_std import lock

    import registry as R
    import tool as T
    from agent import Agent, AgentState
    from model import Model
    from registry import Entry, Registry, RegistryState

    class Files(T.ToolService):
        type, effect, OPS, LOCAL = "t.files", "nonrepeatable", frozenset({"write", "narrow"}), frozenset({"narrow"})

        def invoke(self, s, req):
            return P.ok({"written": req["path"]})

        def local(self, ctx, job):
            return P.ok({"ep": P.ref(ctx.duplicate(job.via).dual)})

    class Provider(T.ToolService):
        type, effect = "t.provider", "idempotent"
        OPS = LOCAL = frozenset({"prov"})

        def local(self, ctx, job):
            end = ctx.spawn(Agent, lambda me: AgentState(env_from=me))
            ctx.transfer(end, via=job.via)
            return P.ok({"ep": P.ref(end)})

    class Script(Model):
        type = "t.script"

        def invoke(self, s, req):
            return says(req)

    OPS = {"model": {}, "workspace": {"ops": ["write"]}, "agents": {"ops": ["delegate"]}}

    HOLDS_FILES = 2                                         # the registry has the workspace's end

    def agent(env, files):
        return Agent.initial(AgentState(env=env))

    def registry(ends):
        return Registry.initial(RegistryState(table={n: Entry(e, OPS[n]) for n, e in ends.items()}))

    def rest(cls):
        return cls.initial(cls.State())

    CLASSES = {c.type: c for c in (User, Files, Provider, Script, Agent, Registry)}

    def initial(type_, params):
        cls = CLASSES[type_]
        return cls.initial(cls.State.from_value({**cls.State().to_value(), **params}))
    packages._classes.update(CLASSES)
    packages.initial_payload = initial
    lock.unreadable = lambda type_, state: None
    R.known = lambda t: t in CLASSES
else:
    from entelia import ABSENT, transition
    from entelia_agent import Agent
    from entelia_core.registry import Registry
    from entelia_std.tool import ToolService, first

    class Local(ToolService):
        @transition(moves={"work": [("accepted", ABSENT)], "record": [(ABSENT, "done")]}, when=lambda g: first(g, "accepted") is not None)
        def locally(self, tx):
            job = first(tx, "accepted")
            tx.state.work.remove(job)
            job = {k: job[k] for k in ("via", "key", "req")}
            if tx.owns(P.ep(job["via"])):
                self.done(tx, job, P.ok({"ep": P.ref(self.made(tx, job))}))

    class Files(Local):
        type, EFFECT, OPS = "t.files", "nonrepeatable", {"write": "invoke", "narrow": "local"}

        def invoke(self, s, job):
            return P.ok({"written": job["req"]["path"]})

        def made(self, tx, job):
            return tx.dup(P.ep(job["via"])).dual

    class Provider(Local):
        type, EFFECT, OPS = "t.provider", "idempotent", {"prov": "local"}

        def made(self, tx, job):
            end = tx.spawn("std.agent", lambda ends: {**job["req"]["def"], "env": P.pending_env(P.ref(ends.spawn))})
            tx.xfer(end, P.ep(job["via"]))
            return end

    class Script(ToolService):
        type, EFFECT, OPS = "t.script", "read", {"infer": "invoke"}

        def invoke(self, s, job):
            return says(job["req"])

    OPS = {"model": {}, "workspace": {"operations": {"write": {}}}, "agents": {"kind": "agents"}}

    def rest(cls, **init):
        return cls().typed_state(cls().initial(**init))

    HOLDS_FILES = 1                                         # today's Agent is given its workspace when it is made

    def agent(env, files):
        s = Agent.State(env=P.endpoint_env(P.ref(env)), tools={"workspace": files}, descs={"workspace": OPS["workspace"]})
        return Agent().typed_state(s)

    def registry(ends):
        p, ends = Registry(), {n: e for n, e in ends.items() if n != "workspace"}
        return p.typed_state(p.State(D=[[n, P.ref(e), "dup"] for n, e in ends.items()], desc={n: OPS[n] for n in ends}))

    CLASSES = {c.type: c for c in (User, Files, Provider, Script, Agent, Registry)}
