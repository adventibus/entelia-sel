"""The General Agent (docs/spec/agent.md; production.md B1–B5) on the program alone.

``Sim`` drives the Agent through real SDK commits: ``translate`` builds each commit (with every
rule's write scope, keyed moves, invariants and the base-graph refinement checked), ``check`` gives
the view after it (every step's Engine premise), and scripted services answer the calls written to
the ends the Agent owns, in an order the test chooses. Nothing here imitates the Engine's
scheduling: a commit sees what arrived before it, as an activation would."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Callable

from entelia.execution import check
from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_agent import Agent, AgentState, harness, phase
from entelia_model.protocol import result
from entelia_std import protocol as P

U, ENV, WS, AUTH = (Endpoint(Init(i), "+") for i in range(4))
FRESH = iter(range(100, 10_000))
OPS = {"run": {"description": "run", "input_schema": {"type": "object"}}}
SKILL = "---\nname: review\ndescription: How to review a change.\n---\nRead the diff first.\n"


def fresh() -> Endpoint:
    return Endpoint(Init(next(FRESH)), "+")


class Sim:
    """The Agent, its view, and services: ``answer[name](req) -> out`` (``None``: held)."""

    def __init__(self, state: AgentState, answer: dict[str, Callable[[dict], Any]], **ends: Endpoint) -> None:
        self.p, self.s = Agent(), state
        self.names = {U: "user", ENV: "registry", WS: "workspace", AUTH: "auth", **{e: n for n, e in ends.items()}}
        self.incoming: dict[Endpoint, Counter] = {e: Counter() for e in self.names if e != AUTH or "auth" in state.tools}
        self.answer = answer
        self.held: list[tuple[Endpoint, P.Call]] = []
        self.sent: list[tuple[str, dict]] = []  # every call the Agent wrote: (service, request)
        self.replies: list[dict] = []  # every answer the Agent wrote to the user
        self.commits, self.phases = [], [phase(state)]
        self.n = 1
        self.recover = False  # after every commit: a new Worker, the state decoded from committed data
        self.twice = False  # every commit built twice from the same view: a commit not applied is redone

    def give(self, name: str) -> Endpoint:
        """A new end the Agent owns (a lookup's or a provider's answer), toward ``name``."""
        e = fresh()
        self.names[e] = name
        self.incoming[e] = Counter()
        return e

    def user(self, key: Any, req: dict) -> None:
        self.incoming[U].update(dict(P.Call(key, req).payload().items()))

    def deliver(self, e: Endpoint, msg: Any) -> None:
        self.incoming[e].update(dict(msg.payload().items()))

    def release(self, test: Callable[[str, dict], bool] = lambda n, r: True) -> None:
        """Answers the held calls ``test`` selects, now."""
        keep = []
        for e, call in self.held:
            if test(self.names[e], call.req):
                self.deliver(e, P.Reply(call.key, call.req, self.answer[self.names[e]](call.req, force=True)))
            else:
                keep.append((e, call))
        self.held = keep

    def step(self, n: int | None = None) -> Any:
        view = View(self.p.typed_state(self.s), {e: Payload(dict(c)) for e, c in self.incoming.items()})
        c = translate(self.p, view, x=7, n=self.n if n is None else n, trace=True)
        if self.twice:  # the Worker died before the commit was applied: the next one builds it again
            again = translate(Agent(), view, x=7, n=self.n if n is None else n, trace=True)
            assert again.steps == c.steps and again.states == c.states
        if c.kind != "step":
            return c
        after = check(view, self.n if n is None else n, c.steps)
        self.n += 1
        self.commits.append(c)
        self.s = c.states[-1]
        if self.recover:  # the Worker died after the commit: a new one knows only the committed data
            self.p = Agent()
            self.s = self.p.state_of(self.p.typed_state(self.s))
        self.phases.append(phase(self.s))
        self.incoming = {e: Counter(dict(pl.items())) for e, pl in (after.endpoints.items() if after else [])}
        for st in c.steps:
            if type(st).__name__ != "Write":
                continue
            for m, _ in st.value.items():
                call, reply = P.Call.from_bytes(m), P.Reply.from_bytes(m)
                if type(reply) is P.Reply and self.names.get(st.ep) == "user":
                    self.replies.append({"key": reply.key, "out": reply.out})
                if type(call) is P.Call and st.ep in self.names and self.names[st.ep] != "user":
                    name = self.names[st.ep]
                    self.sent.append((name, call.req))
                    out = self.answer[name](call.req) if name in self.answer else None
                    if out is None:
                        self.held.append((st.ep, call))
                    elif st.ep in self.incoming:
                        self.deliver(st.ep, P.Reply(call.key, call.req, out))
        return c

    def settle(self, limit: int = 200) -> None:
        for _ in range(limit):
            if self.step().kind != "step":
                return
        raise AssertionError("no rest")


def service(fn: Callable[[dict], Any]) -> Callable[..., Any]:
    def answer(req: dict, force: bool = False) -> Any:
        out = fn(req)
        return out if out is not None or not force else P.ok()
    return answer


def registry(sim_ref: list, extra: dict | None = None) -> Callable[..., Any]:
    """The session registry: lookups answer new ends; ``list`` the names and descriptions."""
    entries = [["model", {"kind": "model"}], ["sandbox", {"kind": "sandbox", "operations": OPS}],
               ["mcp", {"kind": "mcp", "interface": "mcp"}], *([] if extra is None else extra.items())]

    def answer(req: dict, force: bool = False) -> Any:
        if req["op"] == "list":
            return P.ok({"entries": [list(e) for e in entries]})
        if req["op"] == "lookup" and req["name"] in [e[0] for e in entries]:
            return P.ok({"ep": P.ref(sim_ref[0].give(req["name"]))})
        return P.refused("not_found")
    return answer


def workspace(store: dict, refuse_writes: bool = False) -> Callable[..., Any]:
    def answer(req: dict, force: bool = False) -> Any:
        if req["op"] == "list":
            return P.ok({"names": sorted({k[len(req["path"]) + 1:].split("/")[0] for k in store
                                          if k.startswith(req["path"] + "/")})})
        if req["op"] == "read":
            return P.ok({"text": store[req["path"]]}) if req["path"] in store else P.refused("not_found")
        if req["op"] == "write":
            if refuse_writes:
                return P.refused("read_only")
            store[req["path"]] = req["text"]
            return P.ok()
        return P.refused("bad_request")
    return answer


def model(script: Callable[[dict], dict]) -> Callable[..., Any]:
    def answer(req: dict, force: bool = False) -> Any:
        if req["system"].startswith("Summarize the conversation"):
            return P.ok(result("SUMMARY"))
        return P.ok(script(req))
    return answer


def agent(**kw: Any) -> AgentState:
    return AgentState(**{"env": P.endpoint_env(P.ref(ENV)), "tools": {"workspace": WS}, "home": "/u/.entelia/c1",
                         "skills": "/u/skills", **kw})


def make(script: Callable[[dict], dict], store: dict | None = None, held: tuple = (), **kw: Any) -> Sim:
    ref: list = []
    store = {"/u/skills/review/SKILL.md": SKILL} if store is None else store

    def hold(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        def answer(req: dict, force: bool = False) -> Any:
            return None if name in held and not force else fn(req)
        return answer

    tools = {"sandbox": hold("sandbox", service(lambda r: P.ok({"stdout": "3 f"}))),
             "mcp": hold("mcp", service(lambda r: P.ok({"tools": [{"name": "word_stats", "description": "words"}]})
                                        if r["op"] == "list" else P.ok({"content": ["7 words"]})))}
    sim = Sim(agent(**kw), {"registry": registry(ref), "workspace": workspace(store), "model": model(script),
                            "auth": service(lambda r: P.ok({"cred": {"ref": "c1"}})), **tools})
    ref.append(sim)
    return sim


def calling(*calls: tuple[str, dict], then: str = "done") -> Callable[[dict], dict]:
    """A Model that makes ``calls`` at once in its first answer of a turn, then answers ``then``."""
    def script(req: dict) -> dict:
        if req["messages"][-1]["role"] == "user" and calls:
            return result(calls=[{"id": f"x{i}", "name": n, "input": inp} for i, (n, inp) in enumerate(calls)])
        return result(then)
    return script


def test_initialization_is_a_graph_and_discovery_builds_the_catalog():
    """B1, B2, B4: the member notice first; the Model, the registry's services, the MCP server's
    tools and the skills' front matter discovered; no inference before all of it; the catalog
    has only described operations, listed MCP tools and the Agent's own skill__load."""
    sim = make(calling())
    sim.settle()
    assert sim.p.takes_input is False  # Pu1: no external input
    [write] = [st for st in sim.commits[0].steps if type(st).__name__ == "Write"]  # the first commit: one write
    assert write.ep == ENV and P.Member.from_bytes(next(iter(dict(write.value.items())))) == P.Member()
    assert phase(sim.s) == "Idle" and not any(n == "model" and r["op"] == "infer" for n, r in sim.sent)
    assert ("workspace", {"op": "read", "path": "/u/skills/review/SKILL.md"}) in sim.sent
    assert sim.s.skill_index == [{"name": "review", "description": "How to review a change.",
                                  "path": "/u/skills/review/SKILL.md"}]
    assert sorted(harness.catalog(sim.s)) == ["mcp__word_stats", "sandbox__run", "skill__load"]
    assert sim.phases[0] == "Initializing" and sim.phases[-1] == "Idle"


def test_a_turn_runs_calls_in_parallel_and_answers_from_the_model():
    sim = make(calling(("sandbox__run", {"argv": ["wc"]}), ("mcp__word_stats", {"text": "a b"})),
               held=("sandbox",))
    sim.settle()
    sim.user(1, {"op": "message", "text": "count"})
    sim.settle()
    invoked = [r for n, r in sim.sent if n in ("sandbox", "mcp") and r["op"] in ("run", "invoke")]
    assert len(invoked) == 2 and not sim.replies  # both sent before either answered
    mcp = next(r for r in invoked if r["op"] == "invoke")
    assert mcp["operation"] == "word_stats" and "cred" not in mcp  # no Auth end: invoked without one
    sim.release()
    sim.settle()
    assert sim.replies == [{"key": 1, "out": P.ok({"text": "done"})}]
    kinds = [e["kind"] for e in sim.s.events]
    assert kinds == ["user", "assistant", "result", "result", "answer"]
    # the transcript is archived, every event under its own identity
    assert all(e["arch"] == "acked" for e in sim.s.events)
    assert sim.s.archived_through == sim.s.events[-1]["seq"]


def test_an_mcp_call_gets_a_credential_reference_first():
    sim = make(calling(("mcp__word_stats", {"text": "a b"})), tools={"workspace": WS, "auth": AUTH})
    sim.settle()
    sim.user(1, {"op": "message", "text": "count"})
    sim.settle()
    names = [(n, r["op"]) for n, r in sim.sent if n in ("auth", "mcp")]
    assert names.index(("auth", "acquireCredential")) < names.index(("mcp", "invoke"))
    invoke = next(r for n, r in sim.sent if n == "mcp" and r["op"] == "invoke")
    assert invoke["cred"] == {"ref": "c1"} and sim.s.creds == {"mcp": {"ref": "c1"}}


def test_a_follow_up_waits_and_stop_ends_the_turn_while_late_replies_are_recorded():
    """B5: a follow-up during work is queued; Stop ends the turn at once (no new call, no new
    inference); the outstanding call's late answer is recorded and the next turn sees it."""
    seen: list[dict] = []

    def script(req: dict) -> dict:
        seen.append(req)
        if req["messages"][-1]["role"] == "user" and req["messages"][-1]["text"] == "first":
            return result(calls=[{"id": "x", "name": "sandbox__run", "input": {"argv": ["sleep"]}}])
        return result("ok")

    sim = make(script, held=("sandbox",))
    sim.settle()
    sim.user(1, {"op": "message", "text": "first"})
    sim.settle()
    sim.user(2, {"op": "message", "text": "second"})
    sim.settle()
    assert sim.replies == []  # the second waits for the first turn
    assert [e["st"] for e in sim.s.inbox] == ["active", "queued"]
    sim.user(3, {"op": "stop"})
    sim.settle()
    assert {"key": 3, "out": P.ok({"stopped": True})} in sim.replies
    assert {"key": 1, "out": P.ok({"text": "stopped"})} in sim.replies
    assert {"key": 2, "out": P.ok({"text": "ok"})} in sim.replies  # served after
    runs = [r for n, r in sim.sent if n == "sandbox"]
    assert len(runs) == 1
    sim.release()  # the late answer of the stopped turn
    sim.settle()
    late = [e for e in sim.s.events if e["kind"] == "result"]
    assert late and late[-1]["content"] == P.ok({"stdout": "3 f"})


def test_an_uncertain_effect_is_reported_and_never_repeated():
    """Decision 1: an identical call answered uncertain is declined; the answer reports it."""
    calls = iter([("sandbox__run", {"argv": ["rm"]})] * 2)

    def script(req: dict) -> dict:
        nxt = next(calls, None)
        return result(calls=[{"id": "x", "name": nxt[0], "input": nxt[1]}]) if nxt else result("gave up")

    sim = make(script)
    sim.answer["sandbox"] = service(lambda r: P.UNCERTAIN)
    sim.settle()
    sim.user(1, {"op": "message", "text": "go"})
    sim.settle()
    assert len([r for n, r in sim.sent if n == "sandbox"]) == 1
    results = [e["content"] for e in sim.s.events if e["kind"] == "result"]
    assert results == [P.UNCERTAIN, P.refused("uncertain_not_repeated")]
    [reply] = sim.replies
    assert reply["out"]["ok"]["uncertain"] == [{"tool": "sandbox", "req": {"argv": ["rm"], "op": "run"}}]


def test_a_turn_stops_after_its_tool_call_budget():
    def script(req: dict) -> dict:
        return result(calls=[{"id": "x", "name": "sandbox__run", "input": {"argv": [str(len(req["messages"]))]}}])

    sim = make(script, limits={"turn_tool_calls": 3})
    sim.settle()
    sim.user(1, {"op": "message", "text": "loop"})
    sim.settle()
    assert len([r for n, r in sim.sent if n == "sandbox"]) == 3
    assert sim.replies == [{"key": 1, "out": P.ok({"text": "stopped after 3 tool calls"})}]


def test_context_is_bounded_archive_before_discard_and_compaction_its_own_commits():
    """B3: past ``context_chars`` the oldest whole rounds, archived and acknowledged, are
    summarized by the Model and removed; every event is in the archive."""
    store: dict = {}
    sim = make(calling(("sandbox__run", {"argv": ["x" * 40]})), store=store,
               limits={"context_chars": 900, "keep_chars": 300}, skills="")
    sim.settle()
    for k in range(6):
        sim.user(k, {"op": "message", "text": f"turn {k} " + "y" * 60})
        sim.settle()
    assert len(sim.replies) == 6
    assert sim.s.summary == "SUMMARY" and sim.s.summary_through >= 0
    assert all(e["seq"] > sim.s.summary_through for e in sim.s.events)
    archived = sorted(int(k.rsplit("/", 1)[1][:8]) for k in store if "/transcript/" in k)
    assert archived == list(range(sim.s.next_seq))
    assert harness.window(sim.s) <= 900 + 300
    summaries = [c for c in sim.commits if any(r == "Context.compact" for r in c.rules)]
    assert summaries and all([r for r in c.rules if r == "Context.compact"] == [c.rules[-1]] for c in summaries)


def test_an_event_whose_archive_is_refused_is_never_discarded():
    sim = make(calling(("sandbox__run", {"argv": ["x" * 40]})), limits={"context_chars": 600, "keep_chars": 200},
               skills="")
    sim.answer["workspace"] = workspace({}, refuse_writes=True)
    sim.settle()
    for k in range(4):
        sim.user(k, {"op": "message", "text": "z" * 80})
        sim.settle()
    assert sim.s.summary == "" and sim.s.events[0]["seq"] == 0  # nothing removed
    assert {"key": 3, "out": P.ok({"text": "the context is full"})} in sim.replies or len(sim.replies) == 4


def test_close_drains_returns_every_end_and_terminates():
    """B5: Close ends the turn, refuses what is queued, drains, answers, writes the leave notice,
    returns every end to the owner of its dual, and ``term`` comes in a fresh activation."""
    sim = make(calling(("sandbox__run", {"argv": ["a"]})), held=("sandbox",))
    sim.settle()
    sim.user(1, {"op": "message", "text": "work"})
    sim.settle()
    sim.user(2, {"op": "message", "text": "more"})
    sim.user(3, {"op": "close"})
    sim.settle()
    assert {"key": 1, "out": P.ok({"text": "closed"})} in sim.replies
    assert {"key": 2, "out": P.refused("closed")} in sim.replies
    assert not any(r["key"] == 3 for r in sim.replies)  # a call is still outstanding: draining
    sim.release()
    sim.settle()
    assert {"key": 3, "out": P.ok()} in sim.replies
    give_back = sim.commits[-1]
    xfers = [st for st in give_back.steps if type(st).__name__ == "Xfer"]
    assert xfers and all(st.ep == st.via for st in xfers)  # each returned to its peer (xfer e e)
    assert any(type(st).__name__ == "Write" and st.ep == ENV and P.Leave.from_bytes(next(iter(dict(st.value.items()))))
               == P.Leave() for st in give_back.steps)
    assert sim.incoming == {}  # owns nothing
    assert sim.step().kind != "step"  # n > 0: term is not taken in this activation
    term = sim.step(n=0)
    assert [type(st).__name__ for st in term.steps] == ["Term"]
    assert set(sim.phases[sim.phases.index("Closing"):]) == {"Closing"}


def test_a_one_shot_task_answers_then_ends():
    sim = make(calling())
    sim.settle()
    sim.user(1, {"op": "task", "text": "once"})
    sim.settle()
    assert sim.replies == [{"key": 1, "out": P.ok({"text": "done"})}]
    assert sim.s.closing == "ended" and sim.incoming == {}


def test_without_a_model_every_message_is_refused():
    ref: list = []
    sim = Sim(agent(model_source={"mode": "service", "name": "absent"}, skills=""),
              {"registry": registry(ref), "workspace": workspace({})})
    ref.append(sim)
    sim.settle()
    sim.user(1, {"op": "message", "text": "hi"})
    sim.settle()
    assert sim.replies == [{"key": 1, "out": P.refused("init_failed: no model: not_found")}]


def test_a_subagent_gets_a_narrowed_workspace_and_its_channel_is_closed_when_it_ends():
    """B5: ``agent__delegate``: a one-shot Agent from the subagents' provider, one level shallower;
    a new end to the registry delivered as its environment; the workspace narrowed to ``prefix``
    and a new Auth end derived (same principal) both transferred, never the parent's own ends; its
    answer is the tool's result; when it returns its end, the channel closes."""
    child_answer = P.ok({"text": "child done"})

    def script(req: dict) -> dict:
        if req["messages"][-1]["role"] == "user":
            return result(calls=[{"id": "x", "name": "agent__delegate", "input": {"task": "look", "prefix": "/u/sub"}}])
        return result("parent done")

    ref: list = []
    narrowed, derived = fresh(), fresh()
    sim = Sim(agent(skills="", tools={"workspace": WS, "auth": AUTH}), {
        "registry": registry(ref, {"agents": {"kind": "agents"}}), "model": model(script),
        "workspace": service(lambda r: P.ok({"ep": P.ref(narrowed)}) if r["op"] == "narrow" else P.ok()),
        "agents": service(lambda r: P.ok({"ep": P.ref(sim.give("child"))})),
        "auth": service(lambda r: P.ok({"ep": P.ref(derived)}) if r["op"] == "derive" else P.ok()),
        "mcp": service(lambda r: P.ok({"tools": []})), "child": service(lambda r: None)})
    ref.append(sim)
    sim.names[narrowed], sim.incoming[narrowed] = "narrowed", Counter()
    sim.names[derived], sim.incoming[derived] = "derived", Counter()
    sim.settle()
    assert "agent__delegate" in harness.catalog(sim.s)
    sim.user(1, {"op": "message", "text": "delegate"})
    sim.settle()
    prov = next(r for n, r in sim.sent if n == "agents")
    assert prov["def"]["once"] is True and prov["def"]["limits"]["depth"] == 0
    assert ("workspace", {"op": "narrow", "prefix": "/u/sub", "mode": "r"}) in sim.sent
    assert ("auth", {"op": "derive"}) in sim.sent
    start = sim.commits[-1] if any(type(st).__name__ == "Dup" for st in sim.commits[-1].steps) else \
        next(c for c in sim.commits if any(type(st).__name__ == "Dup" for st in c.steps))
    g = next(e for e, n in sim.names.items() if n == "child")
    kinds = [(type(st).__name__, getattr(st, "ep", None) == g or getattr(st, "via", None) == g) for st in start.steps]
    assert ("Dup", False) in kinds and kinds.count(("Xfer", True)) == 3 and ("Write", True) in kinds
    task = next(r for n, r in sim.sent if n == "child")
    assert task["op"] == "task" and task["tools"] == {"workspace": P.ref(narrowed), "auth": P.ref(derived)}
    assert narrowed not in sim.incoming and derived not in sim.incoming  # given away
    assert sim.s.tools["auth"] == AUTH and AUTH in sim.incoming  # the parent's own end stays
    held = sim.held.pop()
    sim.deliver(g, P.Reply(held[1].key, held[1].req, child_answer))
    sim.settle()
    assert sim.replies == [{"key": 1, "out": P.ok({"text": "parent done"})}]
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"] == [child_answer]
    sim.incoming[g.dual] = Counter()  # the child ended and returned its end
    sim.settle()
    assert sim.s.subagents == {} and g not in sim.incoming and g.dual not in sim.incoming
    assert any(type(st).__name__ == "Close" for st in sim.commits[-1].steps)


def test_the_request_shows_each_call_with_its_result_and_the_skill_index():
    sim = make(calling(("skill__load", {"name": "review"})))
    sim.settle()
    sim.user(1, {"op": "message", "text": "review it"})
    sim.settle()
    req = next(r for n, r in reversed(sim.sent) if n == "model")
    assert "- review: How to review a change." in req["system"]
    tool_msgs = [m for m in req["messages"] if m["role"] == "tool"]
    assert tool_msgs and tool_msgs[0]["content"] == P.ok({"text": SKILL})  # loaded on demand
    assert json.dumps(req)  # a plain JSON request


def full_conversation(recover: bool = False, twice: bool = False) -> Sim:
    """Initialization, a turn with two parallel calls (one through a credential), a follow-up
    during work, a skill loaded, a held call answered after Stop, compaction, Close and ``term``."""
    global FRESH
    FRESH = iter(range(100, 10_000))  # the same end names in every run
    def script(req: dict) -> dict:
        last = req["messages"][-1]
        if last["role"] == "user" and last["text"].startswith("work"):
            return result(calls=[{"id": "a", "name": "sandbox__run", "input": {"argv": ["wc"]}},
                                 {"id": "b", "name": "mcp__word_stats", "input": {"text": "x y"}}])
        if last["role"] == "user" and last["text"] == "skill":
            return result(calls=[{"id": "s", "name": "skill__load", "input": {"name": "review"}}])
        if last["role"] == "user" and last["text"] == "slow":
            return result(calls=[{"id": "w", "name": "sandbox__run", "input": {"argv": ["sleep"]}}])
        return result(f"answer after {len(req['messages'])} messages")

    sim = make(script, held=("sandbox",), tools={"workspace": WS, "auth": AUTH},
               limits={"context_chars": 1200, "keep_chars": 400})
    sim.recover, sim.twice = recover, twice
    sim.settle()
    sim.user(1, {"op": "message", "text": "work " + "w" * 100})
    sim.settle()
    sim.user(2, {"op": "message", "text": "skill"})  # a follow-up while the first turn waits
    sim.settle()
    sim.release()
    sim.settle()
    for k in range(3):
        sim.user(10 + k, {"op": "message", "text": f"more {k} " + "m" * 150})
        sim.settle()
    sim.user(20, {"op": "message", "text": "slow"})
    sim.settle()
    sim.user(21, {"op": "stop"})
    sim.settle()
    sim.release()
    sim.settle()
    sim.user(30, {"op": "close"})
    sim.settle()
    assert sim.step().kind != "step"
    assert [type(st).__name__ for st in sim.step(n=0).steps] == ["Term"]
    return sim


def test_recovery_at_every_commit_boundary_of_a_full_conversation():
    """agent.md §9; A1, P-7: a Worker killed after any commit of a whole conversation, or before
    a commit is applied, changes nothing: the next Worker continues from the committed state alone
    (decoded from its data, a fresh program) and the conversation completes the same, with the same
    calls, answers and transcript."""
    base = full_conversation()
    assert base.s.summary == "SUMMARY"  # the run covers compaction, Stop and Close
    assert [r["key"] for r in base.replies] == [1, 2, 10, 11, 12, 21, 20, 30]
    assert {"key": 20, "out": P.ok({"text": "stopped"})} in base.replies and base.replies[-1]["out"] == P.ok()
    for run in (full_conversation(recover=True), full_conversation(twice=True)):
        assert run.replies == base.replies
        assert run.sent == base.sent
        assert run.s == base.s and run.phases == base.phases
        assert len(run.commits) == len(base.commits)
