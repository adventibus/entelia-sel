"""What each Tool does with the effect ledger: its class, the idempotency key it sends, what it declares. A
``Bench`` made anew has the channels of the first one: its Tool is the one a restore took back to before the call."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from entelia_auth import Auth, AuthState, Bound
from entelia_mcp import Bound as McpBound, Limits, Mcp, McpState
from entelia_model import Model, ModelState
from entelia_sandbox import Runtime, Sandbox, SandboxState
from entelia_std import effects, effects_admin, runtime
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from entelia_std.tool import ToolState
from entelia_workspace import Scope, Workspace, WorkspaceState
from inprocess import Bench


@pytest.fixture
def ledger(effect_ledger) -> Ledger:
    return Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"])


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
            said = {"result": {"content": [{"type": "text", "text": json.dumps(p["arguments"])}]}}
            return [said if key is None else answers.setdefault(key, said)]
    monkeypatch.setattr(entelia_mcp.client, "StdioClient", lambda cfg: Client())
    monkeypatch.setattr(credentials, "resolve", lambda ref, resource, cfg=None: "s" if ref else None)
    server = {"command": ["true"]}
    runtime.configure({**effect_ledger, "mcp_servers": {"tools": server}})
    return server, sent


def mcp(effect: str = "nonrepeatable", **state) -> Bench:
    """End ``a`` is the one its creator named; the server's key memory is stated at creation (mcp.md §9)."""
    return Bench(Mcp, lambda own: McpState(server="tools", effect=effect, narrowed=[McpBound(own.a)], limits=Limits(dedup_ttl_ms=60_000),
                                           **{k: v(own) for k, v in state.items()}))


def mcp_call(**inp) -> dict:
    return {"op": "invoke", "operation": "add", "input": inp, "cred": "cred-1"}


def one(b: Bench, key: int, req: dict) -> dict:
    [out] = b.ask("a", (key, req)).values()
    return out


def test_d1_another_request_under_the_same_end_and_key_gets_its_own_answer(server, ledger):
    """D1: after a restore the key counter is back, and κ comes again with another request. The
    service honours idempotency keys; with ``call_id`` as the key it answers the new request."""
    outs = [one(mcp("deduplicated"), 1, req) for req in (mcp_call(n=1), {**mcp_call(n=1), "cred": "cred-renewed"}, mcp_call(n=2))]
    assert [json.loads(o["ok"]["content"][0]["text"]) for o in outs] == [{"n": 1}, {"n": 1}, {"n": 2}]
    keys = server[1]
    assert keys[0] == keys[1] != keys[2] and [r["call_id"] for r in ledger.rows()] == [keys[0], keys[2]]


def test_ef09_a_deduplicated_call_past_its_ttl_is_uncertain_and_never_sent(server, ledger, monkeypatch):
    one(mcp("deduplicated"), 1, mcp_call(n=1))
    now = effects.now_ms()
    monkeypatch.setattr(effects, "now_ms", lambda: now + 61_000)
    b = mcp("deduplicated")
    out = one(b, 1, mcp_call(n=1))
    [row] = ledger.rows()
    assert out == P.uncertain(row["call_id"]) and len(server[1]) == 1 and b.kept() == [(1, "uncertain")]
    assert one(b, 1, mcp_call(n=1)) == out and len(server[1]) == 1  # asked again: from the record


def test_d2_a_nonrepeatable_call_that_ran_is_not_run_by_a_restored_state(server, ledger):
    assert "ok" in one(mcp(), 1, mcp_call(n=1))
    b = mcp()
    out = one(b, 1, {**mcp_call(n=1), "cred": "cred-renewed"})
    assert len(server[1]) == 1 and P.outcome(out) == "uncertain" and b.kept() == [(1, "uncertain")]
    [row] = ledger.rows()
    assert len(row["attempts"]) == 1 and len(row["intents"]) == 1 and row["results"][-1][0] == "uncertain"


def number(text: str) -> dict:
    return {"$number": text}


@pytest.mark.parametrize("again", ["5e-1", "0.50"])
@pytest.mark.parametrize("effect", ["nonrepeatable", "deduplicated"])
def test_a_number_written_otherwise_is_never_a_second_call(server, ledger, effect, again):
    """programs.md §5.1: under the same end and key, ``conflict`` while the Tool has its record; from a
    restored state, the call the ledger has. A number of another value is another call (D1)."""
    b = mcp(effect)
    assert "ok" in one(b, 1, mcp_call(n=number("0.5"))) and len(server[1]) == 1
    assert one(b, 1, mcp_call(n=number(again))) == P.refused("conflict") and len(server[1]) == 1
    out = one(mcp(effect), 1, mcp_call(n=number(again)))
    [row] = ledger.rows()
    assert row["req"] == {"digest": effects.sha256({"op": "invoke", "operation": "add", "input": {"n": number("5e-1")}}),
                          "shown": {"op": "invoke", "operation": "add", "input": {"n": number("0.5")}}}
    if effect == "nonrepeatable":
        assert out == P.uncertain(row["call_id"]) and len(server[1]) == 1
    else:  # sent again within its ttl, under the same key: the service knows it
        assert "ok" in out and server[1] == [row["call_id"]] * 2
    one(mcp(effect), 1, mcp_call(n=number("0.51")))
    assert len(list(ledger.rows())) == 2


def test_nothing_secret_reaches_the_ledger(server, ledger):
    """C-g and the identity: no credential, no secret of the URL, no text of a user's file."""
    conf, _ = server
    conf["url"] = "https://user:pw-in-url@mcp.example:8443/mcp?key=q-in-url"
    b = mcp()
    one(b, 1, mcp_call(n=1))
    assert b.state.ledger_id and b.state.ledger_seq
    [row] = ledger.rows()
    assert row["identity"]["target"] == {"server": "tools", "url": "https://mcp.example:8443/mcp", "account": "mcp"}
    raw = ledger.path.read_bytes()
    assert not any(x in raw for x in (b"cred-1", b"pw-in-url", b"q-in-url"))
    ws = Workspace()
    assert ws.shown({"op": "write", "path": "/a", "text": "t", "data": "d"}) == {"op": "write", "path": "/a"}
    assert ws.retain_results is False and Auth().retain_results is False


def test_what_each_tool_declares():
    """No guarantee that a backend does not give: no existing Tool has a deadline, a deduplication
    window; only the Workspace has an authoritative check (``reconcile``, workspace.md §6.4); the MCP server's are the
    operator's to state."""
    for tool, s in ((Workspace(), WorkspaceState()), (Auth(), AuthState()), (Sandbox(), SandboxState()), (Mcp(), McpState(server="x"))):
        for name in ("effect_deadline_ms", "dedup_ttl_ms"):
            v = getattr(tool, name)
            assert (v(s) if callable(v) else v) is None, (tool, name)
        # Workspace: by the tag a conditional change leaves; Sandbox: a ``dispose`` once the runtime is disposed
        # (sandbox.md II §9 change 9), never a command
        assert tool.reconcile is None or isinstance(tool, (Auth, Workspace, Sandbox))
    assert callable(Auth().reconcile)       # its store keeps every call under its call_id (auth.md §II.6)
    run = {"identity": {"op": "run"}}
    assert Sandbox().reconcile(SandboxState(), "c", run) == "unknown"
    assert Sandbox().client_wait_ms(SandboxState()) == 30_000
    stated = McpState(server="x", limits=Limits(dedup_ttl_ms=5, effect_deadline_ms=7))   # in its state, never a Worker's
    assert (Mcp().dedup_ttl_ms(stated), Mcp().effect_deadline_ms(stated)) == (5, 7)


WITHOUT = {
    Workspace: (lambda own: WorkspaceState(resource="r", scopes=[Scope(own.a, "/u", "rw")]), {"op": "write", "path": "/u/a", "text": "x"}),
    Auth: (lambda own: AuthState(admins=[own.b], bound=[Bound(own.a, "alice")]), {"op": "acquireCredential", "resource": "r"}),
    Sandbox: (lambda own: SandboxState(mode="standalone", connection=None, handover=own.a, runtime=Runtime("sbx-1")),
              {"op": "run", "argv": ["true"]}),
    Mcp: (lambda own: McpState(server="x", narrowed=[McpBound(own.a)]), mcp_call(n=1))}


@pytest.mark.parametrize("cls", list(WITHOUT))
def test_without_a_ledger_every_class_that_needs_one_is_refused(cls, monkeypatch):
    """Not configured: neither invoked nor answered, and the failure is of the kind that is never
    counted as the program's (``NotHere``)."""
    monkeypatch.setattr(cls, "invoke", lambda self, s, job: pytest.fail("invoked"))
    monkeypatch.setattr(cls, "reachable", lambda self, s, job: None)
    make, req = WITHOUT[cls]
    b = Bench(cls, make)
    b.send("a", (1, req))
    with pytest.raises(effects.Unusable) as e:
        b.s.run()
        [attach] = b.me.read(P.Call, b.out["b"])  # the Sandbox asks its Workspace first
        b.send("b", P.Reply(attach.key, attach.req, P.ok({"driver": "filesystem", "resource": "r", "prefix": "/u", "mode": "rw"})))
        b.s.run()
    assert e.value.why == "ledger_unavailable" and isinstance(e.value, runtime.NotHere)


# ---- the record's releases (SEL4 T0′, T0″) and the ledger, together -----------------------------------------


def let_go(b: Bench, how: str, below: int) -> None:
    if how == "returned":
        return b.give_back("a")
    b.send("a", P.Release(below))
    b.s.run()


@pytest.mark.parametrize("how", ["release", "returned"])
def test_a_result_that_left_the_record_is_still_reserved(how, server, ledger):
    """The record gives a result up once its key is released or its channel closed. The ledger does not:
    the state from before the call, restored, comes to it again and does not make it."""
    b = mcp()
    assert "ok" in one(b, 1, mcp_call(n=1)) and b.kept() == [(1, "done")]
    bound = (b.state.ledger_id, b.state.ledger_seq)
    let_go(b, how, 2)
    assert b.state.record == [] and b.state.low == ({b.own["a"]: 2} if how == "release" else {})
    assert (b.state.ledger_id, b.state.ledger_seq) == bound and all(bound)  # the binding is not the record's
    again = mcp()
    out = one(again, 1, mcp_call(n=1))
    assert len(server[1]) == 1 and P.outcome(out) == "uncertain" and again.kept() == [(1, "uncertain")]


@pytest.mark.parametrize("how", ["release", "returned"])
def test_an_uncertain_effect_outlives_its_key_and_its_channel(how, server, ledger):
    """T0: neither ends the responsibility for it. What ends it is a resolution, by its holder or an operator."""
    one(mcp(), 1, mcp_call(n=1))
    b = mcp()
    call_id = P.uncertain_call(one(b, 1, mcp_call(n=1)))
    let_go(b, how, 2)
    assert b.kept() == [(1, "uncertain")] and ledger.row(call_id) is not None
    if how == "release":  # the released key's effect is still resolved by its holder
        said = {"resolution_id": "r", "disposition": "happened", "by": "alice", "basis": "statement", "at": 1}
        assert one(b, 2, {"op": "record_resolution", "call_id": call_id, "resolution": said}) == P.ok({"recorded": "r"})
        assert ledger.row(call_id)["resolution"]["resolution_id"] == "r"
        let_go(b, how, 3)
        assert b.state.record == []


def test_while_the_ledger_cannot_be_used_nothing_is_released_unanswered(server, ledger):
    """Fenced between the intent and its settlement: the intent stays open, so its key's release
    removes nothing and its returned channel is not closed. Then it is settled."""
    def left(own):  # by a Worker that died right after the intent
        job = Job(own.a, 1, mcp_call(n=1))
        call = effects.Call(Mcp(), McpState(server="tools"), job, "nonrepeatable", [1, 0])
        return [Kept(job, St.INTENT, call_id=call.call_id, made=[1, 0])]
    b = mcp(record=left)
    effects_admin.fence(ledger, "op", "backup")
    b.send("a", P.Release(2))
    for gone in (False, True):
        if gone:
            b.me.give(b.out["a"], via=b.out["a"])
        with pytest.raises(effects.Unusable, match="fenced"):
            b.s.run()
        assert b.kept() == [(1, "intent")] and b.own["a"] in b.s.incoming
    effects_admin.unfence(ledger, "op")
    b.s.run()
    assert b.kept() == [(1, "uncertain")] and server[1] == []


def test_what_is_asked_about_an_effect_of_a_nonrepeatable_tool_is_an_intent_first(server, ledger):
    """T2 has no exception: every result of a non-repeatable Tool comes from an intent of the view."""
    b = mcp()
    one(b, 1, mcp_call(n=1))
    [row] = ledger.rows()
    out = one(b, 2, {"op": "check_effect", "call_id": row["call_id"], "disposition": "happened"})
    assert out["ok"]["why"] == "not_uncertain"
    seen = [k["st"] for h in b.s.history for k in states(h) if k["key"] == 2]
    assert seen[0] == "intent" and seen[-1] == "done"


def states(config: dict) -> list[dict]:
    from entelia_conformance import checks
    return checks.Snapshot(config).states["it"][1].get("record", [])


# ---- a ledger recovered without a call's row (effects_admin.recover, X1, C-b) ------------------------------------


class Lost(BaseException):
    """The Worker is gone in the middle of the invocation: after the intent commit, before any other."""


SECRET = "the-secret-itself"


def recovered_after_loss(b: Bench, tool, req: dict, path: Path, ns: str) -> dict:
    """The ledger lost while ``b``'s Tool holds one open intent: ``recover`` blocks its call under a row rebuilt from the
    committed state, which must be the very call (X1): the identity of the row reserved before, and ``sha256`` of it with
    the request as identified is the ``call_id``. The target its intent recorded (``Kept.target``) carries no secret.
    Returns the rebuilt row."""
    from entelia import codec
    from entelia_core.configurator import ConfiguratorState
    from entelia_std import decimals
    [k] = [k for k in b.state.record if k.st is St.INTENT]
    held = Ledger(path, ns)
    before = held.row(k.call_id)
    held.close()
    assert before is not None and k.target == before["identity"]["target"] and k.req_digest == before["req"]["digest"]
    shown = json.dumps(k.target)
    assert not any(x in shown for x in (SECRET, "cred-1", "pw", "key=q")), shown
    path.unlink()
    effects.head_path(path).unlink()
    snap = b.s.snapshot()
    snap["executors"]["local"] = snap["executors"].pop("it")   # outside a Worker, the executor a ledger call names
    snap["executors"]["conf"] = {"data": codec.typed("std.configurator", {"format": ConfiguratorState().format,
                                                                          "namespace": ns}).to_json()}

    class Engine:
        def point(self):
            return {"generation": 1, "journal_length": len(b.s.journal), "horizon": 0}

        def snapshot(self, prefix):
            return snap
    out = effects_admin.recover(path, None, Engine(), "op", "disk lost", accept_gap=True)
    assert out["open_intents_blocked"] == [k.call_id]
    row = Ledger(path, ns).row(k.call_id)
    assert row["identity"] == before["identity"] and row["req"]["digest"] == before["req"]["digest"]
    assert effects.sha256({**row["identity"], "req": decimals.normal(tool.identified(req))}) == k.call_id
    return row


CRASHED = {
    Workspace: WITHOUT[Workspace],
    Auth: (lambda own: AuthState(admins=[own.b], bound=[Bound(own.a, "alice")], effect="nonrepeatable"),
           {"op": "acquireCredential", "resource": "r"}),
    Mcp: (lambda own: McpState(server="x", narrowed=[McpBound(own.a)], resource="https://mcp.example"), mcp_call(n=1)),
    Model: (lambda own: ModelState(target={"driver": "d", "service": "s"}, model="m", effect="nonrepeatable"),
            {"op": "infer", "messages": [{"role": "user", "text": "hi"}], "stream": True}),
}   # the Sandbox's: tests/test_sandbox_calls.py, with its runtime backend


@pytest.mark.parametrize("cls", list(CRASHED), ids=lambda c: c.__name__)
def test_a_recovered_row_of_an_open_intent_is_the_call_its_call_id_names(cls, effect_ledger, monkeypatch):
    """X1 over a recovery (effects_admin._blocked): the row of a call lost with the ledger is rebuilt under the target
    and request its intent recorded, never ``None`` (seen as tests/test_external_effects.py
    ::test_cb_a_lost_ledger_is_recovered_from_its_backup failing). An MCP call's credential reference stands for a
    principal and scope in the target; neither the reference nor its secret is recorded."""
    import entelia_mcp
    import entelia_model
    from entelia_std import credentials
    runtime.configure({**runtime.config(), "mcp_servers": {"x": {"command": ["true"], "url": "https://u:pw@mcp.example/mcp?key=q"}}})
    monkeypatch.setattr(credentials, "resolve", lambda ref, resource, cfg=None: SECRET)
    monkeypatch.setattr(entelia_mcp, "whose", lambda server, resource, ref: {"principal": "alice", "scope": "tools"})
    monkeypatch.setattr(entelia_model.targets, "promise", lambda target, cfg: entelia_model.targets.Promise("nonrepeatable", None))
    monkeypatch.setattr(cls, "reachable", lambda self, s, job: None)

    def lost(self, s, job):
        raise Lost()
    monkeypatch.setattr(cls, "invoke", lost)
    make, req = CRASHED[cls]
    b = Bench(cls, make)
    b.send("a", (1, req))
    with pytest.raises(Lost):
        b.s.run()
    row = recovered_after_loss(b, cls(), req, Path(effect_ledger["effect_ledger"]), effect_ledger["system_namespace"])
    if cls is Mcp:
        assert row["identity"]["target"] == {"server": "x", "url": "https://mcp.example/mcp", "account": "https://mcp.example",
                                             "principal": "alice", "scope": "tools"}
