"""The Tool constructions (production.md A1–A2; programs.md §5, §17), on the program alone: one
record entry per call, repeat and conflict from the record, the invocation edges of each effect
class, Interaction's prompt graph, and Workspace scopes."""

from __future__ import annotations

from activation import NoEngine
from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_interaction import InteractionState, UserInteraction
from entelia_std import protocol as P
from entelia_workspace import Workspace, WorkspaceState

from test_core_construction import calls, written

A, B, PARENT = (Endpoint(Init(i), "+") for i in range(3))
NAMES = {"a": A, "b": B, "parent": PARENT}




def issued(s) -> list:
    """The service's own ends of the bindings it issued (``issue_end``): it holds them, as nobody
    in these tests gives the far end back (a binding of a closed end is forgotten, Forgets)."""
    out = []
    for f in ("bound", "scopes"):
        for b in (s.get(f) if isinstance(s, dict) else getattr(s, f, None)) or []:
            out.append(P.ep(b[0]) if isinstance(b[0], dict) else b[0])
    return out


def settle(program, s, **chans: Payload):
    commits = []
    while True:
        view = View(program.typed_state(s), {**{e: Payload([]) for e in issued(s)},
                                             **{e: chans.get(n, Payload([])) for n, e in NAMES.items()}})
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


def test_a_question_says_what_it_is_and_only_in_a_kinds_own_fields():
    """The ``kind`` and its fields are told on ι as the asking code gave them; fields that are not the
    kind's, or an address that is no web page, are refused."""
    good = [{}, {"kind": "approve", "about": {"tool": "t", "input": {"a": [1]}}, "conversation": "alloc.1.2.3"},
            {"kind": "plan", "about": {"plan": [{"tool": "t", "reason": "because"}]}},
            {"kind": "authorize", "about": {"service": "mcp", "url": "https://idp.example/consent"}}]
    bad = [{"kind": "other"}, {"kind": "question", "about": {"tool": "t", "input": {}}}, {"kind": "approve"},
           {"kind": "plan", "about": {"plan": []}}, {"kind": "authorize", "about": {"service": "mcp", "url": "javascript:alert(1)"}},
           {"conversation": 3}]
    for what in good:
        _, commits = settle(UserInteraction(), InteractionState(parent=PARENT), a=calls((1, {"op": "ask", "question": "q", **what})))
        [told] = [P.Prompt.from_bytes(m) for c in commits for st in c.steps if type(st).__name__ == "Write"
                  for m, _ in st.value.items()]
        assert (told.kind, told.about, told.conversation) == (what.get("kind", "question"), what.get("about"), what.get("conversation"))
    for what in bad:
        s, commits = settle(UserInteraction(), InteractionState(parent=PARENT), a=calls((1, {"op": "ask", "question": "q", **what})))
        assert [m.out for m in written(commits, A)] == [P.refused("bad_request")] and s.record == [], what


def test_workspace_scopes_narrow_only(monkeypatch, effect_ledger):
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


def test_a_replaced_worker_never_invokes_an_earlier_intent(monkeypatch, effect_ledger):
    """H_NR 4: an intent recorded under one right and found under another (a Worker replaced) is
    answered ``uncertain``, never invoked."""
    from entelia_sandbox import Sandbox, SandboxState

    invoked = []
    monkeypatch.setattr(Sandbox, "invoke", lambda self, s, job: invoked.append(job) or P.ok())
    sb = Sandbox()
    job = {"via": A.to_json(), "key": 1, "req": {"op": "run", "argv": ["true"]}}
    s = SandboxState(ws=B, runtime={"id": "sbx-1", "status": "bound"}, work=[{**job, "status": "ready", "attached": {"resource": "r"}}])
    view = lambda s: View(sb.typed_state(s), {A: Payload([]), B: Payload([])})  # noqa: E731

    class Activation(NoEngine):
        def __init__(self, right: int, left: float = 3000) -> None:
            self.executor, self.right, self.ended, self.lease_ms, self.lease_left_ms = "tool", right, False, 3000, left

    from entelia_std import runtime
    monkeypatch.setattr(runtime, "current", lambda: Activation(7))
    c = translate(sb, view(s), x=7, n=1, trace=True)
    s = c.states[-1]
    assert [e["st"] for e in s.record] == ["intent"] and s.record[0]["x"] == 7
    monkeypatch.setattr(runtime, "current", lambda: Activation(8))  # the Worker replaced: another right
    c = translate(sb, view(s), x=8, n=1, trace=True)
    s = c.states[-1]
    assert [e["st"] for e in s.record] == ["uncertain"] and invoked == []
    assert [m.out for m in written([c], A)] == [P.uncertain(s.record[0]["call_id"])]


def test_no_invocation_without_enough_lease_left(monkeypatch, effect_ledger):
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
    s = SandboxState(ws=B, runtime={"id": "sbx-1", "status": "bound"}, work=[], record=[{**job, "st": "intent", "x": 7}])
    view = View(sb.typed_state(s), {A: Payload([]), B: Payload([])})

    class Activation(NoEngine):
        executor, right, ended, lease_ms = "tool", 7, False, 3000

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
    s = SandboxState(ws=B, runtime={"id": "sbx-1", "status": "bound"}, work=[{**job, "status": "ready", "attached": {"resource": "r"}}])
    view = View(sb.typed_state(s), {A: Payload([]), B: Payload([])})

    class Activation(NoEngine):
        executor, right, ended, lease_ms, lease_left_ms = "tool", 7, False, 3000, 500

    monkeypatch.setattr(runtime, "current", lambda: Activation())
    with pytest.raises(ActivationOver):
        translate(sb, view, x=7, n=1, trace=True)


def test_a_poison_request_is_answered_after_bounded_attempts_and_the_next_call_is_served(monkeypatch):
    """Directive F.2 #6. A repeatable Tool whose invoke raises on one request (a defect, as acme/pdf
    on a file that was not a PDF) is tried a bounded number of times on a Worker, then answered
    ``refused(program_error)`` with the traceback logged; the call behind it is then served. A
    ``NotHere`` failure (the backend is not reachable from this Worker) is never answered."""
    import pytest
    from entelia_std import runtime
    from entelia_std.tool import ToolService, ToolState
    monkeypatch.setattr(runtime.time, "sleep", lambda s: None)

    class Pdf(ToolService):
        type = "test.pdf"
        State = ToolState
        EFFECT = "read"
        OPS = {"text": "invoke"}

        def invoke(self, s, job):
            if job["req"].get("file") == "bad":
                raise ValueError("not a pdf")
            if job["req"].get("file") == "elsewhere":
                raise runtime.NotHere("no such storage here")
            return P.ok({"text": job["req"]["file"]})

    tool = Pdf()
    pending = calls((1, {"op": "text", "file": "bad"}), (2, {"op": "text", "file": "good"}))
    s = ToolState()
    for attempt in range(runtime.FAILURES - 1):  # each attempt fails the activation: nothing committed
        with pytest.raises(ValueError):
            settle(tool, s, a=pending)
    s, commits = settle(tool, s, a=pending)
    assert [(m.key, m.out) for m in written(commits, A)] == [(1, P.refused("program_error")), (2, P.ok({"text": "good"}))]
    for attempt in range(runtime.FAILURES + 1):  # never answered: another Worker may reach it
        with pytest.raises(runtime.NotHere):
            settle(tool, ToolState(), a=calls((3, {"op": "text", "file": "elsewhere"})))
    # A transient failure (a rate limit, as a model provider's 429) is never counted as a defect:
    # tried again until it passes, then answered.
    import urllib.error
    limited = {"n": runtime.FAILURES + 2}

    class Busy(Pdf):
        def invoke(self, s, job):
            if limited["n"] > 0:
                limited["n"] -= 1
                raise urllib.error.HTTPError("https://model", 429, "Too Many Requests", {}, None)
            return P.ok({"text": "late"})

    busy, pending = Busy(), calls((4, {"op": "text", "file": "x"}))
    for attempt in range(runtime.FAILURES + 2):
        with pytest.raises(urllib.error.HTTPError):
            settle(busy, ToolState(), a=pending)
    s, commits = settle(busy, ToolState(), a=pending)
    assert [(m.key, m.out) for m in written(commits, A)] == [(4, P.ok({"text": "late"}))]
    assert runtime.transient(urllib.error.HTTPError("u", 503, "x", {}, None))
    assert not runtime.transient(urllib.error.HTTPError("u", 400, "x", {}, None))
    assert not runtime.transient(ValueError("not a pdf"))


def returned(program, s, ends):
    """The commits once the far end of ``A``'s channel has come back, with nothing unread."""
    commits = []
    while True:
        c = translate(program, View(program.typed_state(s), {e: Payload([]) for e in ends}), x=7, n=1, trace=True)
        if c.kind != "step":
            return s, commits
        commits.append(c)
        s = c.states[-1]
        closed = {x.chan for x in c.steps if type(x).__name__ == "Close"}
        ends = [e for e in ends if e.chan not in closed]


def test_a_closed_end_takes_its_results_and_its_bound_with_it():
    """SEL4 T0″: the commit that closes a returned channel drops the ``done`` entries and the bound
    of its end; another end's stay, and so does an ``uncertain`` entry."""
    ws = Workspace()
    entry = lambda e, k, st: {"via": e.to_json(), "key": k, "req": {"op": "stat", "path": "/u"}, "st": st,  # noqa: E731
                              "out": P.ok() if st == "done" else None, "x": None}
    s0 = WorkspaceState(resource="r", record=[entry(A, 9, "done"), entry(A, 10, "uncertain"), entry(B, 9, "done")],
                        low=[[A.to_json(), 8], [B.to_json(), 8]])
    s, commits = returned(ws, s0, [A, A.dual, B])
    assert [type(x).__name__ for x in commits[0].steps].count("Close") == 1
    assert [(e["via"], e["key"], e["st"]) for e in commits[0].states[-1].record] == \
        [(A.to_json(), 10, "uncertain"), (B.to_json(), 9, "done")]
    assert s.low == [[B.to_json(), 8]]


def test_a_channel_with_an_open_intent_is_not_closed():
    """T0: an intent is never removed; its channel waits for its outcome."""
    from entelia_std.tool import ToolService, ToolState

    class Slow(ToolService):
        type = "test.slow"
        EFFECT = "nonrepeatable"
        OPS = {"wait": "local"}
    intent = {"via": A.to_json(), "key": 1, "req": {"op": "wait"}, "st": "intent", "out": None, "x": None}
    s, commits = returned(Slow(), ToolState(record=[intent]), [A, A.dual])
    assert commits == [] and s.record == [intent]


def test_an_invocation_that_cannot_tell_its_effect_is_uncertain_not_done(monkeypatch, effect_ledger):
    """T3, T0: an invocation answered ``uncertain`` leaves its entry unsettled: it is no result, so a
    release never removes it."""
    from entelia_sandbox import Sandbox, SandboxState
    from entelia_std import runtime

    class Activation(NoEngine):
        executor, right, n, ended, lease_ms, lease_left_ms = "sandbox", 7, 1, False, 3000, 3000
    monkeypatch.setattr(runtime, "_invoked", {})
    monkeypatch.setattr(runtime, "current", lambda: Activation())
    monkeypatch.setattr(Sandbox, "invoke", lambda self, s, job: P.UNCERTAIN)
    job = {"via": A.to_json(), "key": 1, "req": {"op": "run", "argv": ["true"]}}
    s, commits = settle(Sandbox(), SandboxState(ws=B, runtime={"id": "sbx-1", "status": "bound"}, record=[{**job, "st": "intent", "out": None, "x": 7}]))
    assert [m.out for m in written(commits, A)] == [P.uncertain(s.record[0]["call_id"])]
    assert [(e["st"], e["out"]) for e in s.record] == [("uncertain", None)]
    s, _ = settle(Sandbox(), s, a=P.Release(2).payload())
    assert [e["st"] for e in s.record] == ["uncertain"]
