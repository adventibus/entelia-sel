"""The General Agent (docs/spec/executors/agent.md Part II) on the program alone.

``Sim`` drives the Agent through real SDK commits: ``translate`` builds each commit (with every rule's write scope, keyed
moves, invariants and the base-graph refinement checked), ``check`` gives the view after it (every step's Engine
premise), and scripted services answer the calls written to the ends the Agent owns, in an order the test chooses.
Nothing here imitates the Engine's scheduling: a commit sees what arrived before it, as an activation would."""

from __future__ import annotations

import dataclasses
from collections import Counter
from types import SimpleNamespace
from typing import Any, Callable

import pytest
from entelia import codec
from entelia.execution import check
from entelia.standard import RetryLater
from entelia.wire import Endpoint, Init, Payload, View
from entelia_agent import Agent, AgentState, Phase, flows, harness
from entelia_agent import agent as agent_module
from entelia_agent.handlers import Ended
from entelia_model.protocol import result
from entelia_std import protocol as P
from translated import translate, typed

U, ENV, WS, AUTH, MCP, UI, SB = (Endpoint(Init(i), "+") for i in range(7))
FRESH = iter(range(100, 100_000))
SKILL = "---\nname: review\ndescription: How to review a change.\n---\nRead the diff first.\n"
CMD = {"type": "object", "required": ["argv"], "properties": {"argv": {"type": "array"}, "cwd": {"type": "string"}}}
PATH = {"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}}
WRITE = {"type": "object", "required": ["path", "text"], "properties": {"path": {"type": "string"}, "text": {"type": "string"}}}
WS_OFFER = [{"name": "read", "description": "read a file", "operation": "read", "input_schema": PATH, "paths": ["path"]},
            {"name": "write", "description": "write a file", "operation": "write", "input_schema": WRITE, "paths": ["path"],
             "files": "changes"}]
SB_OFFER = [{"name": "run", "description": "run a command", "operation": "run", "input_schema": CMD, "paths": ["cwd"],
             "effect_group": "command", "any_fields": {"argv": "any command"}},
            {"name": "start", "description": "start a command", "operation": "start", "input_schema": CMD, "paths": ["cwd"],
             "effect_group": "command", "stop": {"op": "cancel", "field": "run"}}]
MCP_LISTING = {"list_op": "list", "operation": "invoke", "name_field": "operation", "input_field": "input",
               "expect_field": "expect", "answer": "content", "credential": {"resource": "mcp", "field": "cred"}}


def fresh() -> Endpoint:
    return Endpoint(Init(next(FRESH)), "+")


NOTICES = {"admin_end": agent_module.AdminEnd, "handover_end": agent_module.HandoverEnd, "handover": agent_module.Handover,
           "stale": agent_module.Stale, "ended": Ended}


def notice(m: bytes) -> dict | None:
    """A notice the Agent wrote, as ``{p, fields…}``."""
    for tag, cls in NOTICES.items():
        v = cls.from_bytes(m)
        if type(v) is cls:
            return {"p": tag, **{f.name: getattr(v, f.name) for f in dataclasses.fields(v)}}
    return None


class Sim:
    """The Agent, its view, and services: ``answer[name](req) -> out`` (``None``: held)."""

    def __init__(self, state: AgentState, answer: dict[str, Callable[..., Any]], **ends: Endpoint) -> None:
        self.p, self.s = Agent(), state
        self.names: dict[Endpoint, str] = {U: "user", **{e: n for n, e in ends.items()}}
        self.incoming: dict[Endpoint, Counter] = {e: Counter() for e in self.names}
        self.answer = answer
        self.held: list[tuple[Endpoint, P.Call]] = []
        self.sent: list[tuple[str, dict]] = []      # every call the Agent wrote: (service, request)
        self.replies: list[dict] = []               # every answer the Agent wrote to a caller: {to, key, out}
        self.notices: list[tuple[str, dict]] = []   # every notice the Agent wrote: (to, message)
        self.transferred: list[tuple[str, Endpoint]] = []
        self.commits: list[Any] = []
        self.rests: list[Any] = []
        self.n = 1
        self.recover = False                        # after every commit: a new Worker, the state decoded from committed data
        self.twice = False                          # every commit built twice from the same view: a commit not applied is redone

    def give(self, name: str) -> Endpoint:
        """A new end the Agent owns (a lookup's or a provider's answer), toward ``name``."""
        e = fresh()
        self.names[e] = name
        self.incoming[e] = Counter()
        return e

    def end_of(self, name: str) -> Endpoint:
        return next(e for e, n in self.names.items() if n == name and e in self.incoming)

    def call(self, key: Any, req: dict, via: Endpoint = U) -> None:
        self.incoming[via].update(dict(P.Call(key, req).payload().items()))

    def deliver(self, e: Endpoint, msg: Any) -> None:
        self.incoming[e].update(dict(msg.payload().items()))

    def release(self, test: Callable[[str, dict], bool] = lambda n, r: True) -> None:
        """Answers the held calls ``test`` selects, now."""
        keep = []
        for e, call in self.held:
            if test(self.names[e], call.req) and e in self.incoming:
                self.deliver(e, P.Reply(call.key, call.req, self.answer[self.names[e]](call.req, force=True)))
            else:
                keep.append((e, call))
        self.held = keep

    def step(self, n: int | None = None) -> Any:
        if self.s.phase is Phase.ENDED and n is None and not self.incoming:
            return SimpleNamespace(kind="rest")
        view = View(typed(self.p, self.s), {e: Payload(dict(c)) for e, c in self.incoming.items()})
        wall, read = agent_module.now_ms(), agent_module.now_ms
        agent_module.now_ms = lambda: wall          # the wall clock is an input of the activation (II.5.0, Time)
        try:
            c = translate(self.p, view, x=7, n=self.n if n is None else n)
            if self.twice:                          # the Worker died before the commit was applied: the next one builds it
                again = translate(Agent(), view, x=7, n=self.n if n is None else n)   # again, from the same inputs
                assert list(again.steps) == list(c.steps) and again.states == c.states
        except RetryLater as r:
            self.rests.append(r)
            return SimpleNamespace(kind="later", after=r)
        finally:
            agent_module.now_ms = read
        if c.kind != "step":
            return c
        after = check(view, self.n if n is None else n, c.steps)
        self.n += 1
        self.commits.append(c)
        self.s = c.states[-1] or self.s
        if self.recover:                            # the Worker died after the commit: a new one knows only the committed data
            self.p = Agent()
            self.s = AgentState.from_value(codec.decode_typed(typed(self.p, self.s))[1])
        self.incoming = {e: Counter(dict(pl.items())) for e, pl in (after.endpoints.items() if after else [])}
        for st in c.steps:
            kind = type(st).__name__
            if kind == "Xfer" and st.via in self.names:
                self.transferred.append((self.names[st.via], st.ep))
            if kind != "Write":
                continue
            to = self.names.get(st.ep, "?")
            for m, _ in st.value.items():
                call, reply = P.Call.from_bytes(m), P.Reply.from_bytes(m)
                if type(reply) is P.Reply:
                    self.replies.append({"to": to, "key": reply.key, "out": reply.out})
                elif type(call) is P.Call and to not in ("user", "?") and not to.startswith("caller"):
                    self.sent.append((to, call.req))
                    out = self.answer[to](call.req) if to in self.answer else None
                    if out is None:
                        self.held.append((st.ep, call))
                    elif st.ep in self.incoming:
                        self.deliver(st.ep, P.Reply(call.key, call.req, out))
                elif (n_ := notice(m)) is not None:
                    self.notices.append((to, n_))
        return c

    def settle(self, limit: int = 300) -> None:
        for _ in range(limit):
            if self.step().kind != "step":
                return
        raise AssertionError("no rest")

    def out(self, key: Any, to: str = "user") -> Any:
        return next((r["out"] for r in self.replies if r["key"] == key and r["to"] == to), None)

    def ops(self, name: str) -> list[str]:
        return [r["op"] for n, r in self.sent if n == name]


def service(fn: Callable[[dict], Any]) -> Callable[..., Any]:
    def answer(req: dict, force: bool = False) -> Any:
        out = fn(req)
        return out if out is not None or not force else P.ok()
    return answer


def holding(names: set, fn: Callable[..., Any], name: str) -> Callable[..., Any]:
    def answer(req: dict, force: bool = False) -> Any:
        return None if name in names and not force else fn(req, force=force)
    return answer


class World:
    """The services an Agent is bound to, scripted."""

    def __init__(self, script: Callable[[dict], dict], store: dict | None = None, held: tuple = (), model_class: str = "read",
                 entries: list | None = None) -> None:
        self.store = {"/u/skills/review/SKILL.md": SKILL} if store is None else store
        self.script, self.held, self.model_class = script, set(held), model_class
        self.entries = entries if entries is not None else [["model", {"kind": "model"}]]
        self.sim: Sim | None = None
        self.children: list[dict] = []
        self.creds = 0

    def registry(self, req: dict) -> Any:
        if req["op"] == "list":
            return P.ok({"entries": self.entries})
        if req["op"] == "lookup" and req["name"] in [e[0] for e in self.entries]:
            assert self.sim is not None
            return P.ok({"ep": P.ref(self.sim.give("model" if req["name"] == "model" else "provider"))})
        return P.refused("not_found")

    def model(self, req: dict) -> Any:
        if req["op"] == "describe":
            return P.ok({"context_tokens": 100_000, "output_tokens": 4000, "effects": {"class": self.model_class}, "ops": ["infer"]})
        if req["system"].startswith("Summarize the conversation"):
            return P.ok(result("SUMMARY"))
        return P.ok(self.script(req))

    def workspace(self, req: dict) -> Any:
        op = req["op"]
        if op == "describe":
            return P.ok({"scope": {"prefix": "/u", "mode": "rw"}, "effects": {"class": "write"}, "offer": {"tools": WS_OFFER}})
        if op == "list":
            return P.ok({"names": sorted({k[len(req["path"]) + 1:].split("/")[0] for k in self.store if k.startswith(req["path"] + "/")})})
        if op == "read":
            return P.ok({"text": self.store[req["path"]], "version": str(len(self.store[req["path"]]))}) \
                if req["path"] in self.store else P.refused("not_found")
        if op == "write":
            if req.get("exclusive") and req["path"] in self.store:
                return P.refused("exists")
            self.store[req["path"]] = req["text"]
            return P.ok({"version": "1"})
        if op == "narrow":
            assert self.sim is not None
            return P.ok({"ep": P.ref(self.sim.give("narrowed"))})
        return P.refused("bad_request")

    def sandbox(self, req: dict) -> Any:
        if req["op"] == "describe":
            return P.ok({"effects": {"class": "write", "reconcile": False}, "offer": {"tools": SB_OFFER}})
        if req["op"] == "start":
            return P.ok({"run": "r1"})
        if req["op"] == "cancel":
            return P.ok({"cancelled": True})
        return P.ok({"exit": 0, "stdout": "3 f"})

    def mcp(self, req: dict) -> Any:
        if req["op"] == "describe":
            return P.ok({"resource": "mcp", "ends": "bound", "listing": MCP_LISTING, "effects": {"class": "write"}})
        if req["op"] == "list":
            return P.ok({"tools": [{"name": "word_stats", "description": "words", "input_schema": {"type": "object"},
                                    "digest": "d1"}]})
        if req["op"] in ("derive", "narrow"):
            assert self.sim is not None
            return P.ok({"ep": P.ref(self.sim.give("mcp-derived"))})
        return P.ok({"content": [{"type": "text", "text": "7 words"}]})

    def auth(self, req: dict) -> Any:
        if req["op"] == "describe":
            return P.ok({"principal": "alice", "grants": None})
        if req["op"] == "derive":
            assert self.sim is not None
            return P.ok({"ep": P.ref(self.sim.give("auth-derived"))})
        self.creds += 1
        return P.ok({"cred": f"c{self.creds}", "resource": req["resource"], "scope": None, "expires_at": 0})

    def interaction(self, req: dict) -> Any:
        return P.ok({"answer": {"choice": "approve"}, "by": "alice"})

    def provider(self, req: dict) -> Any:
        assert self.sim is not None
        end = self.sim.give("child")
        self.children.append({"end": end, "def": req["def"]})
        return P.ok({"ep": P.ref(end)})

    def child(self, req: dict) -> Any:
        if req["op"] == "task":
            return P.ok({"text": f"child did: {req.get('text')}", "status": "completed", "unknown": [], "more": False})
        if req["op"] == "close":
            return P.ok({"unknown": [], "more": False, "leftovers": []})
        return P.ok({})

    def answers(self) -> dict[str, Callable[..., Any]]:
        names = ("registry", "model", "workspace", "sandbox", "mcp", "auth", "interaction", "provider", "child")
        out = {n: holding(self.held, service(getattr(self, n)), n) for n in names}
        out.update({"archive": out["workspace"], "narrowed": out["workspace"], "mcp-derived": out["mcp"],
                    "auth-derived": out["auth"]})
        return out


def make(script: Callable[[dict], dict], world: World | None = None, ends: dict | None = None, **kw: Any) -> Sim:
    """An Agent made by a session-like creator: the Registry as its environment, the named ends as session tools."""
    world = world or World(script)
    ends = {"workspace": WS} if ends is None else ends
    descs = {n: {"kind": {"workspace": "workspace", "mcp": "mcp", "sandbox": "sandbox", "interaction": "interaction",
                          "auth": "auth"}[n]} for n in ends}
    s = AgentState(**{"env": P.endpoint_env(P.ref(ENV)), "tools": ends, "descs": descs, "home": "/u/.entelia/c1",
                      "skills": ["/u/skills"], **kw})
    sim = Sim(s, world.answers(), registry=ENV, **ends)
    world.sim = sim
    sim.world = world  # type: ignore[attr-defined]
    return sim


def calling(*calls: tuple[str, dict], then: str = "done") -> Callable[[dict], dict]:
    """A Model that makes ``calls`` at once in its first answer of a turn, then answers ``then``."""
    def script(req: dict) -> dict:
        if req["messages"][-1]["role"] == "user" and calls:
            return result(calls=[{"id": f"x{i}", "name": n, "input": inp} for i, (n, inp) in enumerate(calls)])
        return result(then)
    return script


def said(sim: Sim, key: Any) -> dict:
    out = sim.out(key)
    assert out is not None and "ok" in out, (out, sim.replies)
    return out["ok"]


# ---- Chat, and the shared handler steps ------------------------------------------------------------------------------


def test_chat_a_turn_looks_up_the_model_describes_it_and_answers():
    sim = make(lambda req: result("hello"), ends={})
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    assert said(sim, 1) == {"text": "hello", "status": "completed"}
    assert ("registry", {"op": "lookup", "name": "model"}) in sim.sent and sim.ops("model") == ["describe", "infer"]
    assert sim.s.phase is Phase.IDLE and sim.s.turn is None


def test_a_repeated_call_gets_its_recorded_answer_and_a_different_request_under_the_same_key_conflict():
    sim = make(lambda req: result("hello"), ends={})
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    sim.call(1, {"op": "message", "text": "hi"})
    sim.call(2, {"op": "inspect"})
    sim.settle()
    assert [r["out"] for r in sim.replies if r["key"] == 1] == [said(sim, 1) and sim.out(1)] * 2
    assert sim.ops("model").count("infer") == 1
    sim.call(1, {"op": "message", "text": "other"})
    sim.settle()
    assert [r["out"] for r in sim.replies if r["key"] == 1][-1] == P.refused("conflict")
    assert said(sim, 2)["progress"]["status"] == "idle"


def test_rights_an_unknown_op_and_a_right_the_end_lacks_are_refused():
    sim = make(lambda req: result("x"), ends={})
    sim.call(1, {"op": "fly"})
    sim.call(2, {"op": "instruct", "system": "be terse"})        # admin: not given to the creator by default
    sim.call(3, {"op": "narrow", "rights": ["converse", "handover"]})
    sim.settle()
    assert sim.out(1) == P.refused("unknown_op") and sim.out(2) == P.refused("not_permitted") and sim.out(3) == P.refused("wider")


def test_narrow_makes_a_new_end_with_exactly_the_rights_asked():
    sim = make(lambda req: result("x"), ends={})
    sim.call(1, {"op": "narrow", "rights": ["observe"]})
    sim.settle()
    end = P.ep(said(sim, 1)["end"]).dual        # the Agent's end of the new channel: the observer writes to it
    assert sim.s.rights[end] == ["observe"]
    sim.names[end] = "observer"
    sim.incoming.setdefault(end, Counter())
    sim.call(2, {"op": "message", "text": "hi"}, via=end)
    sim.call(3, {"op": "inspect"}, via=end)
    sim.settle()
    assert sim.out(2, "observer") == P.refused("not_permitted") and "progress" in sim.out(3, "observer")["ok"]


def test_admin_separate_sends_one_admin_end_and_instruct_works_only_through_it():
    sim = make(lambda req: result("terse"), ends={}, admin="separate")
    sim.settle()
    [(to, n)] = [x for x in sim.notices if x[1]["p"] == "admin_end"]
    end = P.ep(n["end"]).dual
    sim.names[end] = "admin"
    sim.incoming.setdefault(end, Counter())
    sim.call(1, {"op": "instruct", "system": "be terse"}, via=end)
    sim.call(2, {"op": "instruct", "system": "be loud"})
    sim.settle()
    assert "revision" in sim.out(1, "admin")["ok"] and sim.out(2) == P.refused("not_permitted")
    assert sim.s.system == "be terse"


def test_inspect_input_is_the_request_the_model_got():
    seen = []
    sim = make(lambda req: seen.append(req) or result("ok"), ends={})
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    sim.call(2, {"op": "inspect", "parts": ["input"]})
    sim.settle()
    got = said(sim, 2)["input"]
    sent = next(r for n, r in sim.sent if n == "model" and r["op"] == "infer")
    assert got["digest"] == harness.input_digest(sent) and [x["part"] for x in got["sections"]][0] == "system"


# ---- Coding: offers, approvals, plans, Skills, project instructions --------------------------------------------------


def coding(script: Callable[[dict], dict], **kw: Any) -> Sim:
    world = World(script, store={"/u/skills/review/SKILL.md": SKILL, "/u/AGENTS.md": "Use tabs.", "/u/a.txt": "abc"})
    return make(script, world, ends={"workspace": WS, "sandbox": SB, "interaction": UI}, **kw)


def test_coding_project_instructions_skills_and_tools_reach_the_model_and_calls_run():
    seen = []

    def script(req: dict) -> dict:
        seen.append(req)
        if req["messages"][-1]["role"] == "user":
            return result(calls=[{"id": "a", "name": "workspace__read", "input": {"path": "a.txt"}},
                                 {"id": "b", "name": "sandbox__run", "input": {"argv": ["ls"], "cwd": "."}}])
        return result("done")
    sim = coding(script)
    sim.call(1, {"op": "message", "text": "look"})
    sim.settle()
    assert said(sim, 1)["text"] == "done"
    first = seen[0]
    assert "Use tabs." in first["system"] and "review: How to review a change." in first["system"]
    names = [t["name"] for t in first["tools"]]
    assert {"workspace__read", "sandbox__run", "interaction__ask", "skill__load"} <= set(names)
    assert ("workspace", {"op": "read", "path": "/u/a.txt"}) in sim.sent
    assert ("sandbox", {"op": "run", "argv": ["ls"], "cwd": "/u"}) in sim.sent
    tool_results = [m for m in seen[1]["messages"] if m["role"] == "tool"]
    assert [m["id"] for m in tool_results] == ["a", "b"]


NOTES_OFFER = [{"name": "put", "description": "Store a note.", "operation": "put", "answer": "result",
                "input_schema": {"type": "object", "properties": {"name": {"type": "string"}, "value": {"type": "string"}}}}]


def test_a_session_service_publishing_its_offer_is_shown_to_the_model_and_called():
    """I.4.5, I.4.7: a session target's ``tools.notes`` that is no listing source (no ``kind: mcp``, no listing rule) is
    the role ``service:notes``; its published ``describe.offer`` is registered against its end, and the Model calls it.
    Before, every such name was bound as ``listing:notes``: only ``describe`` was asked, and the Model saw no tool."""
    notes = fresh()
    seen, stored = [], {}

    def script(req: dict) -> dict:
        seen.append(req)
        if req["messages"][-1]["role"] == "user":
            return result(calls=[{"id": "a", "name": "notes__put", "input": {"name": "plan", "value": "ship"}}])
        return result("stored")

    def tool(req: dict) -> Any:
        if req["op"] == "describe":
            return P.ok({"effects": {"class": "write"}, "ops": {"put": {"revision": "1"}}, "offer": {"tools": NOTES_OFFER}})
        stored[req["name"]] = req["value"]
        return P.ok({"version": 1})

    world = World(script)
    answers = {**world.answers(), "notes": service(tool)}
    st = AgentState(**{"env": P.endpoint_env(P.ref(ENV)), "tools": {"workspace": WS, "notes": notes},
                       "descs": {"workspace": {"kind": "workspace"}, "notes": {}}, "home": "/u/.entelia/c1"})
    sim = Sim(st, answers, registry=ENV, workspace=WS, notes=notes)
    world.sim = sim
    sim.call(1, {"op": "message", "text": "store the plan"})
    sim.settle()
    assert said(sim, 1)["text"] == "stored"
    assert "service:notes" in sim.s.active_bindings and not any(r.startswith("listing:") for r in sim.s.active_bindings)
    assert "notes__put" in [t["name"] for t in seen[0]["tools"]]
    assert ("notes", {"op": "put", "name": "plan", "value": "ship"}) in sim.sent and stored == {"plan": "ship"}
    assert "list" not in sim.ops("notes")
    # a listing role only for a listing source: an MCP server or a description carrying a listing rule
    assert flows.role_of(sim.s, "github") == "service:github"
    sim.s.descs["gh"] = {"kind": "mcp"}
    assert flows.role_of(sim.s, "gh") == "listing:gh"
    sim.s.descs["rules"] = {"listing": {"list_op": "list"}}
    assert flows.role_of(sim.s, "rules") == "listing:rules"
    assert not any(k.startswith("notes__") for k in sim.s.excluded)


def test_an_approval_carries_the_whole_input_and_its_digest_and_a_deny_runs_nothing():
    sim = coding(calling(("sandbox__run", {"argv": ["rm", "x"]})), approval=["sandbox__*"])
    asked = []
    sim.answer["interaction"] = service(lambda req: asked.append(req) or P.ok({"answer": {"choice": "deny"}, "by": "alice"}))
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    [q] = asked
    about = q["about"]
    assert q["kind"] == "approve" and about["input"] == {"op": "run", "argv": ["rm", "x"]}
    assert about["input_digest"] == harness.input_digest(about["input"]) and about["expires"] == {"uses": 1, "until": "turn:0"}
    assert "run" not in sim.ops("sandbox")
    assert said(sim, 1)["text"] == "done"


def test_each_call_needing_approval_is_asked_on_its_own_and_an_approval_is_used_once():
    sim = coding(calling(("sandbox__run", {"argv": ["make"]}), ("sandbox__run", {"argv": ["make"]})), approval=["sandbox__run"])
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    asks = [r for n, r in sim.sent if n == "interaction"]
    assert len(asks) == 2 and sim.ops("sandbox").count("run") == 2
    assert sim.s.approvals == [] and said(sim, 1)["text"] == "done"


def test_an_approved_plan_runs_its_calls_within_range_without_asking_again_in_that_turn_only():
    plan = {"reason": "build", "uses": 2, "steps": [{"tool": "sandbox__run", "reason": "make", "input": {"argv": {"any": True}}}]}
    n = [0]

    def script(req: dict) -> dict:
        n[0] += 1
        if n[0] == 1:
            return result(calls=[{"id": "p", "name": "agent__plan", "input": plan}])
        if n[0] == 2:
            return result(calls=[{"id": "a", "name": "sandbox__run", "input": {"argv": ["make"]}},
                                 {"id": "b", "name": "sandbox__run", "input": {"argv": ["make", "test"]}}])
        return result("built")
    sim = coding(script, approval=["sandbox__*"])
    sim.call(1, {"op": "message", "text": "build"})
    sim.settle()
    asks = [r for nm, r in sim.sent if nm == "interaction"]
    assert [a["kind"] for a in asks] == ["plan"]
    step = asks[0]["about"]["plan"][0]
    assert set(step) == {"tool", "reason", "binding", "operation", "revision", "scope", "range"}
    assert step["range"]["argv"] == {"any": "any command"} and asks[0]["about"]["expires"] == {"uses": 2, "until": "turn:0"}
    assert sim.ops("sandbox").count("run") == 2 and said(sim, 1)["text"] == "built"
    assert sim.s.approvals == []                                       # no approval outlives its turn


def test_a_bad_plan_is_refused_with_its_reason():
    sim = coding(calling(("agent__plan", {"reason": "x", "steps": [{"tool": "workspace__read", "reason": "r", "input": {}}]})),
                 approval=["sandbox__*"])
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    res = [e for e in sim.s.events if e["kind"] == "result"]
    assert res[0]["content"] == P.refused("bad_plan: tool workspace__read")


def test_skills_disabled_by_configure_leave_the_input_and_skill_load_is_refused():
    seen = []
    n = [0]

    def script(req: dict) -> dict:
        seen.append(req)
        n[0] += 1
        return result(calls=[{"id": "s", "name": "skill__load", "input": {"name": "review"}}]) if n[0] == 1 else result("ok")
    sim = coding(script)
    sim.call(1, {"op": "configure", "disabled_skills": ["review"]})
    sim.call(2, {"op": "message", "text": "hi"})
    sim.settle()
    assert "disabled_skills" in said(sim, 1)["changed"]
    assert "review:" not in seen[0]["system"]
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"] == [P.refused("skill_disabled")]


def test_skill_load_reads_the_body_and_shows_it_next():
    seen = []
    n = [0]

    def script(req: dict) -> dict:
        seen.append(req)
        n[0] += 1
        return result(calls=[{"id": "s", "name": "skill__load", "input": {"name": "review"}}]) if n[0] == 1 else result("ok")
    sim = coding(script)
    sim.call(1, {"op": "message", "text": "review"})
    sim.settle()
    assert "Read the diff first." in seen[1]["system"] and sim.s.skill_index["review"].state == "LOADED"


def test_an_offered_tool_with_a_reserved_name_is_refused():
    sim = coding(lambda req: result("ok"))
    offerer = fresh()
    sim.names[offerer] = "offerer"
    sim.incoming[offerer] = Counter()
    entry = {"name": "agent__x", "operation": "x", "input_schema": {"type": "object"}}
    sim.call(1, {"op": "offer_tool", "offer": {"endpoint": P.ref(offerer), "source": "s", "revision": 1, "tools": [entry]}})
    sim.settle()
    assert sim.out(1) == P.refused("reserved_name") and ("user", offerer) in sim.transferred   # the end comes back with it


# ---- MCP automation: listings, credentials, unknown effects ----------------------------------------------------------


def mcp_task(script: Callable[[dict], dict], **kw: Any) -> Sim:
    return make(script, ends={"mcp": MCP, "auth": AUTH}, **kw)


def test_mcp_automation_lists_tools_gets_a_credential_and_answers_the_task_last():
    sim = mcp_task(calling(("mcp__word_stats", {"text": "a b"})))
    sim.call(1, {"op": "task", "text": "count"})
    sim.settle()
    out = said(sim, 1)
    assert out["text"] == "done" and out["status"] == "completed"
    invoke = next(r for n, r in sim.sent if n == "mcp" and r["op"] == "invoke")
    assert invoke == {"op": "invoke", "operation": "word_stats", "input": {"text": "a b"}, "cred": "c1"}
    assert sim.s.phase is Phase.ENDED


def test_an_expired_credential_is_replaced_and_the_call_sent_again_once():
    sim = mcp_task(calling(("mcp__word_stats", {"text": "a"})))
    calls = []

    def mcp(req: dict) -> Any:
        if req["op"] == "invoke":
            calls.append(req["cred"])
            return P.refused("bad_credential") if len(calls) == 1 else P.ok({"content": ["ok"]})
        return sim.world.mcp(req)  # type: ignore[attr-defined]
    sim.answer["mcp"] = service(mcp)
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    assert calls == ["c1", "c2"]


def test_an_uncertain_effect_is_named_never_repeated_and_its_resolver_comes_with_the_last_answer():
    rounds = iter([result(calls=[{"id": "a", "name": "mcp__word_stats", "input": {"text": "a"}}]),
                   result(calls=[{"id": "b", "name": "mcp__word_stats", "input": {"text": "a"}}])])
    world = World(lambda req: next(rounds, result("done")))
    sim = make(world.script, world, ends={"mcp": MCP, "auth": AUTH})
    resolvers = []

    def mcp(req: dict) -> Any:
        if req["op"] == "invoke":
            return P.uncertain("call-1")
        if req["op"] == "resolver":
            end = sim.give("resolver")
            resolvers.append(end)
            return P.ok({"ep": P.ref(end)})
        return world.mcp(req)
    sim.answer["mcp"] = service(mcp)
    sim.call(1, {"op": "task", "text": "go"})
    sim.settle()
    out = said(sim, 1)
    assert sim.ops("mcp").count("invoke") == 1                         # the second is the same effect: not repeated
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"][-1] == P.refused("uncertain_not_repeated") \
        or sim.s.events == []
    assert out["unknown"][0]["call_id"] == "call-1" and out["resolvers"] == [{"ep": P.ref(resolvers[0]), "calls": ["call-1"]}]
    assert ("user", resolvers[0]) in sim.transferred and sim.s.phase is Phase.ENDED


# ---- handover (B4) ---------------------------------------------------------------------------------------------------


def uncertain_once(handover: str) -> tuple[Sim, list]:
    world = World(calling(("mcp__word_stats", {"text": "a"})))
    sim = make(world.script, world, ends={"mcp": MCP, "auth": AUTH}, handover=handover)
    ends: list = []

    def mcp(req: dict) -> Any:
        if req["op"] == "invoke":
            return P.uncertain("call-1")
        if req["op"] == "resolver":
            ends.append(sim.give("resolver"))
            return P.ok({"ep": P.ref(ends[-1])})
        return world.mcp(req)
    sim.answer["mcp"] = service(mcp)
    return sim, ends


def test_with_handover_none_and_the_heir_gone_the_entries_stay_and_the_agent_does_not_end():
    sim, ends = uncertain_once("none")
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    sim.call(2, {"op": "close"})
    sim.settle()
    assert said(sim, 2)["resolvers"][0]["calls"] == ["call-1"] and sim.s.phase is Phase.ENDED


def test_handover_separate_sends_one_handover_end_and_the_rest_goes_there_when_no_one_takes_the_last_answer():
    sim, ends = uncertain_once("separate")
    sim.settle()
    [(_, n)] = [x for x in sim.notices if x[1]["p"] == "handover_end"]
    h = P.ep(n["end"]).dual
    sim.names[h], sim.incoming[h] = "heir", Counter()
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    sim.deliver(U, P.Stop())                # a Stop, then the creator's end is gone before the answer
    sim.step()
    sim.incoming.pop(U, None)
    sim.names[U] = "gone"
    sim.settle()
    assert any(to == "heir" and m["p"] == "handover" for to, m in sim.notices)
    assert all(m["p"] != "handover" for to, m in sim.notices if to != "heir")


# ---- stop, close, W1 ------------------------------------------------------------------------------------------------


def test_stop_during_act_refuses_unsent_work_answers_stopped_and_a_late_result_is_recorded_late():
    world = World(calling(("sandbox__run", {"argv": ["sleep"]})), held=("sandbox",))
    sim = make(world.script, world, ends={"workspace": WS, "sandbox": SB})
    sim.world.held = set()  # type: ignore[attr-defined]
    sim.answer["sandbox"] = holding({"sandbox"}, service(lambda r: world.sandbox(r) if r["op"] == "describe" else None), "x")
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    sim.call(2, {"op": "stop"})
    sim.settle()
    assert said(sim, 2) == {"stopped": True} and said(sim, 1)["status"] == "stopped"
    sim.answer["sandbox"] = service(world.sandbox)
    sim.release()
    sim.settle()
    assert any(e.get("late") for e in sim.s.events if e["kind"] == "result")


def test_close_answers_last_gives_every_end_back_and_terminates():
    sim = coding(lambda req: result("hi"))
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    sim.call(2, {"op": "close"})
    sim.settle()
    assert said(sim, 2) == {}
    assert sim.s.phase is Phase.ENDED and sim.s.held == {}
    for _ in range(5):
        sim.step(0)
    assert sim.incoming == {} or all(not c for c in sim.incoming.values())


def test_a_stop_leaves_the_models_question_open_and_close_withdraws_it():
    """agent.md I.8.3: a sent ``interaction__ask`` stays open after ``stop``; CLOSING C6 withdraws every question to
    ``interaction``, the Model's own included, so a close never waits for a user; the withdrawn ask's ``uncertain`` (no
    call_id: nothing to settle) lets the Agent end."""
    sim = coding(calling(("interaction__ask", {"question": "which?"})))
    sim.answer["interaction"] = lambda req, force=False: P.UNCERTAIN if force else None
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    [(key, _)] = [(c.key, c.req) for _, c in sim.held]
    sim.call(2, {"op": "stop"})
    sim.settle()
    assert said(sim, 1)["status"] == "stopped" and sim.s.withdrawals == [] and sim.s.phase is not Phase.ENDED
    sim.call(3, {"op": "close"})
    sim.settle()
    assert sim.s.sent_withdrawals == [key] and sim.out(3) is None          # withdrawn; the close waits for its answer
    sim.release()
    sim.settle()
    assert said(sim, 3) == {} and sim.s.phase is Phase.ENDED and sim.s.unsettled == []


def test_a_refused_one_shot_task_ends_the_agent():
    sim = make(lambda req: result("x"), ends={})
    sim.call(1, {"op": "task"})
    sim.settle()
    assert sim.out(1) == P.refused("bad_request") and sim.s.phase is Phase.ENDED


def helpers(script: Callable[[dict], dict], delegation: Any = None, **kw: Any) -> Sim:
    """An Agent with a Workspace, an MCP listing and Auth; with ``delegation``, the listing is bound by ``configure``
    with it (I.3.3; a creation binding states its own with the creation's ``delegation``, change 15)."""
    world = World(script, entries=[["model", {"kind": "model"}], ["agents", {"kind": "agents"}]])
    sim = make(script, world, ends={"workspace": WS, "mcp": MCP, "auth": AUTH}, **kw)
    if delegation is not None:
        sim.s.tools = {k: v for k, v in sim.s.tools.items() if k != "mcp"}
        sim.s.descs = {k: v for k, v in sim.s.descs.items() if k != "mcp"}
        sim.call(0, {"op": "configure", "bindings": {"listing:mcp": {"end": P.ref(MCP), "delegation": delegation}}})
        sim.settle()
    return sim


NARROW = {"narrow": {"op": "narrow", "fields": {"tools": "names"}}}


def test_a_creation_binding_passes_to_a_helper_as_its_creator_delegates_it():
    """change 15 (I.4.7): a session target's ``tools.mcp`` is bound with the creation's ``delegation.mcp``: with
    ``{narrow}`` a helper gets the end ``narrow {tools}`` gave; without it (``none``) nothing of the listing."""
    task = ("agent__task", {"text": "sum", "allow": ["mcp__word_stats"]})
    for kw, gets in (({}, False), ({"delegation": {"mcp": NARROW}}, True)):
        world = World(calling(task), entries=[["model", {"kind": "model"}], ["agents", {"kind": "agents"}]])
        sim = make(world.script, world, ends={"workspace": WS, "mcp": MCP, "auth": AUTH}, **kw)
        sim.call(1, {"op": "message", "text": "delegate"})
        sim.settle()
        b = sim.s.held[sim.s.active_bindings["listing:mcp"]]
        assert b.delegation == (NARROW if gets else "none")
        [req] = [r for n, r in sim.sent if n == "child" and r["op"] == "task"]
        assert ("listing:mcp" in req["bindings"]) is gets and req["allow"] == ["mcp__word_stats"]
        assert (("mcp", {"op": "narrow", "tools": ["word_stats"]}) in sim.sent) is gets


def test_same_is_refused_at_bind_unless_its_strict_conditions_hold():
    """I.3.3, owner's decision of 28 December: ``same`` is checked when the binding or offer is accepted, refused
    ``bad_contract: delegation``: a role that carries a scope, a credential or the parent's own authority; a listing
    rule or an offer entry that puts a credential on its calls. A creation stating it for such a role is no state."""
    sim = helpers(lambda req: result("x"))
    other = sim.give("workspace")
    sim.call(1, {"op": "configure", "bindings": {"workspace": {"end": P.ref(other), "delegation": "same"}}})
    sim.call(2, {"op": "configure", "bindings": {"listing:more": {"end": P.ref(sim.give("mcp")), "delegation": "same",
                                                                   "rule": MCP_LISTING}}})
    sim.call(3, {"op": "configure", "bindings": {"listing:more": {"end": P.ref(sim.give("mcp")), "delegation": "always"}}})
    entry = {"name": "op", "description": "d", "operation": "op", "input_schema": {"type": "object"}, "answer": "result"}
    offer = lambda end, *entries: {"source": "s", "revision": 1, "endpoint": P.ref(end), "delegation": "same", "tools": list(entries)}  # noqa: E731
    sim.call(4, {"op": "offer_tool", "offer": offer(sim.give("mcp"), {**entry, "credential": {"resource": "r", "field": "c"}})})
    sim.call(5, {"op": "offer_tool", "offer": offer(sim.give("mcp"), entry)})
    sim.call(6, {"op": "configure", "bindings": {"listing:more": {"end": P.ref(sim.give("mcp")), "delegation": "same"}}})
    sim.settle()
    for k in (1, 2, 3, 4):
        assert sim.out(k) == P.refused("bad_contract: delegation"), k
    assert "ok" in sim.out(5) and "ok" in sim.out(6)       # what is known at bind holds; checked again at delivery
    assert sim.s.held[sim.s.active_bindings["listing:more"]].delegation == "same"
    assert not Agent().check(None, AgentState(delegation={"workspace": "same"}))
    assert not Agent().check(None, AgentState(delegation={"registry": "same"}))
    assert Agent().check(None, AgentState(delegation={"model": "same", "workspace": NARROW}))


def open_mcp(credential: bool):
    """An MCP source whose ends all carry the same rights (``ends: open``), its listing rule with or without a credential."""
    rule = MCP_LISTING if credential else {k: v for k, v in MCP_LISTING.items() if k != "credential"}

    def mcp(req: dict) -> Any:
        if req["op"] == "describe":
            return P.ok({"resource": "mcp", "ends": "open", "listing": rule, "effects": {"class": "write"}})
        if req["op"] == "list":
            return P.ok({"tools": [{"name": "word_stats", "description": "words", "input_schema": {"type": "object"}, "digest": "d1"}]})
        return P.ok({"content": [{"type": "text", "text": "7 words"}]})
    return mcp


def test_same_is_checked_again_at_each_delivery():
    """I.3.3: a ``same`` listing accepted at bind reaches a helper as a duplicate only if, as it is sent, its source
    publishes ``ends: open`` and none of its entries carries a credential; a ``bound`` source, or a rule with a
    credential learnt after the bind, withholds it (and nothing is derived for it), and the next delivery checks again."""
    task = ("agent__task", {"text": "sum", "allow": ["mcp__word_stats"]})
    for mcp, gets in ((None, False), (open_mcp(credential=True), False), (open_mcp(credential=False), True)):
        world = World(calling(task), entries=[["model", {"kind": "model"}], ["agents", {"kind": "agents"}]])
        if mcp is not None:
            world.mcp = mcp  # type: ignore[method-assign]
        sim = make(world.script, world, ends={"workspace": WS, "mcp": MCP, "auth": AUTH}, delegation={"mcp": "same"})
        sim.call(1, {"op": "message", "text": "delegate"})
        sim.settle()
        assert sim.s.held[sim.s.active_bindings["listing:mcp"]].delegation == "same"
        [req] = [r for n, r in sim.sent if n == "child" and r["op"] == "task"]
        assert ("listing:mcp" in req["bindings"]) is gets, mcp
        assert not any(n == "mcp" and r["op"] in ("narrow", "derive") for n, r in sim.sent)   # a duplicate or nothing
        assert (("auth", {"op": "derive", "grants": []}) in sim.sent) is True
    # the same Agent, its source now publishing ``bound`` (as a later describe says): the next delivery withholds it
    bid = sim.s.active_bindings["listing:mcp"]
    sim.s.describes[bid] = {**sim.s.describes[bid], "ends": "bound"}
    assert Agent.withheld(sim.s, "listing:mcp") == "not_open"
    sim.call(2, {"op": "message", "text": "delegate again"})
    sim.settle()
    tasks = [r for n, r in sim.sent if n == "child" and r["op"] == "task"]
    assert len(tasks) == 2 and "listing:mcp" in tasks[0]["bindings"] and "listing:mcp" not in tasks[1]["bindings"]


def test_a_helper_gets_a_narrowed_workspace_derived_ends_and_its_task_and_its_answer_is_the_result():
    """[change 12] the listing's end by its ``delegation`` (``narrow``), not the source's ``describe.ends``."""
    sim = helpers(calling(("agent__task", {"text": "sum", "prefix": "notes", "allow": ["mcp__word_stats"]})), NARROW)
    sim.call(1, {"op": "message", "text": "delegate"})
    sim.settle()
    task = next(r for n, r in sim.sent if n == "child" and r["op"] == "task")
    assert set(task["bindings"]) == {"workspace", "listing:mcp", "auth", "model"} and task["allow"] == ["mcp__word_stats"]
    assert ("workspace", {"op": "narrow", "prefix": "/u/notes", "mode": "r"}) in sim.sent
    assert ("auth", {"op": "derive", "grants": [{"resource": "mcp"}]}) in sim.sent
    assert ("mcp", {"op": "narrow", "tools": ["word_stats"]}) in sim.sent
    child = sim.world.children[0]  # type: ignore[attr-defined]
    assert child["def"]["once"] is True and child["def"]["limits"]["depth"] == 0
    result_ = next(e for e in sim.s.events if e["kind"] == "result")
    assert result_["content"]["ok"]["text"] == "child did: sum"


def test_a_helper_that_never_answers_close_is_given_up_after_three_waits(monkeypatch):
    clock = [1_000_000]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    sim = helpers(calling(("agent__start", {}), then="started"))
    sim.call(1, {"op": "message", "text": "start one"})
    sim.settle()
    sim.answer["child"] = service(lambda req: None if req["op"] == "close" else P.ok({"revision": 1}))
    sim.call(2, {"op": "close"})
    sim.settle()
    closes = lambda: sum(1 for n, r in sim.sent if n == "child" and r["op"] == "close")  # noqa: E731
    [child] = sim.s.helpers.values()
    key = child.close["call"]                                               # its due on its call, a Wait for it (II.5.3)
    assert closes() == 1 and sim.s.pending[key].due == clock[0] + 10_000
    assert [w.until_ms for w in sim.s.waits] == [clock[0] + 10_000] and sim.rests == []
    for wait in (10_000, 30_000):
        clock[0] += wait
        sim.settle()
    assert len([1 for c in sim.commits for st in c.steps if type(st).__name__ == "Write"]) > 0
    clock[0] += 60_000
    sim.settle()
    out = said(sim, 2)
    [left] = out["leftovers"]
    assert left["what"] == "helper h0" and left["out"] == {"no_close_answer": 3} and "ep" in left
    assert sim.s.phase is Phase.ENDED


# ---- recovery ---------------------------------------------------------------------------------------------------------


def conversation(recover: bool = False, twice: bool = False) -> Sim:
    def script(req: dict) -> dict:
        last = req["messages"][-1]
        if last["role"] == "user" and "read" in last["text"]:
            return result(calls=[{"id": "r", "name": "workspace__read", "input": {"path": "a.txt"}}])
        return result("answered")
    sim = coding(script)
    sim.recover, sim.twice = recover, twice
    sim.call(1, {"op": "message", "text": "hi"})
    sim.settle()
    sim.call(2, {"op": "message", "text": "read it"})
    sim.settle()
    sim.call(3, {"op": "close"})
    sim.settle()
    return sim


def test_recovery_after_every_commit_and_a_commit_built_twice_change_nothing():
    plain = conversation()
    again = conversation(recover=True, twice=True)
    assert [r["out"] for r in again.replies] == [r["out"] for r in plain.replies]
    assert again.sent == plain.sent and again.s.phase is Phase.ENDED



def test_edge_a_model_bound_at_creation_with_no_registry_and_a_call_needing_approval_is_refused():
    world = World(calling(("workspace__write", {"path": "x", "text": "y"})))
    model_end = fresh()
    s = AgentState(bindings={"model": model_end, "workspace": WS}, approval=["workspace__write"], features={"archive": False})
    sim = Sim(s, world.answers(), model=model_end, workspace=WS)
    world.sim = sim
    sim.call(1, {"op": "message", "text": "write"})
    sim.settle()
    assert said(sim, 1)["text"] == "done" and "write" not in sim.ops("workspace")
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"] == [P.refused("not_approved: no one to ask")]


def test_a_refused_resolver_is_asked_again_on_its_wait_after_the_last_answer(monkeypatch):
    clock = [5_000_000]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    sim, ends = uncertain_once("none")
    refusals = [0]

    def mcp(req: dict) -> Any:
        if req["op"] == "invoke":
            return P.uncertain("call-1")
        if req["op"] == "resolver":
            refusals[0] += 1
            if refusals[0] <= 2:
                return P.refused("too_many_resolvers")
            ends.append(sim.give("resolver"))
            return P.ok({"ep": P.ref(ends[-1])})
        return sim.world.mcp(req)  # type: ignore[attr-defined]
    sim.answer["mcp"] = service(mcp)
    sim.call(1, {"op": "task", "text": "go"})
    sim.settle()
    out = said(sim, 1)                      # named, without a resolver: the entry stays the Agent's own (C8, B4)
    assert out["unknown"][0]["call_id"] == "call-1" and "resolvers" not in out
    [u] = sim.s.unsettled
    assert sim.s.phase is Phase.CLOSING and u.end_next == clock[0] + 60_000 and sim.rests == []
    assert [w.until_ms for w in sim.s.waits] == [clock[0] + 60_000]     # its retry woken by a Wait (II.5.3)
    clock[0] += 60_000
    sim.settle()
    [u] = sim.s.unsettled
    assert refusals[0] == 2 and u.end_next == clock[0] + 120_000       # doubled
    clock[0] += 120_000
    sim.settle()
    assert refusals[0] == 3 and sim.s.phase is Phase.CLOSING            # held now, for the heir to take
    sim.call(2, {"op": "unresolved"})
    sim.settle()
    assert said(sim, 2)["resolvers"][0]["calls"] == ["call-1"] and sim.s.phase is Phase.ENDED


def test_recovery_after_every_commit_of_a_helper_close_given_up(monkeypatch):
    clock = [1_000_000]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    sim = helpers(calling(("agent__start", {}), then="started"))
    sim.recover = sim.twice = True
    sim.call(1, {"op": "message", "text": "start one"})
    sim.settle()
    sim.answer["child"] = service(lambda req: None if req["op"] == "close" else P.ok({"revision": 1}))
    sim.call(2, {"op": "close"})
    for wait in (0, 10_000, 30_000, 60_000):
        clock[0] += wait
        sim.settle()
    assert sum(1 for n, r in sim.sent if n == "child" and r["op"] == "close") == 3     # the close and its two repeats
    assert said(sim, 2)["leftovers"][0]["out"] == {"no_close_answer": 3} and sim.s.phase is Phase.ENDED


def test_a_listing_without_a_rule_offers_nothing_and_says_no_rule():
    """agent.md change 10: no built-in listing rule. A listing whose service publishes no rule and was given none is not
    read (``list:<b>`` failed ``no_rule``) and shows no tool; one with its published rule is listed as before."""
    world = World(calling(("mcp__word_stats", {"text": "a"})))
    sim = make(world.script, world, ends={"mcp": MCP, "auth": AUTH})
    sim.answer["mcp"] = service(lambda req: P.ok({"resource": "mcp", "ends": "bound", "effects": {"class": "write"}})
                                if req["op"] == "describe" else world.mcp(req))
    sim.call(1, {"op": "message", "text": "count"})
    sim.settle()
    bid = sim.s.active_bindings["listing:mcp"]
    x = sim.s.sources[f"list:{bid}"]
    assert x.failed == "no_rule" and x.held == x.gen and sim.ops("mcp") == ["describe"]
    assert not any(t.startswith("mcp__") for t in sim.s.tool_table)
    assert [e["content"] for e in sim.s.events if e["kind"] == "result"] == [P.refused("unknown_tool")] \
        or all("word_stats" not in str(e.get("content")) for e in sim.s.events if e["kind"] == "result")
    plain = make(world.script, World(calling(("mcp__word_stats", {"text": "a"}))), ends={"mcp": MCP, "auth": AUTH})
    plain.call(1, {"op": "message", "text": "count"})
    plain.settle()
    assert "list" in plain.ops("mcp") and "mcp__word_stats" in plain.s.tool_table
