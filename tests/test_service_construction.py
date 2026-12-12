"""The remaining constructions (production.md A2; programs.md §17), on the program alone: Model
(read: invoked in the reading commit, repeated from the record), MCP (the configured effect
class), Auth (ends bound by the service; credentials under the binding) and the Agent (its
moves, the step budget, and no automatic repeat of an uncertain call)."""

from __future__ import annotations

import pytest
from entelia import initialization
from entelia.initialization import InitError
from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_agent import MAX_TOOL_CALLS, Agent, AgentState, next_move
from entelia_auth import Auth, AuthState
from entelia_mcp import Mcp, McpState
from entelia_model import Model, ModelState
from entelia_std import protocol as P

from test_core_construction import calls, written

A, B, ENV = (Endpoint(Init(i), "+") for i in range(3))
NAMES = {"a": A, "b": B, "env": ENV}


def settle(program, s, x=7, **chans: Payload):
    commits = []
    while True:
        view = View(program.typed_state(s), {e: chans.get(n, Payload([])) for n, e in NAMES.items()})
        c = translate(program, view, x=x, n=1, trace=True)
        chans = {}
        if c.kind != "step":
            return s, commits
        commits.append(c)
        s = c.states[-1]


INFER = {"op": "infer", "messages": [{"role": "user", "text": "hi"}]}


# ---- Model ------------------------------------------------------------------------------------------

def test_model_invokes_in_the_reading_commit_and_repeats_from_the_record(monkeypatch):
    seen = []
    monkeypatch.setattr(Model, "invoke", lambda self, s, job: seen.append(job["key"]) or P.ok({"stop": "end"}))
    s, commits = settle(Model(), ModelState(), a=calls((1, INFER)))
    assert len(commits) == 1 and seen == [1]  # read, invoked, recorded and answered in one commit
    assert [e["st"] for e in s.record] == ["done"] and [m.out for m in written(commits, A)] == [P.ok({"stop": "end"})]
    s, commits = settle(Model(), s, a=calls((1, INFER)))  # the same call again: the record answers
    assert seen == [1] and [m.out for m in written(commits, A)] == [P.ok({"stop": "end"})]
    s, commits = settle(Model(), s, a=calls((1, {**INFER, "messages": []})))  # another request, same key
    assert seen == [1] and [m.out for m in written(commits, A)] == [P.refused("conflict")]


def test_model_refuses_a_bad_request_without_a_backend(monkeypatch):
    from entelia_model import targets
    monkeypatch.setattr(targets, "resolve", lambda *a: pytest.fail("no backend for a bad request"))
    s, commits = settle(Model(), ModelState(), a=calls((1, {"op": "infer"})))
    [out] = [m.out for m in written(commits, A)]
    assert P.outcome(out) == "refused"


# ---- MCP: the configured effect class ---------------------------------------------------------------------

CALL = {"op": "invoke", "operation": "word_stats", "input": {"text": "a b"}, "cred": "cred-x"}


def test_mcp_is_nonrepeatable_unless_configured(monkeypatch):
    from entelia_std import runtime

    class Activation:
        right, ended, lease_ms, lease_left_ms = 7, False, 3000, 3000

    monkeypatch.setattr(runtime, "current", lambda: Activation())
    seen = []
    monkeypatch.setattr(Mcp, "invoke", lambda self, s, job: seen.append(job["key"]) or P.ok({"content": ["2"]}))
    s, commits = settle(Mcp(), McpState(server="tools"), a=calls((1, CALL)))
    assert [len(written([c], A)) for c in commits] == [0, 1]  # the intent first, the invocation later
    assert [e["st"] for e in s.record] == ["done"] and s.record[0]["x"] == 7 and seen == [1]
    s, commits = settle(Mcp(), McpState(server="tools", effect="deduplicated"), a=calls((1, CALL)))
    assert len(commits) == 1 and [e["st"] for e in s.record] == ["done"]  # invoked in the reading commit


def test_mcp_descriptor_refuses_an_unknown_class():
    d = Mcp.descriptor()
    assert d["params"]["effect"]["enum"] == ["read", "idempotent", "deduplicated", "nonrepeatable"]
    initialization.build(d, {"server": "s", "effect": "deduplicated"})
    with pytest.raises(InitError):
        initialization.build(d, {"server": "s", "effect": "whatever"})


# ---- Auth -------------------------------------------------------------------------------------------------

def test_auth_binds_ends_only_through_admins_and_bound_ends(monkeypatch):
    from entelia_auth import authz, credentials
    monkeypatch.setattr(authz, "allow", lambda p, a: (p, a) == ("alice", "credential:mcp"))
    monkeypatch.setattr(credentials, "issue", lambda resource, principal: f"cred-{principal}-{resource}")
    s0 = AuthState(admins=[A])
    s, commits = settle(Auth(), s0, a=calls((1, {"op": "session", "principal": "alice"})),
                        b=calls((1, {"op": "session", "principal": "mallory"})))
    outs = {m.key if st == A else ("b", m.key): m.out for st in (A, B) for m in written(commits, st)}
    assert P.outcome(outs[1]) == "ok" and outs[("b", 1)] == P.refused("not_allowed")
    [[end, principal]] = s.bound
    assert principal == "alice" and P.ep(end).dual == P.ep(P.ok_end(outs[1]))  # the caller gets the far end
    bound = P.ep(end)
    view = View(Auth().typed_state(s), {A: Payload([]), B: Payload([]), bound: calls((1, {"op": "acquireCredential",
                                                                                           "resource": "mcp"}))})
    c = translate(Auth(), view, x=7, n=1, trace=True)
    assert [m.out for m in written([c], bound)] == [P.ok({"cred": "cred-alice-mcp"})]
    s2, commits = settle(Auth(), s, a=calls((2, {"op": "acquireCredential", "resource": "mcp"})))
    assert [m.out for m in written(commits, A)] == [P.refused("unbound")]  # the admin end is not bound


# ---- Agent ------------------------------------------------------------------------------------------------

RUN = {"action": "tool", "tool": "sandbox", "op": "run", "input": {"argv": ["true"]}, "id": "c1"}


class Guard:
    def __init__(self, s, owned=(A, B, ENV)):
        self.state, self._owned = s, set(owned)

    def owns(self, e):
        return P.ep(e) in self._owned


def agent(**kw) -> AgentState:
    task = {"via": P.ref(A), "key": 1, "req": {"op": "task", "text": "t"}}
    base = {"env": P.endpoint_env(P.ref(ENV)), "task": task, "transcript": [{"role": "user", "text": "t"}],
            "tools": {"model": B, "sandbox": B}}
    return AgentState(**{**base, **kw})


def test_agent_moves():
    assert next_move(Guard(AgentState())) is None  # no task
    assert next_move(Guard(agent(tools={}))) == "lookup"  # its Model first
    assert next_move(Guard(agent(tools={}), owned=())) is None  # no environment end: waits
    assert next_move(Guard(agent())) == "infer"
    assert next_move(Guard(agent(action=RUN))) == "call_tool"
    assert next_move(Guard(agent(action={**RUN, "tool": "mcp"}))) == "lookup"
    assert next_move(Guard(agent(action={**RUN, "op": None}))) == "give_up"
    assert next_move(Guard(agent(action={"action": "final", "text": "x"}))) == "finish"
    assert next_move(Guard(agent(action=RUN, waiting="tool"))) is None


def step_of(s: AgentState):
    view = View(Agent().typed_state(s), {A: Payload([]), B: Payload([]), ENV: Payload([])})
    return translate(Agent(), view, x=7, n=1, trace=True)


UNCERTAIN_RUN = {"role": "tool", "tool": "sandbox", "op": "run", "req": {"argv": ["true"], "op": "run"},
                 "out": P.UNCERTAIN, "id": "c0"}


def test_agent_does_not_repeat_an_uncertain_call_and_reports_it():
    s = agent(action=RUN, transcript=[{"role": "user", "text": "t"}, UNCERTAIN_RUN])
    assert next_move(Guard(s)) == "decline"
    c = step_of(s)
    x = c.states[-1]
    assert not written([c], B, P.Call)  # no call made
    assert x.transcript[-1]["out"] == P.refused("uncertain_not_repeated") and x.action is None
    other = agent(action={**RUN, "input": {"argv": ["false"]}}, transcript=[{"role": "user", "text": "t"}, UNCERTAIN_RUN])
    assert next_move(Guard(other)) == "call_tool"  # another call is the Model's to make
    done = step_of(agent(action={"action": "final", "text": "lines: ?"},
                         transcript=[{"role": "user", "text": "t"}, UNCERTAIN_RUN]))
    [reply] = written([done], A)
    assert reply.out == P.ok({"text": "lines: ?", "uncertain": [{"tool": "sandbox", "req": UNCERTAIN_RUN["req"]}]})


def test_agent_stops_after_its_tool_call_budget():
    steps = [{"role": "tool", "tool": "sandbox", "op": "run", "req": {"op": "run", "n": i}, "out": P.ok(), "id": f"c{i}"}
             for i in range(MAX_TOOL_CALLS)]
    s = agent(action=RUN, transcript=[{"role": "user", "text": "t"}, *steps])
    assert next_move(Guard(s)) == "give_up"
    x = step_of(s).states[-1]
    assert x.action == {"action": "final", "text": f"stopped after {MAX_TOOL_CALLS} tool calls"}
