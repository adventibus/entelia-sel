"""What each existing Tool does with the effect ledger, on the program alone: its class, the
idempotency key it sends, what it declares, and states written before there was a ledger."""

from __future__ import annotations

import json

import pytest
from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_auth import Auth, AuthState
from entelia_mcp import Mcp, McpState
from entelia_sandbox import Sandbox, SandboxState
from entelia_std import effects, runtime
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from entelia_workspace import Workspace, WorkspaceState

A = Endpoint(Init(0), "+")


class Activation:
    executor, ended, lease_ms, lease_left_ms = "tool", False, 3000, 3000

    def __init__(self, right: int, n: int = 1) -> None:
        self.right, self.n = right, n


@pytest.fixture
def ledger(effect_ledger) -> Ledger:
    return Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"])


@pytest.fixture
def served(monkeypatch):
    """Runs a program from a state and a call until it rests, under a right: the state and answers."""
    monkeypatch.setattr(runtime, "_invoked", {})  # a Worker process of its own
    def run(program, s, *call, right: int):
        outs, chan = [], P.Call(*call).payload() if call else Payload([])
        for n in range(1, 20):
            monkeypatch.setattr(runtime, "current", lambda n=n: Activation(right, n))
            owned = {A: chan, **({s.ws: Payload([])} if getattr(s, "ws", None) else {})}
            c = translate(program, View(program.typed_state(s), owned), x=right, n=n, trace=True)
            if c.kind != "step":
                return s, outs
            s, chan = c.states[-1], Payload([])
            outs += [P.Reply.from_bytes(m).out for st in c.steps if type(st).__name__ == "Write" for m, _ in st.value.items()]
        raise AssertionError("no rest")
    return run


@pytest.fixture
def server(monkeypatch, effect_ledger):
    """An MCP server that honours idempotency keys: a key seen before gets its first answer again."""
    import entelia_mcp.client
    from entelia_std import credentials
    answers, sent = {}, []

    class Client:
        def session(self, server, msgs, secret):
            p = msgs[0]["params"]
            key = p.get("_meta", {}).get("idempotencyKey")
            sent.append(key)
            said = {"result": {"content": [{"text": json.dumps(p["arguments"])}]}}
            return [said if key is None else answers.setdefault(key, said)]
    monkeypatch.setattr(entelia_mcp.client, "StdioClient", lambda cfg: Client())
    monkeypatch.setattr(credentials, "resolve", lambda ref, resource, cfg=None: "s" if ref else None)
    server = {"command": ["true"], "dedup_ttl_ms": 60_000}
    runtime.configure({**effect_ledger, "mcp_servers": {"tools": server}})
    return server, sent


def mcp_call(**inp) -> dict:
    return {"op": "invoke", "operation": "add", "input": inp, "cred": "cred-1"}


def test_d1_another_request_under_the_same_end_and_key_gets_its_own_answer(server, served, ledger):
    """D1: after a restore the key counter is back, and κ comes again with another request. The
    service honours idempotency keys; with ``call_id`` as the key it answers the new request."""
    s = McpState(server="tools", effect="deduplicated")
    _, first = served(Mcp(), s, 1, mcp_call(n=1), right=1)
    _, again = served(Mcp(), s, 1, {**mcp_call(n=1), "cred": "cred-renewed"}, right=2)  # the same call
    _, other = served(Mcp(), s, 1, mcp_call(n=2), right=3)  # the state as restored, another request
    assert [json.loads(o[0]["ok"]["content"][0]) for o in (first, again, other)] == [{"n": 1}, {"n": 1}, {"n": 2}]
    keys = server[1]
    assert keys[0] == keys[1] != keys[2] and [r["call_id"] for r in ledger.rows()] == [keys[0], keys[2]]


def test_ef09_a_deduplicated_call_past_its_ttl_is_uncertain_and_never_sent(server, served, ledger, monkeypatch):
    s = McpState(server="tools", effect="deduplicated")
    served(Mcp(), s, 1, mcp_call(n=1), right=1)
    now = effects.now_ms()
    monkeypatch.setattr(effects, "now_ms", lambda: now + 61_000)
    after, outs = served(Mcp(), s, 1, mcp_call(n=1), right=2)
    [row] = ledger.rows()
    assert outs == [P.uncertain(row["call_id"])] and len(server[1]) == 1
    assert [e["st"] for e in after.record] == ["uncertain"]
    _, outs = served(Mcp(), after, 1, mcp_call(n=1), right=3)  # asked again: from the record
    assert outs == [P.uncertain(row["call_id"])] and len(server[1]) == 1


def test_d2_a_nonrepeatable_call_that_ran_is_not_run_by_a_restored_state(server, served, ledger):
    s = McpState(server="tools")
    _, outs = served(Mcp(), s, 1, mcp_call(n=1), right=1)
    assert "ok" in outs[0]
    after, outs = served(Mcp(), s, 1, {**mcp_call(n=1), "cred": "cred-renewed"}, right=2)
    assert len(server[1]) == 1 and P.outcome(outs[0]) == "uncertain" and [e["st"] for e in after.record] == ["uncertain"]
    [row] = ledger.rows()
    assert len(row["attempts"]) == 1 and [c[0] for c in row["intents"]] == [1] and row["results"][-1][0] == "uncertain"


def test_nothing_secret_reaches_the_ledger(server, served, ledger):
    """C-g and the identity: no credential, no secret of the URL, no text of a user's file."""
    conf, _ = server
    conf["url"] = "https://user:pw-in-url@mcp.example:8443/mcp?key=q-in-url"
    s, _ = served(Mcp(), McpState(server="tools"), 1, mcp_call(n=1), right=1)
    assert s.ledger_id and s.ledger_seq
    [row] = ledger.rows()
    assert row["identity"]["target"] == {"server": "tools", "url": "https://mcp.example:8443/mcp", "account": "mcp"}
    raw = ledger.path.read_bytes()
    assert not any(x in raw for x in (b"cred-1", b"pw-in-url", b"q-in-url"))
    ws = Workspace()
    assert ws.shown({"op": "write", "path": "/a", "text": "t", "data": "d"}) == {"op": "write", "path": "/a"}
    assert ws.retain_results is False and Auth().retain_results is False


def test_a_state_written_before_the_ledger_is_served(served, effect_ledger, ledger, monkeypatch):
    """State version 1: no ``ledger_id``, an open intent without its commit or ``call_id``. The intent
    is of an earlier right: ``uncertain``, with a ``call_id`` to resolve it by."""
    ran = []
    monkeypatch.setattr(Sandbox, "invoke", lambda self, s, job: ran.append(1) or P.ok())
    sb, req = Sandbox(), {"op": "run", "argv": ["true"]}
    old = {"ws": Endpoint(Init(1), "+"), "runtime": {"id": "sbx-1", "status": "bound"},
           "record": [{"via": A.to_json(), "key": 1, "req": req, "st": "intent", "out": None, "x": 3}]}
    s = sb.state_of(sb.typed_state(SandboxState(**old)))
    s, [out] = served(sb, s, right=9)
    assert ran == [] and P.uncertain_call(out) == s.record[0]["call_id"] == next(iter(ledger.rows()))["call_id"]


def test_what_each_tool_declares():
    """No guarantee that a backend does not give: no existing Tool has a deadline, a deduplication
    window or an authoritative check by itself; the MCP server's are the operator's to state."""
    for tool, s in ((Workspace(), WorkspaceState()), (Auth(), AuthState()), (Sandbox(), SandboxState()), (Mcp(), McpState(server="x"))):
        for name in ("effect_deadline_ms", "dedup_ttl_ms"):
            v = getattr(tool, name)
            assert (v(s) if callable(v) else v) is None, (tool, name)
        assert tool.reconcile is None
    assert Sandbox().client_wait_ms(SandboxState()) == 30_000
    runtime.configure({"mcp_servers": {"x": {"dedup_ttl_ms": 5, "effect_deadline_ms": 7}}})
    try:
        assert (Mcp().dedup_ttl_ms(McpState(server="x")), Mcp().effect_deadline_ms(McpState(server="x"))) == (5, 7)
    finally:
        runtime.configure({})


@pytest.mark.parametrize("cls", [Workspace, Auth, Sandbox, Mcp])
def test_without_a_ledger_every_class_that_needs_one_is_refused(cls, served, monkeypatch):
    """Not configured: neither invoked nor answered, and the failure is of the kind that is never
    counted as the program's (``NotHere``)."""
    monkeypatch.setattr(cls, "invoke", lambda self, s, job: pytest.fail("invoked"))
    monkeypatch.setattr(cls, "reachable", lambda self, s, job: None)
    end = A.to_json()
    s, req = {Workspace: (WorkspaceState(resource="r", scopes=[[end, "/u", "rw"]]), {"op": "write", "path": "/u/a", "text": "x"}),
              Auth: (AuthState(admins=[A], bound=[[end, "alice"]]), {"op": "acquireCredential", "resource": "r"}),
              Sandbox: (SandboxState(ws=Endpoint(Init(1), "+"), runtime={"id": "sbx-1", "status": "bound"}, work=[
                  {"via": end, "key": 1, "req": {"op": "run", "argv": ["true"]}, "status": "ready", "attached": {}}]), None),
              Mcp: (McpState(server="x"), mcp_call(n=1))}[cls]
    with pytest.raises(effects.Unusable) as e:
        served(cls(), s, *((1, req) if req else ()), right=1)
    assert e.value.why == "ledger_unavailable" and isinstance(e.value, runtime.NotHere)
