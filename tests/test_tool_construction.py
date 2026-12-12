"""The Tool constructions (production.md A1–A2; programs.md §5, §17), on the program alone: one
record entry per call, repeat and conflict from the record, the invocation edges of each effect
class, Interaction's prompt graph, and Workspace scopes."""

from __future__ import annotations

from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_interaction import InteractionState, UserInteraction
from entelia_std import protocol as P
from entelia_workspace import Workspace, WorkspaceState

from test_core_construction import calls, written

A, B, PARENT = (Endpoint(Init(i), "+") for i in range(3))
NAMES = {"a": A, "b": B, "parent": PARENT}




def settle(program, s, **chans: Payload):
    commits = []
    while True:
        view = View(program.typed_state(s), {e: chans.get(n, Payload([])) for n, e in NAMES.items()})
        c = translate(program, view, x=7, n=1, trace=True)
        chans = {}
        if c.kind != "step":
            return s, commits
        commits.append(c)
        s = c.states[-1]


def test_interaction_asks_once_and_answers_through_iota():
    ui = UserInteraction()
    s, commits = settle(ui, InteractionState(parent=PARENT), a=calls((1, {"op": "ask", "question": "ok?"})))
    [prompt_write] = [st for c in commits for st in c.steps if type(st).__name__ == "Write" and st.ep != A]
    assert [e["st"] for e in s.record] == ["intent"] and len(s.ids) == 1 and not written(commits, A)
    s, commits = settle(ui, s, a=calls((1, {"op": "ask", "question": "ok?"})))  # asked again: from the record
    assert [m.out for m in written(commits, A)] == [P.UNCERTAIN] and len(s.record) == 1 and len(s.ids) == 1
    assert prompt_write is not None


def test_interaction_refuses_without_a_parent_and_records_nothing():
    s, commits = settle(UserInteraction(), InteractionState(), a=calls((1, {"op": "ask", "question": "q"})))
    assert [m.out for m in written(commits, A)] == [P.refused("bad_request")] and s.record == []


def test_workspace_scopes_narrow_only(monkeypatch):
    ws = Workspace()
    s0 = WorkspaceState(resource="r", scopes=[[A.to_json(), "/users/alice", "r"]])
    s, commits = settle(ws, s0, a=calls((1, {"op": "narrow", "prefix": "/users/alice/docs", "mode": "r"}),
                                        (2, {"op": "narrow", "prefix": "/users", "mode": "r"}),
                                        (3, {"op": "narrow", "prefix": "/users/alice/x", "mode": "rw"})))
    outs = sorted((m.key, P.outcome(m.out)) for m in written(commits, A))
    assert outs == [(1, "ok"), (2, "refused"), (3, "refused")]
    assert [k[1:] for k in s.scopes] == [["/users/alice", "r"], ["/users/alice/docs", "r"]]
    assert [e["key"] for e in s.record] == [1]  # refusals are not recorded
    s, commits = settle(ws, s, b=calls((9, {"op": "read", "path": "/x"})))  # an end with no scope
    assert [m.out for m in written(commits, B)] == [P.refused("no_scope")]


def test_a_used_key_with_another_request_is_a_conflict():
    ws = Workspace()
    s0 = WorkspaceState(resource="r", scopes=[[A.to_json(), "/u", "r"]])
    s, _ = settle(ws, s0, a=calls((1, {"op": "narrow", "prefix": "/u/a"})))
    s, commits = settle(ws, s, a=calls((1, {"op": "narrow", "prefix": "/u/b"})))
    assert [m.out for m in written(commits, A)] == [P.refused("conflict")] and len(s.scopes) == 2


def test_a_replaced_worker_never_invokes_an_earlier_intent(monkeypatch):
    """H_NR 4: an intent recorded under one right and found under another (a Worker replaced) is
    answered ``uncertain``, never invoked."""
    from entelia_sandbox import Sandbox, SandboxState

    invoked = []
    monkeypatch.setattr(Sandbox, "invoke", lambda self, s, job: invoked.append(job) or P.ok())
    sb = Sandbox()
    job = {"via": A.to_json(), "key": 1, "req": {"op": "run", "argv": ["true"]}}
    s = SandboxState(ws=B, work=[{**job, "status": "ready", "attached": {"resource": "r"}}])
    view = lambda s: View(sb.typed_state(s), {A: Payload([]), B: Payload([])})  # noqa: E731

    class Activation:
        def __init__(self, right: int, left: float = 3000) -> None:
            self.right, self.ended, self.lease_ms, self.lease_left_ms = right, False, 3000, left

    from entelia_std import runtime
    monkeypatch.setattr(runtime, "current", lambda: Activation(7))
    c = translate(sb, view(s), x=7, n=1, trace=True)
    s = c.states[-1]
    assert [e["st"] for e in s.record] == ["intent"] and s.record[0]["x"] == 7
    monkeypatch.setattr(runtime, "current", lambda: Activation(8))  # the Worker replaced: another right
    c = translate(sb, view(s), x=8, n=1, trace=True)
    s = c.states[-1]
    assert [e["st"] for e in s.record] == ["uncertain"] and invoked == []
    assert [m.out for m in written([c], A)] == [P.UNCERTAIN]


def test_no_invocation_without_enough_lease_left(monkeypatch):
    """H_NR's supported path: an intent is invoked under its own right only while at least the
    margin of the lease is surely left at the Engine; otherwise the computation stops, nothing is
    invoked, and nothing is committed (a later right answers the intent ``uncertain``)."""
    import pytest
    from entelia.worker import ActivationOver
    from entelia_sandbox import Sandbox, SandboxState
    from entelia_std import runtime

    monkeypatch.setattr(runtime, "_invoked", {})  # this Worker process's per-right starts: none yet
    invoked = []
    monkeypatch.setattr(Sandbox, "invoke", lambda self, s, job: invoked.append(job) or P.ok())
    sb = Sandbox()
    job = {"via": A.to_json(), "key": 1, "req": {"op": "run", "argv": ["true"]}}
    s = SandboxState(ws=B, work=[], record=[{**job, "st": "intent", "x": 7}])
    view = View(sb.typed_state(s), {A: Payload([]), B: Payload([])})

    class Activation:
        right, ended, lease_ms = 7, False, 3000

        def __init__(self, left: float) -> None:
            self.lease_left_ms = left

    monkeypatch.setattr(runtime, "current", lambda: Activation(900))  # under a third of 3000
    with pytest.raises(ActivationOver):
        translate(sb, view, x=7, n=1, trace=True)
    assert invoked == []
    monkeypatch.setattr(runtime, "current", lambda: Activation(2500))
    c = translate(sb, view, x=7, n=1, trace=True)
    assert [e["st"] for e in c.states[-1].record] == ["done"] and len(invoked) == 1


def test_no_intent_without_enough_lease_left(monkeypatch):
    """The intent is recorded only while the activation could still invoke it: without enough of
    the lease left, nothing is committed and the call waits for the next right (no ``uncertain``
    for an effect never started)."""
    import pytest
    from entelia.worker import ActivationOver
    from entelia_sandbox import Sandbox, SandboxState
    from entelia_std import runtime

    sb = Sandbox()
    job = {"via": A.to_json(), "key": 1, "req": {"op": "run", "argv": ["true"]}}
    s = SandboxState(ws=B, work=[{**job, "status": "ready", "attached": {"resource": "r"}}])
    view = View(sb.typed_state(s), {A: Payload([]), B: Payload([])})

    class Activation:
        right, ended, lease_ms, lease_left_ms = 7, False, 3000, 500

    monkeypatch.setattr(runtime, "current", lambda: Activation())
    with pytest.raises(ActivationOver):
        translate(sb, view, x=7, n=1, trace=True)
