"""The Sandbox's call discipline, on the program alone (``translate``, no server)."""

from __future__ import annotations

from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_sandbox import Sandbox, SandboxState

VIA, WS, OTHER = Endpoint(Init(0), "+"), Endpoint(Init(1), "+"), Endpoint(Init(2), "+")


def run(state: SandboxState, owned=(VIA, WS, OTHER)):
    p = Sandbox()
    return translate(p, View(p.typed_state(state), {e: Payload([]) for e in owned}), x=5, n=1)


def after(state: SandboxState):
    """``bind`` and ``status``: the intent in one commit, the result in the next (T2)."""
    s = run(state).states[-1]
    assert [e["st"] for e in s.record][-1:] == ["intent"]
    return run(s)


def replies(commit) -> list[bytes]:
    return [m for st in commit.steps if type(st).__name__ == "Write" for m, _ in st.value.items()]


def test_one_intent_per_call_when_the_call_is_read_twice(effect_ledger):
    """SEL4 T0: the same call(κ, q) read again after its intent is recorded is answered from the
    record (``uncertain`` while open); a second intent is never recorded. While the first is in
    ``work``, the second stays unread (the keyed machine allows one entry per end and key)."""
    job = {"via": VIA.to_json(), "key": 7, "req": {"op": "run", "argv": ["true"]}}
    s = SandboxState(ws=WS, runtime={"id": "sbx-1", "status": "bound"}, work=[{**job, "status": "ready", "attached": {"resource": "x"}}])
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
    s = after(SandboxState(work=[bind(2, WS)])).states[-1]
    assert s.ws == WS
    s.work = [bind(3, OTHER)]  # a second bind, through any end
    c = after(s)
    assert any(b"not_bindable" in m for m in replies(c)) and c.states[-1].ws == WS


def test_a_run_stays_within_the_bound_scope():
    s = SandboxState(ws=WS)
    job = {"via": VIA.to_json(), "key": 1, "req": {"op": "run", "argv": ["true"], "dir": "/users/bob"},
           "attached": {"resource": "x", "prefix": "/users/alice", "mode": "rw"}}
    assert Sandbox().invoke(s, job) == {"refused": "out_of_scope: dir must be within /users/alice"}
    job["req"]["dir"] = "/users/alice/../bob"
    assert Sandbox().invoke(s, job) == {"refused": "out_of_scope: dir must be within /users/alice"}


def test_an_empty_dir_is_no_directory_given(monkeypatch):
    """Models fill optional fields with ``""``: an empty ``dir`` runs at the root of the bound scope,
    as an omitted one does (found by the reference deployment's scenario 8)."""
    import entelia_sandbox
    seen = []

    class Runtime:
        def ensure(self, rid, attached):
            return False

        def exec(self, rid, argv, rel, attached, tag=None):
            seen.append(rel)
            return {"exit": 0, "stdout": "", "stderr": "", "synced": True}
    monkeypatch.setattr(entelia_sandbox, "resolve", lambda driver: Runtime())
    s = SandboxState(ws=WS, runtime={"id": "sbx-1", "status": "bound"})
    attached = {"resource": "x", "prefix": "/users/alice", "mode": "rw"}
    for where in ("", None, "/users/alice"):
        req = {"op": "run", "argv": ["true"], **({"dir": where} if where is not None else {})}
        assert "ok" in Sandbox().invoke(s, {"via": VIA.to_json(), "key": 1, "req": req, "attached": attached})
    assert seen == ["", "", ""]


def test_the_runtime_identity_is_committed_at_bind_and_disposal_stops_runs(effect_ledger):
    """sandbox-runtime-lifecycle.md: the runtime id is in the committed state from bind on (no
    external effect yet); status answers from it; after dispose, runs are refused ``disposed``."""
    call = lambda key, req: {"via": VIA.to_json(), "key": key, "req": req, "status": "accepted"}  # noqa: E731
    s = after(SandboxState(driver="process", work=[call(1, {"op": "bind", "ws": WS.to_json()})])).states[-1]
    rid = s.runtime["id"]
    assert s.runtime == {"id": rid, "status": "bound"} and rid.startswith("sbx-")
    again = after(SandboxState(driver="process", work=[call(1, {"op": "bind", "ws": WS.to_json()})])).states[-1]
    assert again.runtime["id"] == rid  # recomputed: the same identity
    s.work = [call(2, {"op": "status"})]
    c = after(s)
    assert any(rid.encode() in m and b"running" in m for m in replies(c)), c.steps
    s = c.states[-1]
    s.work = [call(3, {"op": "dispose"})]
    s = run(s).states[-1]
    assert s.runtime["status"] == "disposing" and [e["st"] for e in s.record if e["key"] == 3] == []
    s = run(s).states[-1]  # the intent in a later commit (H_NR)
    assert [e["st"] for e in s.record if e["key"] == 3] == ["intent"]
    s.work = [call(4, {"op": "run", "argv": ["true"]})]
    c = run(s)
    assert any(b"disposed" in m for m in replies(c)), c.steps


def test_an_unresolvable_driver_is_never_answered_nor_intended():
    """No fallback: a driver this Worker cannot run stops the computation before any intent."""
    import pytest
    from entelia_sandbox import Unresolvable
    call = {"via": VIA.to_json(), "key": 1, "req": {"op": "run", "argv": ["true"]}, "status": "accepted"}
    s = SandboxState(driver="nfs-vm", ws=WS, runtime={"id": "sbx-0123456789", "status": "bound"}, work=[call])
    with pytest.raises(Exception) as e:
        run(s)
    assert isinstance(e.value, Unresolvable) or "Unresolvable" in repr(e.value) or "nfs-vm" in str(e.value)


def test_observations_are_named_by_their_call_and_go_with_their_released_entries():
    """Directive F.2 (review): the runtime's history is bounded. ``seen`` marks an observed run by
    (end, key), never by key alone (two callers may use one key), and keeps only marks whose
    record entries are still kept; ``lost`` is a count."""
    from entelia_sandbox import SandboxState, _unobserved
    a, b = "end-a", "end-b"
    created = {"ok": {"runtime": "created"}}
    s = SandboxState(runtime={"id": "rt-1", "status": "bound", "seen": [[a, 1]]},
                     record=[{"via": a, "key": 1, "req": {"op": "run"}, "st": "done", "out": created},
                             {"via": b, "key": 1, "req": {"op": "run"}, "st": "done", "out": {"ok": {"runtime": "recreated"}}}])
    e = _unobserved(s)
    assert (e["via"], e["key"]) == (b, 1)  # the same key on another end is another observation
