"""The remaining constructions (production.md A2; programs.md §17), on the program alone: Model
(read: invoked in the reading commit, repeated from the record), MCP (the configured effect
class), Auth (ends bound by the service; credentials under the binding). The Agent: ``test_agent.py``."""

from __future__ import annotations

import pytest
from entelia import initialization
from entelia.initialization import InitError
from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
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


def test_a_derived_auth_end_is_restricted_to_at_most_its_parents_resources(monkeypatch):
    """B5 (agent.md §5.7): ``derive`` with ``resources`` makes an end of the same principal that
    acquires credentials only for those resources, and never more than the deriving end's."""
    from entelia_auth import authz, credentials
    monkeypatch.setattr(authz, "allow", lambda p, a: p == "alice")
    monkeypatch.setattr(credentials, "issue", lambda resource, principal: f"cred-{principal}-{resource}")
    s, commits = settle(Auth(), AuthState(admins=[A]), a=calls((1, {"op": "session", "principal": "alice"})))
    top = P.ep(s.bound[0][0])

    n = iter(range(10, 100))

    def ask(s, end, key, req):  # each commit at its own position: the new ends' names differ
        view = View(Auth().typed_state(s), {A: Payload([]), B: Payload([]), end: calls((key, req))})
        c = translate(Auth(), view, x=next(n), n=1, trace=True)
        return c.states[-1], [m.out for m in written([c], end)]

    s, [out] = ask(s, top, 2, {"op": "derive", "resources": ["mcp", "web"]})
    child = next(P.ep(b[0]) for b in s.bound if P.ep(b[0]).dual == P.ep(P.ok_end(out)))
    assert s.bound[-1][1:] == ["alice", ["mcp", "web"]]
    s, outs = ask(s, child, 1, {"op": "acquireCredential", "resource": "mcp"})
    assert outs == [P.ok({"cred": "cred-alice-mcp"})]
    s, outs = ask(s, child, 2, {"op": "acquireCredential", "resource": "mail"})
    assert outs == [P.refused("denied")]
    s, [out] = ask(s, child, 3, {"op": "derive", "resources": ["web", "mail"]})  # never widened
    assert s.bound[-1][1:] == ["alice", ["web"]]
    s, outs = ask(s, child, 4, {"op": "derive", "resources": "mcp"})
    assert outs == [P.refused("bad_request")]
    s, outs = ask(s, top, 3, {"op": "acquireCredential", "resource": "mail"})
    assert outs == [P.ok({"cred": "cred-alice-mail"})]  # the parent's own end is unchanged
