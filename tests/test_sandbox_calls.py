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
    """SEL4 T0: the same call(κ, q) read twice while its attach was outstanding gives two attach
    replies; only the first records an intent (found by review)."""
    job = {"via": VIA.to_json(), "key": 7, "req": {"op": "run", "argv": ["true"]}, "attached": {"resource": "x"}}
    s = SandboxState(ws=WS, work=[dict(job), dict(job)])
    s = run(s).states[-1]
    s = run(s).states[-1]
    intents = [e for e in s.record if e["key"] == 7]
    assert len(intents) == 1 and intents[0]["st"] == "intent", s.record


def test_bound_once_and_unbound_refuses_to_run():
    bind = lambda key, end: {"via": VIA.to_json(), "key": key, "req": {"op": "bind", "ws": end.to_json()}}  # noqa: E731
    s = run(SandboxState(work=[{"via": VIA.to_json(), "key": 1, "req": {"op": "run", "argv": ["true"]}}]))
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
