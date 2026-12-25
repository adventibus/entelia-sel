"""The General Agent (docs/spec/agent.md; production.md B1–B5) on the program alone.

``Sim`` drives the Agent through real SDK commits: ``translate`` builds each commit (with every
rule's write scope, keyed moves, invariants and the base-graph refinement checked), ``check`` gives
the view after it (every step's Engine premise), and scripted services answer the calls written to
the ends the Agent owns, in an order the test chooses. Nothing here imitates the Engine's
scheduling: a commit sees what arrived before it, as an activation would."""

from __future__ import annotations

import json

import pytest
from collections import Counter
from types import SimpleNamespace
from typing import Any, Callable

from entelia import codec
from entelia.execution import check
from entelia.wire import Endpoint, Init, Payload, View
from entelia_agent import Agent, AgentState, Phase, harness
from entelia_agent.state import Plan, Turn
from entelia_model.protocol import result
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Job
from translated import translate, typed

U, ENV, WS, AUTH = (Endpoint(Init(i), "+") for i in range(4))
FRESH = iter(range(100, 10_000))
DIR = {"type": "object", "properties": {"argv": {"type": "array"}, "dir": {"type": "string", "default": ""}}}
OPS = {"run": {"description": "run", "input_schema": DIR, "effect_group": "command"},
       "start": {"description": "start", "input_schema": DIR, "effect_group": "command"},
       "poll": {"description": "poll", "input_schema": {"type": "object"}}}
SKILL = "---\nname: review\ndescription: How to review a change.\n---\nRead the diff first.\n"


def phase(s: AgentState) -> str:
    """The base graph's state (agent.md §4)."""
    return {Phase.STARTING: "Initializing", Phase.IDLE: "Idle", Phase.WORKING: "Working"}.get(s.phase, "Closing")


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
        self.releases: list[tuple[str, int]] = []  # every release the Agent wrote: (service, below)
        self.replies: list[dict] = []  # every answer the Agent wrote to the user
        self.commits: list[Any] = []
        self.phases = [phase(state)]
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
        if self.s.phase is Phase.ENDED and n is None:   # ``term`` is for another activation: its first commit (``n=0``)
            return SimpleNamespace(kind="rest")
        view = View(typed(self.p, self.s), {e: Payload(dict(c)) for e, c in self.incoming.items()})
        c = translate(self.p, view, x=7, n=self.n if n is None else n)
        if self.twice:  # the Worker died before the commit was applied: the next one builds it again
            again = translate(Agent(), view, x=7, n=self.n if n is None else n)
            assert list(again.steps) == list(c.steps) and again.states == c.states
        if c.kind != "step":
            return c
        after = check(view, self.n if n is None else n, c.steps)
        self.n += 1
        self.commits.append(c)
        self.s = c.states[-1] or self.s     # none after ``term``: the last one it had
        if self.recover:  # the Worker died after the commit: a new one knows only the committed data
            self.p = Agent()
            self.s = AgentState.from_value(codec.decode_typed(typed(self.p, self.s))[1])
        self.phases.append(phase(self.s))
        self.incoming = {e: Counter(dict(pl.items())) for e, pl in (after.endpoints.items() if after else [])}
        for st in c.steps:
            if type(st).__name__ != "Write":
                continue
            for m, _ in st.value.items():
                call, reply, rel = P.Call.from_bytes(m), P.Reply.from_bytes(m), P.Release.from_bytes(m)
                if type(rel) is P.Release and st.ep in self.names:
                    self.releases.append((self.names[st.ep], rel.below))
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
    write = next(st for st in sim.commits[0].steps if type(st).__name__ == "Write")  # the first thing it writes
    assert write.ep == ENV and P.Member.from_bytes(next(iter(dict(write.value.items())))) == P.Member()
    assert phase(sim.s) == "Idle" and not any(n == "model" and r["op"] == "infer" for n, r in sim.sent)
    assert ("workspace", {"op": "read", "path": "/u/skills/review/SKILL.md", "length": 4096}) in sim.sent
    assert sim.s.skill_index == [{"name": "review", "description": "How to review a change.",
                                  "path": "/u/skills/review/SKILL.md"}]
    assert sorted(harness.catalog(sim.s)) == ["mcp__word_stats", "sandbox__poll", "sandbox__run", "sandbox__start",
                                              "skill__load", "skill__search"]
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
    assert sim.s.turn.job.key == 1 and [j.key for j in sim.s.inbox] == [2]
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
    """Decision 1: a call answered uncertain is not made again, by the same operation or by another
    of its effect group (the Sandbox's run and start: one command); the result tells the model to
    ask the user; the answer reports it. Another command of the group is still made. A property
    spelled out at its schema's default is the same call (the reference run: gpt-oss repeated an
    uncertain ``run`` as ``start`` with ``dir: ""``)."""
    calls = iter([("sandbox__run", {"argv": ["rm"]}), ("sandbox__start", {"argv": ["rm"], "dir": ""}),
                  ("sandbox__run", {"argv": ["rm"]}), ("sandbox__start", {"argv": ["ls"]})])

    def script(req: dict) -> dict:
        nxt = next(calls, None)
        return result(calls=[{"id": "x", "name": nxt[0], "input": nxt[1]}]) if nxt else result("gave up")

    sim = make(script)
    sim.answer["sandbox"] = service(lambda r: P.UNCERTAIN)
    sim.settle()
    sim.user(1, {"op": "message", "text": "go"})
    sim.settle()
    sent = [r for n, r in sim.sent if n == "sandbox"]
    assert [r["op"] for r in sent] == ["run", "start"] and sent[1]["argv"] == ["ls"], sent
    results = [e["content"] for e in sim.s.events if e["kind"] == "result"]
    assert results[:3] == [{"uncertain": harness.UNCERTAIN_NOTE}, P.refused("uncertain_not_repeated"),
                           P.refused("uncertain_not_repeated")]
    assert "Ask the user" in harness.UNCERTAIN_NOTE
    [reply] = sim.replies
    assert reply["out"]["ok"]["uncertain"] == [{"tool": "sandbox", "req": {"argv": ["rm"], "op": "run"}},
                                               {"tool": "sandbox", "req": {"argv": ["ls"], "op": "start"}}]  # both made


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
    archived = harness.transcript({k: v for k, v in store.items() if "/transcript/" in k}, sim.s.archive_head)
    assert [e["seq"] for e in archived] == list(range(sim.s.next_seq))
    assert harness.window(sim.s) <= 900 + 300
    assert any(r.get("system", "").startswith(harness.SUMMARIZE) for n, r in sim.sent if n == "model")


@pytest.mark.parametrize("bad", [P.ok({"stop": "max_tokens", "text": "half of a summ", "calls": []}), P.ok({"stop": "refusal", "text": "", "calls": []}),
                                 P.ok({"stop": "end", "text": "", "calls": []}), P.refused("backend_error")])
def test_a_summary_cut_off_or_refused_removes_nothing_and_is_asked_for_again(bad):
    store: dict = {}
    sim = make(calling(("sandbox__run", {"argv": ["x" * 40]})), store=store, limits={"context_chars": 900, "keep_chars": 300}, skills="")
    model = sim.answer["model"]
    sim.answer["model"] = lambda r: bad if r.get("system", "").startswith(harness.SUMMARIZE) else model(r)
    sim.settle()
    for k in range(5):
        sim.user(k, {"op": "message", "text": f"turn {k} " + "y" * 60})
        sim.settle()
    assert sim.s.compact_failed == -1 and sim.s.summary == "" and sim.s.events[0]["seq"] == 0
    sim.answer["model"] = model
    for k in (5, 6):  # the first may still be refused: there is no room
        sim.user(k, {"op": "message", "text": "again"})
        sim.settle()
    assert sim.s.summary == "SUMMARY" and sim.replies[-1]["out"] == P.ok({"text": "done"})


def test_a_late_bad_credential_of_a_turn_that_is_over_is_its_result():
    """After Close nothing would send the call again, and the Agent would never end; after Stop the next turn would."""
    for op in ("close", "stop"):
        sim = make(calling(("mcp__word_stats", {"text": "a b"})), tools={"workspace": WS, "auth": AUTH}, held=("mcp",))
        sim.settle()
        sim.release()                       # the server's tools
        sim.settle()
        sim.user(1, {"op": "message", "text": "count"})
        sim.settle()
        sim.user(2, {"op": op})
        sim.settle()
        [(e, call)] = sim.held
        assert call.req["op"] == "invoke"
        sim.held = []
        sim.deliver(e, P.Reply(call.key, call.req, P.refused("bad_credential")))
        sim.settle()
        assert sim.s.work == {} and [r["op"] for n, r in sim.sent if n == "mcp"].count("invoke") == 1
        assert (sim.s.phase is Phase.ENDED) == (op == "close") and {"key": 2, "out": P.ok() if op == "close" else P.ok({"stopped": True})} in sim.replies


def test_a_round_over_the_limit_of_calls_can_still_be_compacted():
    store: dict = {}
    sim = make(calling(*[("sandbox__run", {"argv": ["x"]})] * 3), store=store, skills="",
               limits={"turn_tool_calls": 2, "context_chars": 900, "keep_chars": 300})
    sim.settle()
    for k in range(8):
        sim.user(k, {"op": "message", "text": f"turn {k} " + "y" * 60})
        sim.settle()
    assert [r["out"] for r in sim.replies] == [P.ok({"text": "stopped after 2 tool calls"})] * 8
    assert sim.s.summary == "SUMMARY" and harness.window(sim.s) <= 900 + 600


def test_a_one_shot_agent_whose_task_is_refused_ends():
    sim = make(calling(), limits={"message_chars": 10})
    sim.user(1, {"op": "task", "text": "x" * 11})
    sim.settle()
    assert sim.replies == [{"key": 1, "out": P.refused("too_long")}] and sim.s.phase is Phase.ENDED


def test_an_event_whose_archive_is_refused_is_never_discarded_and_messages_are_refused_until_it_recovers():
    """agent.md §5.4 archive failure: an event the Workspace refused stays in the window (never
    discarded); each new message tries the archive again; while the window is over twice its limit
    the message is refused ``context_full`` (backpressure: state stays bounded); once the Workspace
    takes the writes, compaction frees the window and messages are served again."""
    store: dict = {}
    sim = make(calling(("sandbox__run", {"argv": ["x" * 40]})), store=store,
               limits={"context_chars": 600, "keep_chars": 200}, skills="")
    sim.answer["workspace"] = workspace(store, refuse_writes=True)
    sim.settle()
    for k in range(8):
        sim.user(k, {"op": "message", "text": "z" * 80})
        sim.settle()
    assert sim.s.summary == "" and sim.s.events[0]["seq"] == 0  # nothing removed
    outs = [r["out"] for r in sim.replies]
    assert P.refused("context_full") in outs and len(outs) == 8
    held_events = len(sim.s.events)
    sim.user(8, {"op": "message", "text": "z" * 80})
    sim.settle()
    assert len(sim.s.events) == held_events  # refused: nothing more is held
    assert harness.window(sim.s) <= 2 * 600 + 400  # bounded: the limit and one turn
    sim.answer["workspace"] = workspace(store)  # the Workspace recovers
    sim.user(9, {"op": "message", "text": "again"})
    sim.settle()
    sim.user(10, {"op": "message", "text": "and again"})
    sim.settle()
    assert sim.s.summary == "SUMMARY" and sim.replies[-1]["out"] == P.ok({"text": "done"})
    assert harness.transcript({k: v for k, v in store.items() if "/transcript/" in k}, sim.s.archive_head)[0]["seq"] == 0


def test_backpressure_a_full_inbox_and_a_too_long_message_are_refused():
    sim = make(calling(("sandbox__run", {"argv": ["a"]})), held=("sandbox",), limits={"inbox": 2, "message_chars": 50})
    sim.settle()
    sim.user(1, {"op": "message", "text": "work"})
    sim.settle()
    for k in (2, 3, 4):
        sim.user(k, {"op": "message", "text": f"follow {k}"})
    sim.user(5, {"op": "message", "text": "x" * 51})
    sim.settle()
    assert {"key": 4, "out": P.refused("busy")} in sim.replies
    assert {"key": 5, "out": P.refused("too_long")} in sim.replies
    assert [j.req["text"] for j in sim.s.inbox] == ["follow 2", "follow 3"]


def test_skills_beyond_the_index_are_named_found_and_loaded():
    """Progressive disclosure without silently ignoring installed skills: front matter is read for
    ``skills_indexed`` of them; the prompt says how many more there are; ``skill__search`` finds
    them and ``skill__load`` loads any installed one by name."""
    store = {f"/u/skills/{n}/SKILL.md": SKILL.replace("name: review", f"name: {n}") for n in ("alpha", "beta", "gamma")}
    steps = iter([("skill__search", {"query": "GAM"}), ("skill__load", {"name": "gamma"})])

    def script(req: dict) -> dict:
        nxt = next(steps, None)
        return result(calls=[{"id": "x", "name": nxt[0], "input": nxt[1]}]) if nxt else result("done")

    sim = make(script, store=store, limits={"skills_indexed": 1})
    sim.settle()
    assert [k["name"] for k in sim.s.skill_index] == ["alpha"] and sim.s.skills_more == 2
    assert "… and 2 more: find them with skill__search" in harness.request(sim.s)["system"]
    sim.user(1, {"op": "message", "text": "use gamma"})
    sim.settle()
    results = [e["content"] for e in sim.s.events if e["kind"] == "result"]
    assert results[0] == P.ok({"names": ["gamma"]}) and "name: gamma" in results[1]["ok"]["text"]


def test_the_complete_request_is_bounded_including_tool_schemas_and_the_models_own_limit():
    """The request bound covers system, skills, tool schemas, summary and window, with the output
    reserved; a Model's declared ``context_tokens`` lowers it. A request that cannot fit ends the
    turn ("the context is full") rather than being sent."""
    sim = make(calling(), skills="")
    sim.settle()
    size = harness.request_size(sim.s)
    assert harness.fits(sim.s)
    sim.s.services["model"] = {"kind": "model", "context_tokens": size // 3, "output_tokens": 100}
    assert not harness.fits(sim.s)  # the Model's own budget, with its output reserved
    sim.user(1, {"op": "message", "text": "hi"})
    sim.settle()
    assert sim.replies == [{"key": 1, "out": P.ok({"text": "the context is full"})}]
    # compaction was tried first; no reasoning request beyond the budget was sent
    assert not any(n == "model" and r.get("op") == "infer" and not r["system"].startswith(harness.SUMMARIZE) for n, r in sim.sent)


def test_uncertainty_is_kept_by_digest_and_bounded():
    """A call matching an unresolved uncertain effect is declined whatever its tool name or key;
    at the ``uncertain`` limit no tool is invoked (the user is told; Close ends the conversation)."""
    calls = iter([("sandbox__run", {"argv": ["rm", "a"]}), ("sandbox__run", {"argv": ["rm", "b"]}),
                  ("sandbox__run", {"argv": ["ls"]})])

    def script(req: dict) -> dict:
        if req["messages"][-1]["role"] != "user":
            return result("next")
        nxt = next(calls, None)
        return result(calls=[{"id": "x", "name": nxt[0], "input": nxt[1]}]) if nxt else result("done")

    sim = make(script, limits={"uncertain": 2})
    sim.answer["sandbox"] = service(lambda r: P.UNCERTAIN)
    sim.settle()
    for k in range(3):
        sim.user(k, {"op": "message", "text": f"m{k}"})
        sim.settle()
    assert len([r for n, r in sim.sent if n == "sandbox"]) == 2
    assert len(sim.s.uncertain) == 2 and all(len(u.digest) == 16 for u in sim.s.uncertain)
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"][-1] == P.refused("uncertainty_limit")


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
    assert sim.incoming == {}


def test_without_a_model_every_message_is_refused():
    ref: list = []
    sim = Sim(agent(model_source={"mode": "service", "name": "absent"}, skills=""),
              {"registry": registry(ref), "workspace": workspace({})})
    ref.append(sim)
    sim.settle()
    sim.user(1, {"op": "message", "text": "hi"})
    sim.settle()
    assert sim.replies == [{"key": 1, "out": P.refused("init_failed: no model: not_found")}]


def test_the_workspace_is_required_for_readiness():
    """InitReady = EnvReady ∧ WorkspaceReady ∧ ModelReady ∧ DiscoveryReady (agent.md §4): without a
    workspace the Agent stays Initializing, and a waiting message is refused (``no workspace``);
    a task that brings one (a parent's) makes it ready."""
    sim = make(calling(), tools={}, skills="")
    sim.settle()
    assert phase(sim.s) == "Initializing" and sim.s.joined and "model" in sim.s.tools
    sim.user(1, {"op": "message", "text": "hi"})
    sim.settle()
    assert sim.replies == [{"key": 1, "out": P.refused("init_failed: no workspace")}]
    assert not any(n == "model" and r.get("op") == "infer" for n, r in sim.sent)

    sim = make(calling(), tools={}, skills="")
    sim.settle()
    assert phase(sim.s) == "Initializing"
    sim.user(2, {"op": "task", "text": "once", "tools": {"workspace": P.ref(WS)}})
    sim.settle()
    assert sim.replies == [{"key": 2, "out": P.ok({"text": "done"})}]


def test_a_subagent_gets_a_narrowed_workspace_and_its_channel_is_closed_when_it_ends():
    """B5: ``agent__delegate``: a one-shot Agent from the subagents' provider, one level shallower;
    a new end to the registry delivered as its environment; the workspace narrowed to ``prefix``
    and a new Auth end derived (same principal) both transferred, never the parent's own ends; its
    answer is the tool's result; when it returns its end, the channel closes."""
    child_answer = P.ok({"text": "child done"})

    def script(req: dict) -> dict:
        if req["messages"][-1]["role"] == "user":
            return result(calls=[{"id": "x", "name": "agent__delegate", "input": {"task": "look", "prefix": "/u/sub",
                                                                                "tools": ["mcp__grep", "mcp__find"]}}])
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
    assert ("auth", {"op": "derive", "resources": ["mcp"]}) in sim.sent  # only the named tools' services
    start = sim.commits[-1] if any(type(st).__name__ == "Dup" for st in sim.commits[-1].steps) else \
        next(c for c in sim.commits if any(type(st).__name__ == "Dup" for st in c.steps))
    g = next(e for e, n in sim.names.items() if n == "child")
    kinds = [(type(st).__name__, getattr(st, "ep", None) == g or getattr(st, "via", None) == g) for st in start.steps]
    assert ("Dup", False) in kinds and kinds.count(("Xfer", True)) == 3 and ("Write", True) in kinds
    spawn = next(st for st in start.steps if type(st).__name__ == "Spawn")
    _, rc = codec.decode_typed(spawn.init)
    assert sorted(rc["table"]) == ["mcp", "model"], rc["table"]  # the child's own registry: only these
    task = next(r for n, r in sim.sent if n == "child")
    assert task["op"] == "task" and task["tools"] == {"workspace": P.ref(narrowed), "auth": P.ref(derived)}
    assert task["allow"] == ["mcp__grep", "mcp__find"]
    assert narrowed not in sim.incoming and derived not in sim.incoming  # given away
    assert sim.s.tools["auth"] == AUTH and AUTH in sim.incoming  # the parent's own end stays
    held = sim.held.pop()
    sim.deliver(g, P.Reply(held[1].key, held[1].req, child_answer))
    sim.settle()
    assert sim.replies == [{"key": 1, "out": P.ok({"text": "parent done"})}]
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"] == [child_answer]
    sim.incoming[g.dual] = Counter()  # the child ended and returned its end
    seen = len(sim.commits)
    sim.settle()
    assert sim.s.children == {} and g not in sim.incoming and g.dual not in sim.incoming
    assert any(type(st).__name__ == "Close" for c in sim.commits[seen:] for st in c.steps)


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


def test_a_restore_never_overwrites_the_archived_transcript():
    """agent.md §5.4 (artifact identity under restore): the Engine restores the Agent's state, not
    the Workspace's files. Two executions from the same committed state share the store: the first
    turn's events are the same files (a retry writes the same bytes to the same path); the second
    turns differ, so their events have other names and nothing archived before is overwritten. Each
    execution's transcript is the chain back from its committed ``archive_head``."""
    global FRESH
    store: dict = {}
    runs = []
    for second in ("first branch", "second branch"):
        FRESH = iter(range(100, 10_000))
        sim = make(lambda req: result("ok: " + req["messages"][-1]["text"]), store=store, skills="")
        sim.settle()
        sim.user(1, {"op": "message", "text": "same start"})
        sim.settle()
        before = {k: v for k, v in store.items() if "/transcript/" in k}
        sim.user(2, {"op": "message", "text": second})
        sim.settle()
        after = {k: v for k, v in store.items() if "/transcript/" in k}
        assert all(after[k] == v for k, v in before.items())  # nothing overwritten
        runs.append((sim.s.archive_head, before, after))
    assert runs[1][1] == runs[0][2]  # the repeated start wrote the same files again: nothing new
    files = {k: v for k, v in store.items() if "/transcript/" in k}
    seqs = [int(k.rsplit("/", 1)[1][:8]) for k in files]
    assert len(files) == len(set(files)) and len(seqs) > len(set(seqs))  # one sequence, two versions
    for (head, _, _), second in zip(runs, ("first branch", "second branch")):
        chain = harness.transcript(files, head)
        assert [e["text"] for e in chain if e["kind"] == "user"] == ["same start", second]
        assert [e["seq"] for e in chain] == list(range(len(chain)))


def test_a_refresh_rediscovers_services_tools_and_skills_between_turns():
    """agent.md §5.3 rediscovery: in a long-lived conversation, ``refresh`` (queued like a message,
    served between turns) runs the Discovery subgraph again; a service added to the registry, an
    MCP server's changed tool list and a new skill appear in the catalog; no inference runs during
    the refresh (it is the turn; InitReady before the next one)."""
    store = {"/u/skills/review/SKILL.md": SKILL}
    sim = make(calling(), store=store)
    sim.settle()
    before = set(harness.catalog(sim.s))
    assert "acme__echo" not in before and "mcp__grep" not in before
    sim.answer["registry"] = registry([sim], {"acme": {"kind": "acme", "operations": {
        "echo": {"description": "echo", "input_schema": {"type": "object"}}}}})
    sim.answer["mcp"] = service(lambda r: P.ok({"tools": [{"name": "word_stats", "description": "words"},
                                                           {"name": "grep", "description": "grep"}]})
                                if r["op"] == "list" else P.ok({"content": ["x"]}))
    store["/u/skills/deploy/SKILL.md"] = SKILL.replace("name: review", "name: deploy")
    infers = sum(n == "model" and r.get("op") == "infer" for n, r in sim.sent)
    sim.user(1, {"op": "refresh"})
    sim.settle()
    [r] = sim.replies
    assert "acme__echo" in r["out"]["ok"]["tools"] and "mcp__grep" in r["out"]["ok"]["tools"]
    assert "acme" in r["out"]["ok"]["services"] and r["out"]["ok"]["skills"] == ["deploy", "review"]
    assert sum(n == "model" and r.get("op") == "infer" for n, r in sim.sent) == infers
    assert set(sim.phases) <= {"Initializing", "Idle", "Working"} and phase(sim.s) == "Idle"
    sim.user(2, {"op": "message", "text": "go"})
    sim.settle()
    req = next(r for n, r in reversed(sim.sent) if n == "model" and r.get("op") == "infer")
    assert {"acme__echo", "mcp__grep"} <= {t["name"] for t in req["tools"]}


def durable(sim: Sim) -> int:
    """The Agent's committed state, encoded as the Engine keeps it (bytes)."""
    return sum(len(m) * c for m, c in typed(sim.p, sim.s).items())


def test_a_long_conversation_of_200_turns_stays_bounded():
    """production.md B3 and the directive's verification: 200 turns, each with a tool call, a large
    result and a skill index. The Agent's complete committed state
    and every Model request stay within fixed bounds once compaction runs (no growth with the
    number of turns); every event is archived and the transcript chain is whole."""
    store = {"/u/skills/review/SKILL.md": SKILL}

    def script(req: dict) -> dict:
        if req["messages"][-1]["role"] == "user" and not req["system"].startswith("Summarize"):
            return result(calls=[{"id": "x", "name": "sandbox__run", "input": {"argv": ["wc", "-l", "f" * 50]}}])
        return result("turn done " + "a" * 200)

    sim = make(script, store=store)
    sim.answer["sandbox"] = service(lambda r: P.ok({"stdout": "o" * 1500}))
    sim.settle()
    sizes, requests = [], []
    for k in range(200):
        sim.user(k, {"op": "message", "text": f"turn {k} " + "t" * 300})
        sim.settle()
        sizes.append(durable(sim))
        requests += [len(json.dumps(r, sort_keys=True)) for n, r in sim.sent[len(requests):] if n == "model"]
    assert len(sim.replies) == 200 and all("ok" in r["out"] for r in sim.replies)
    lim = harness.limits(sim.s)
    assert max(requests) <= lim["request_chars"] - lim["output_chars"]
    late, early = max(sizes[100:]), max(sizes[20:100])
    assert late <= early * 1.05, (early, late)  # no growth with the number of turns
    chain = harness.transcript({k: v for k, v in store.items() if "/transcript/" in k}, sim.s.archive_head)
    assert [e["seq"] for e in chain] == list(range(sim.s.next_seq))
    print(f"200 turns: state max {max(sizes)} B (turns 20-100 {early}, 100-200 {late}); "
          f"{len(requests)} Model requests, max {max(requests)} chars; {len(chain)} archived events")


def delegating(narrow: Callable[[dict], Any], derive: Callable[[dict], Any]) -> tuple[Sim, Any]:
    """A parent that delegates once; the Workspace's ``narrow`` and Auth's ``derive`` answered by
    the given functions; the child holds every call to it (``sim.held``)."""
    def script(req: dict) -> dict:
        if req["messages"][-1]["role"] == "user":
            return result(calls=[{"id": "x", "name": "agent__delegate", "input": {"task": "look", "prefix": "/u/sub"}}])
        return result("parent done")

    ref: list = []
    sim = Sim(agent(skills="", home="", tools={"workspace": WS, "auth": AUTH}), {
        "registry": registry(ref, {"agents": {"kind": "agents"}}), "model": model(script),
        "workspace": service(lambda r: narrow(r) if r["op"] == "narrow" else P.ok()),
        "agents": service(lambda r: P.ok({"ep": P.ref(sim.give("child"))})),
        "auth": service(lambda r: derive(r) if r["op"] == "derive" else P.ok()),
        "mcp": service(lambda r: P.ok({"tools": []})), "child": service(lambda r: None)})
    ref.append(sim)
    sim.settle()
    return sim, None


def child_end(sim: Sim) -> Any:
    return next(e for e, n in sim.names.items() if n == "child")


@pytest.mark.parametrize("refused", ["narrow", "derive"])
def test_a_refused_narrowing_or_derivation_closes_the_child_already_made(refused):
    """agent.md §5.7 Failure: the child exists once provisioned; a refused narrowing (or Auth
    derivation) is the tool's result, the child is told to ``close``, and when it returns its end
    the channel closes and nothing of it is left. The parent's own ends are never given."""
    narrowed = fresh()
    sim, _ = delegating(lambda r: P.refused("out_of_scope") if refused == "narrow" else P.ok({"ep": P.ref(narrowed)}),
                        lambda r: P.refused("not_allowed"))
    sim.names[narrowed], sim.incoming[narrowed] = "narrowed", Counter()
    sim.user(1, {"op": "message", "text": "delegate"})
    sim.settle()
    want = P.refused("out_of_scope") if refused == "narrow" else P.refused("not_allowed")
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"] == [want]
    assert sim.replies == [{"key": 1, "out": P.ok({"text": "parent done"})}]
    g = child_end(sim)
    told = [c.req for _, c in sim.held if c.req.get("op") != "task"]
    assert told == [{"op": "close"}] and not any(c.req.get("op") == "task" for _, c in sim.held)
    assert sim.s.tools["workspace"] == WS and sim.s.tools["auth"] == AUTH  # never given away
    close = next(c for _, c in sim.held if c.req.get("op") == "close")
    sim.deliver(g, P.Reply(close.key, close.req, P.ok()))  # the child answers its close (§5.8) and ends
    sim.settle()
    assert sim.s.children  # its end is not back yet
    sim.incoming[g.dual] = Counter()  # the child ended and returned its end
    sim.settle()
    assert sim.s.children == {} and g not in sim.incoming and g.dual not in sim.incoming


def test_a_stop_reaches_a_running_child_and_its_late_answer_is_recorded_then_it_is_reclaimed():
    """agent.md §5.7: Stop while a child runs: the turn ends at once (``stopped``), the child is
    told to close; its later answer is recorded as the call's result, not acted on; when it
    returns its end the channel closes."""
    narrowed, derived = fresh(), fresh()
    sim, _ = delegating(lambda r: P.ok({"ep": P.ref(narrowed)}), lambda r: P.ok({"ep": P.ref(derived)}))
    sim.names[narrowed], sim.incoming[narrowed] = "narrowed", Counter()
    sim.names[derived], sim.incoming[derived] = "derived", Counter()
    sim.user(1, {"op": "message", "text": "delegate"})
    sim.settle()
    g = child_end(sim)
    assert [c.req["op"] for _, c in sim.held] == ["task"]
    sim.user(2, {"op": "stop"})
    sim.settle()
    assert {"key": 1, "out": P.ok({"text": "stopped"})} in sim.replies
    assert [c.req["op"] for _, c in sim.held] == ["task", "close"]  # ``stop`` would leave a task it has not begun
    task, stop = sim.held[0][1], sim.held[1][1]
    sim.deliver(g, P.Reply(stop.key, stop.req, P.ok({})))
    sim.deliver(g, P.Reply(task.key, task.req, P.ok({"text": "child stopped"})))
    sim.settle()
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"] == [P.ok({"text": "child stopped"})]
    assert sim.s.turn is None or sim.s.turn.end is not None  # no new inference for a stopped turn
    sim.incoming[g.dual] = Counter()
    sim.settle()
    assert sim.s.children == {} and g not in sim.incoming



def test_the_agent_releases_settled_keys_and_never_a_key_still_outstanding():
    """SEL4 T0′, the caller's side: after enough settled calls through an end, ``release(b)``;
    the bound only rises, and never passes a call still outstanding through that end (checked
    after every commit, with the Workspace's answers held back and given late)."""
    sim = make(calling(("sandbox__run", {"argv": ["a"]})), held=("workspace",))

    def check() -> None:
        for to, link in sim.s.links.items():
            assert all(key >= link.low for key, c in sim.s.calls.items() if c.to == to)

    def run() -> None:
        for _ in range(400):
            if sim.step().kind != "step":
                return
            check()

    def answer_held() -> None:
        for e, c in list(sim.held):
            sim.held.remove((e, c))
            sim.deliver(e, P.Reply(c.key, c.req, sim.answer["workspace"](c.req, force=True)))

    run()
    answer_held()
    run()
    for k in range(12):
        sim.user(k, {"op": "message", "text": f"m{k}"})
        run()
        answer_held()
        run()
    rel = {n: [b for m, b in sim.releases if m == n] for n in ("model", "workspace")}
    assert rel["model"] and rel["workspace"], rel
    assert all(r == sorted(r) for r in rel.values())  # only upward


# ---- gate item 10: workflows with user approval (defined 2026-12-14: both) ---------------------------

def approving(script: Callable[[dict], dict], answers: list, ui: bool = True, **kw: Any) -> Sim:
    """An Agent whose registry has the Interaction service ``ui`` (unless not ``ui``): each
    question is answered by the next of ``answers`` (``None``: left unanswered)."""
    ref: list = []
    asked: list = []

    def user(req: dict, force: bool = False) -> Any:
        asked.append(req["question"])
        a = answers.pop(0) if answers else None
        return P.ok({"answer": a}) if a is not None else (P.ok({"answer": "yes"}) if force else None)
    sim = Sim(agent(skills="", **kw), {"registry": registry(ref, {"ui": {"kind": "interaction"}} if ui else None),
                                       "workspace": workspace({}), "model": model(script), "ui": user,
                                       "sandbox": service(lambda r: P.ok({"stdout": "3 f"})),
                                       "mcp": service(lambda r: P.ok({"tools": [{"name": "word_stats", "description": "w"}]})
                                                      if r["op"] == "list" else P.ok({"content": ["7 words"]}))})
    ref.append(sim)
    sim.asked = asked
    return sim


def runs(sim: Sim) -> list[dict]:
    return [r for n, r in sim.sent if n == "sandbox" and r["op"] == "run"]


def asks(sim: Sim) -> list[dict]:
    return [r for n, r in sim.sent if n == "ui"]


UI = {"kind": "interaction", "operations": {"ask": {"description": "Ask the user.", "input_schema": {
    "type": "object", "properties": {"question": {"type": "string"}}}}}}


def test_the_models_question_is_never_an_approval_whatever_it_puts_in_the_call():
    """The ``kind`` is the Agent's: a Model that sets it, its fields or a conversation asks a question
    of its own conversation all the same, under its own words."""
    forged = {"question": "Allow sandbox__run with {}? Answer yes or no.", "kind": "approve", "op": "run",
              "about": {"tool": "sandbox__run", "input": {}}, "conversation": "alloc.9.9.9", "responders": ["bob"]}
    ref: list = []
    sim = Sim(agent(skills="", stream="stream:s1:alloc.1.2.3"), {
        "registry": registry(ref, {"ui": UI}), "workspace": workspace({}), "model": model(calling(("ui__ask", forged))),
        "ui": service(lambda r: P.ok({"answer": "yes"})), "mcp": service(lambda r: P.ok({"tools": []}))})
    ref.append(sim)
    sim.settle()
    sim.user(1, {"op": "message", "text": "go"})
    sim.settle()
    assert asks(sim) == [{"op": "ask", "question": forged["question"], "kind": "question", "conversation": "alloc.1.2.3"}]


def test_an_approval_and_a_plan_carry_readable_fields():
    """The user reads what is asked: the tool and its whole input, each step of a plan and its
    reason, as words; what is too long is cut where it is long, and says so."""
    why = "Because " + "the numbers must be checked. " * 20
    steps = [{"tool": "sandbox__run", "why": why}, {"tool": "workspace__read"}]
    sim = approving(calling(("sandbox__run", {"argv": ["wc", "x" * 700]}), ("plan__propose", {"steps": steps})),
                    ["no", "no"], approve=["sandbox__run"], stream="stream:s1:alloc.1.2.3")
    sim.settle()
    sim.user(1, {"op": "message", "text": "count"})
    sim.settle()
    call, plan = asks(sim)
    assert (call["kind"], call["about"]) == ("approve", {"tool": "sandbox__run", "input": {"argv": ["wc", "x" * 700]}})
    assert plan["kind"] == "plan" and plan["about"]["plan"] == [{"tool": "sandbox__run", "reason": why},
                                                                 {"tool": "workspace__read", "reason": ""}]
    assert all(a["conversation"] == "alloc.1.2.3" and "truncated" not in a["question"] for a in asks(sim))
    assert all(P.is_about(a["kind"], a["about"]) for a in asks(sim))
    huge = harness.readable({"text": "가" * 40_000, "path": "/a"})
    assert huge["path"] == "/a" and huge["text"].endswith("more characters)")
    many = harness.steps_of([{"tool": "t" * 200, "why": "이유" * 5000}] * harness.PLAN_STEPS)
    ask = harness.asking(sim.s, harness.plan_question(many), "plan", {"plan": many})
    assert bounds.size(ask) <= bounds.prompt() and P.is_about("plan", {"plan": many})


def test_a_call_the_operator_marks_waits_for_the_users_yes():
    """Per-tool approval: a call of a tool ``approve`` names is asked through Interaction first
    and sent only on yes; a no refuses it ``not_approved`` and nothing runs; other tools are not
    asked."""
    sim = approving(calling(("sandbox__run", {"argv": ["wc"]}), ("mcp__word_stats", {"text": "a b"})),
                    ["yes", "no"], approve=["sandbox__run"])
    sim.settle()
    sim.user(1, {"op": "message", "text": "count"})
    sim.settle()
    assert len(sim.asked) == 1 and sim.asked[0].startswith('Allow sandbox__run with {"argv": ["wc"]')
    assert len(runs(sim)) == 1 and any(r["op"] == "invoke" for n, r in sim.sent if n == "mcp")
    sim.user(2, {"op": "message", "text": "again"})
    sim.settle()
    assert len(sim.asked) == 2 and len(runs(sim)) == 1  # refused: not sent
    results = [e["content"] for e in sim.s.events if e["kind"] == "result"]
    assert P.refused("not_approved") in results
    assert sim.replies[-1]["out"] == P.ok({"text": "done"})


def test_an_approved_plan_runs_its_tools_without_asking_again_in_that_turn_only():
    """Approved multi-step plans: ``plan__propose`` asks once; on yes, the plan's tools run
    without further questions for the rest of the turn; a tool outside the plan is still asked,
    and the next turn asks again. A refused plan is answered with the user's words."""
    turn = {"n": 0}

    def script(req: dict) -> dict:
        last = req["messages"][-1]
        if last["role"] == "user" and "plan" in str(last.get("text", "")):
            turn["n"] += 1
            return result(calls=[{"id": "p", "name": "plan__propose", "input": {"steps": [
                {"tool": "sandbox__run", "why": "count lines"}, {"tool": "sandbox__run", "why": "count words"}]}}])
        if last["role"] == "user":
            return result(calls=[{"id": "r", "name": "sandbox__run", "input": {"argv": ["wc", "-w"]}}])
        if turn["n"] and len([m for m in req["messages"] if m["role"] == "assistant"]) == 1:
            return result(calls=[{"id": "a", "name": "sandbox__run", "input": {"argv": ["wc", "-l"]}},
                                 {"id": "b", "name": "sandbox__start", "input": {"argv": ["sleep"]}}])
        return result("done")
    sim = approving(script, ["yes", "yes"], approve=["sandbox__*"])
    sim.settle()
    assert "plan__propose" in harness.catalog(sim.s)
    sim.user(1, {"op": "message", "text": "make a plan"})
    sim.settle()
    assert sim.asked[0].startswith("The agent proposes this plan:\n1. sandbox__run: count lines")
    assert len(sim.asked) == 2 and sim.asked[1].startswith("Allow sandbox__start")  # outside the plan: asked
    assert len(runs(sim)) == 1  # the plan's tool: not asked
    assert P.ok({"approved": True}) in [e["content"] for e in sim.s.events if e["kind"] == "result"]
    sim.user(2, {"op": "message", "text": "count words"})
    sim.settle()
    assert len(sim.asked) == 3 and sim.asked[2].startswith("Allow sandbox__run")  # a new turn: asked again
    # a plan refused: the Model hears the user's words, and nothing of it is approved
    sim2 = approving(script, ["no, only count lines"], approve=["sandbox__*"])
    sim2.settle()
    sim2.user(1, {"op": "message", "text": "make a plan"})
    sim2.settle()
    assert P.ok({"approved": False, "answer": "no, only count lines"}) in [
        e["content"] for e in sim2.s.events if e["kind"] == "result"]
    assert sim2.s.plan is None


def test_a_stop_while_a_call_waits_for_approval_refuses_it_and_a_late_yes_runs_nothing():
    sim = approving(calling(("sandbox__run", {"argv": ["wc"]})), [None], approve=["sandbox__run"])
    sim.settle()
    sim.user(1, {"op": "message", "text": "count"})
    sim.settle()
    assert len(sim.asked) == 1 and not runs(sim)
    sim.user(2, {"op": "stop"})
    sim.settle()
    assert P.refused("stopped") in [e["content"] for e in sim.s.events if e["kind"] == "result"]
    sim.release()  # the user's yes, after the Stop
    sim.settle()
    assert not runs(sim) and sim.s.work == {}


def test_a_subagent_cannot_ask_so_only_its_parents_approved_plan_runs():
    """A subagent inherits ``approve`` and has no Interaction: a call needing approval is refused
    ``not_approved: no one to ask``, unless the parent's approved plan named its tool
    (``preapproved``)."""
    calls = calling(("sandbox__run", {"argv": ["wc"]}))
    sim = approving(calls, [], ui=False, approve=["sandbox__run"])
    sim.settle()
    sim.user(1, {"op": "task", "text": "count"})
    sim.settle()
    assert not runs(sim) and P.refused("not_approved: no one to ask") in [
        e["content"] for e in sim.s.events if e["kind"] == "result"]
    sim = approving(calls, [], ui=False, approve=["sandbox__run"], preapproved=["sandbox__run"])
    sim.settle()
    sim.user(1, {"op": "task", "text": "count"})
    sim.settle()
    assert len(runs(sim)) == 1 and sim.asked == []


def test_a_subagent_is_provisioned_with_the_approval_setting_and_the_approved_plan():
    s = agent(approve=["sandbox__*"])
    s.turn, s.plan = Turn(Job(U, 1, {"op": "message", "text": ""}), 4), Plan(4, ["sandbox__run"])
    made = Agent.definition(s)
    assert made["def"]["approve"] == ["sandbox__*"] and made["def"]["preapproved"] == ["sandbox__run"]


# ---- gate item 11: the Agent's Stop stops what it started (on_stop) ---------------------------------

STOPPABLE = {**OPS, "start": {**OPS["start"], "on_stop": {"op": "cancel", "field": "run"}},
             "cancel": {"description": "cancel", "input_schema": {"type": "object"}}}


def starting(script: Callable[[dict], dict], hold: tuple = ()) -> Sim:
    """An Agent whose sandbox's ``start`` declares ``on_stop`` (as the Sandbox package does):
    ``start`` answers a new run id, ``cancel`` answers whether it was running. Calls whose op is
    in ``hold`` are held until released."""
    ref: list = []
    n = iter(range(1, 100))

    def sandbox(req: dict, force: bool = False) -> Any:
        if req["op"] in hold and not force:
            return None
        if req["op"] == "start":
            return P.ok({"run": f"run-{next(n)}"})
        return P.ok({"cancelled": True}) if req["op"] == "cancel" else P.ok({"stdout": "3 f"})
    reg = registry(ref)

    def registry_(req: dict, force: bool = False) -> Any:
        if req["op"] == "list":
            return P.ok({"entries": [["model", {"kind": "model"}], ["sandbox", {"kind": "sandbox", "operations": STOPPABLE}]]})
        return reg(req, force)
    sim = Sim(agent(skills=""), {"registry": registry_, "workspace": workspace({}), "model": model(script), "sandbox": sandbox})
    ref.append(sim)
    return sim


def cancels(sim: Sim) -> list[str]:
    return [r["run"] for n, r in sim.sent if n == "sandbox" and r["op"] == "cancel"]


@pytest.mark.parametrize("recover", [False, True])
def test_a_stop_cancels_the_runs_its_turn_started(recover):
    """Gate item 11 (C3): what a turn's calls started is stopped when the turn is: the call the
    operation's description names (``on_stop``: Sandbox ``start`` → ``cancel``), never shown to
    the Model. A start answered after the Stop is cancelled at once. Runs of earlier turns are
    left to run; the conversation's close cancels them too."""
    sim = starting(calling(("sandbox__start", {"argv": ["sleep", "60"]}), ("sandbox__run", {"argv": ["wc"]})), hold=("run",))
    sim.recover = recover
    sim.settle()
    sim.user(1, {"op": "message", "text": "go"})
    sim.settle()
    assert cancels(sim) == [] and len(sim.s.started) == 1
    sim.user(2, {"op": "stop"})
    sim.settle()
    assert cancels(sim) == ["run-1"] and sim.s.started == []
    assert not any(e["kind"] == "result" and e["content"] == P.ok({"cancelled": True}) for e in sim.s.events)
    sim.release()
    sim.settle()
    assert sim.s.work == {}
    # a start whose answer comes after the Stop: cancelled when it comes
    sim = starting(calling(("sandbox__start", {"argv": ["sleep", "60"]})), hold=("start",))
    sim.recover = recover
    sim.settle()
    sim.user(1, {"op": "message", "text": "go"})
    sim.settle()
    sim.user(2, {"op": "stop"})
    sim.settle()
    assert cancels(sim) == []
    sim.release()
    sim.settle()
    assert cancels(sim) == ["run-1"] and sim.s.started == [] and sim.s.work == {}
    # an earlier turn's run is left running by a later Stop, and cancelled by the close
    sim = starting(calling(("sandbox__start", {"argv": ["sleep", "60"]})))
    sim.recover = recover
    sim.settle()
    sim.user(1, {"op": "message", "text": "go"})
    sim.settle()
    assert sim.replies[-1]["out"] == P.ok({"text": "done"}) and cancels(sim) == []
    sim.user(2, {"op": "stop"})
    sim.settle()
    assert cancels(sim) == []
    sim.user(3, {"op": "close"})
    sim.settle()
    assert cancels(sim) == ["run-1"]


def test_at_the_limit_a_new_background_run_is_refused_and_none_is_forgotten():
    """C-08: what is started is stopped, every one. At ``STARTED_LIMIT`` unfinished background calls (started and
    running, or asked for) a new one is refused ``too_many_started`` before anything is sent; none is dropped, and
    the conversation's close cancels them all."""
    from entelia_agent.tools import STARTED_LIMIT
    turns = iter([20, STARTED_LIMIT - 20 + 1])

    def script(req: dict) -> dict:
        if req["messages"][-1]["role"] == "user":
            return result(calls=[{"id": f"x{i}", "name": "sandbox__start", "input": {"argv": ["sleep", "60"]}}
                                 for i in range(next(turns))])
        return result("done")
    sim = starting(script)
    sim.settle()
    for k in (1, 2):
        sim.user(k, {"op": "message", "text": "go"})
        sim.settle()
    starts = [r for n, r in sim.sent if n == "sandbox" and r["op"] == "start"]
    refused = [e for e in sim.s.events if e["kind"] == "result" and e["content"] == P.refused("too_many_started")]
    assert len(starts) == len(sim.s.started) == STARTED_LIMIT and len(refused) == 1
    sim.user(3, {"op": "close"})
    sim.settle()
    assert sorted(cancels(sim)) == sorted(f"run-{k}" for k in range(1, STARTED_LIMIT + 1)) and sim.s.started == []


def test_at_the_limit_the_model_makes_room_by_cancelling_its_own_runs():
    """Runs that ended on their own stay entries until stopped. At the limit, the Model's own cancel of one
    (answered ``ok``) makes it done, and a new background run is begun; the close cancels only what is left."""
    from entelia_agent.tools import STARTED_LIMIT
    calls = iter([[{"id": f"x{i}", "name": "sandbox__start", "input": {"argv": ["true"]}} for i in range(STARTED_LIMIT)],
                  [{"id": "c1", "name": "sandbox__cancel", "input": {"run": "run-1"}},
                   {"id": "c2", "name": "sandbox__cancel", "input": {"run": "run-2"}}],
                  [{"id": "y", "name": "sandbox__start", "input": {"argv": ["true"]}}]])

    def script(req: dict) -> dict:
        return result(calls=next(calls)) if req["messages"][-1]["role"] == "user" else result("done")
    sim = starting(script)
    sim.settle()
    for k in (1, 2, 3):
        sim.user(k, {"op": "message", "text": "go"})
        sim.settle()
    assert not [e for e in sim.s.events if e["kind"] == "result" and e["content"] == P.refused("too_many_started")]
    assert len(sim.s.started) == STARTED_LIMIT - 1 and {x.req["run"] for x in sim.s.started}.isdisjoint({"run-1", "run-2"})
    sim.user(4, {"op": "close"})
    sim.settle()
    assert sorted(cancels(sim)) == sorted(["run-1", "run-2"] + [f"run-{k}" for k in range(3, STARTED_LIMIT + 2)])


SERVICES = {"model": {"kind": "model"}, "workspace": {"kind": "workspace"}, "auth": {"kind": "auth"}, "ui": {"kind": "interaction"},
            "agents": {"kind": "agents"}, "mcp": {"kind": "mcp", "interface": "mcp"}, "sandbox": {"kind": "sandbox"},
            "shell": {"kind": "sandbox"}, "build": {"kind": "acme-build"}, "files2": {"kind": "workspace"}, "plain": None}


@pytest.mark.parametrize("allow", [None, sorted(f"{n}__run" for n in SERVICES)])
def test_a_subagent_is_given_only_services_that_cannot_reach_past_its_workspace(allow):
    """agent.md §5.7: the model and MCP services, whatever the parent's Model names. A Sandbox reaches its own
    Workspace scope, wider than the subagent's, under any name; a service that says nothing of itself may too."""
    assert harness.child_services(AgentState(services=SERVICES), allow) == ["mcp"]


def test_no_new_end_to_the_sandbox_is_made_for_a_subagent():
    """The end is not made at all, so neither its registry nor anything it is sent can lead to one."""
    narrowed, derived = fresh(), fresh()
    sim, _ = delegating(lambda r: P.ok({"ep": P.ref(narrowed)}), lambda r: P.ok({"ep": P.ref(derived)}))
    for e, name in ((narrowed, "narrowed"), (derived, "derived")):
        sim.names[e], sim.incoming[e] = name, Counter()
    sim.user(1, {"op": "message", "text": "delegate"})
    sim.settle()
    tables = [codec.decode_typed(st.init)[1]["table"] for c in sim.commits for st in c.steps if type(st).__name__ == "Spawn"]
    assert [sorted(t) for t in tables] == [["mcp", "model"]]
    assert not any(n == "registry" and r.get("name") == "sandbox" for n, r in sim.sent)     # nor asked for
    assert "sandbox" not in sim.names.values()


def test_a_tool_a_subagent_cannot_have_is_refused_before_one_is_made():
    """The parent's Model is told, instead of a subagent that starts without the tool it was meant to use."""
    sim = make(calling(("agent__delegate", {"task": "t", "prefix": "/u/sub", "tools": ["mcp__word_stats", "sandbox__run"]})))
    sim.s.services = {**sim.s.services, "agents": {"kind": "agents"}}
    sim.settle()
    sim.s.services = {**sim.s.services, "agents": {"kind": "agents"}}
    sim.user(1, {"op": "message", "text": "go"})
    sim.settle()
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"] == [P.refused("not_for_subagents: sandbox__run")]
    assert sim.s.children == {}


def test_a_subagent_is_of_the_type_the_agents_description_names():
    """The operator names the subagents' type in the ``agents`` description; ``std.agent`` without one. The provider's
    policy still decides whether it makes one."""
    from entelia_agent.children import Children
    plain = AgentState(services={"agents": {"kind": "agents"}, "workspace": {"kind": "workspace"}})
    custom = AgentState(services={"agents": {"kind": "agents", "type": "app.agent"}})
    assert harness.subagent_type(plain) == Children.definition(plain)["type"] == "std.agent"
    assert harness.subagent_type(custom) == Children.definition(custom)["type"] == "app.agent"
    assert harness.subagent_type(AgentState()) == "std.agent"
    assert harness.subagent_type(AgentState(services={"agents": {"kind": "agents", "type": 3}})) == "std.agent"
