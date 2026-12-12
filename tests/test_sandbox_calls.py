"""The Sandbox's call discipline, on the program alone (``translate``, no server)."""

from __future__ import annotations

from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_sandbox import Sandbox, SandboxState

VIA, WS, OTHER = Endpoint(Init(0), "+"), Endpoint(Init(1), "+"), Endpoint(Init(2), "+")


def run(state: SandboxState, owned=(VIA, WS, OTHER)):
    p = Sandbox()
    return translate(p, View(p.typed_state(state), {e: Payload([]) for e in owned}), x=5, n=1)


def replies(commit) -> list[bytes]:
    return [m for st in commit.steps if type(st).__name__ == "Write" for m, _ in st.value.items()]


def test_one_intent_per_call_when_the_call_is_read_twice():
    """SEL4 T0: the same call(κ, q) read again after its intent is recorded is answered from the
    record (``uncertain`` while open); a second intent is never recorded. While the first is in
    ``work``, the second stays unread (the keyed machine allows one entry per end and key)."""
    job = {"via": VIA.to_json(), "key": 7, "req": {"op": "run", "argv": ["true"]}}
    s = SandboxState(ws=WS, work=[{**job, "status": "ready", "attached": {"resource": "x"}}])
    s = run(s).states[-1]
    assert [e["st"] for e in s.record] == ["intent"] and s.work == []
    s.work = [{**job, "status": "accepted"}]  # read again
    c = run(s)
    s = c.states[-1]
    assert [e["st"] for e in s.record if e["key"] == 7] == ["intent"] and s.work == [], s.record
    assert any(b"uncertain" in m for m in replies(c)), c.steps


def test_bound_once_and_unbound_refuses_to_run():
    call = lambda key, req: {"via": VIA.to_json(), "key": key, "req": req, "status": "accepted"}  # noqa: E731
    bind = lambda key, end: call(key, {"op": "bind", "ws": end.to_json()})  # noqa: E731
    s = run(SandboxState(work=[call(1, {"op": "run", "argv": ["true"]})]))
    assert any(b"unbound" in m for m in replies(s)), s.steps
    s = run(SandboxState(work=[bind(2, WS)])).states[-1]
    assert s.ws == WS
    s.work = [bind(3, OTHER)]  # a second bind, through any end
    c = run(s)
    assert any(b"not_bindable" in m for m in replies(c)) and c.states[-1].ws == WS


def test_a_run_stays_within_the_bound_scope():
    s = SandboxState(ws=WS)
    job = {"via": VIA.to_json(), "key": 1, "req": {"op": "run", "argv": ["true"], "dir": "/users/bob"},
           "attached": {"resource": "x", "prefix": "/users/alice", "mode": "rw"}}
    assert Sandbox().invoke(s, job) == {"refused": "out_of_scope"}
    job["req"]["dir"] = "/users/alice/../bob"
    assert Sandbox().invoke(s, job) == {"refused": "out_of_scope"}
