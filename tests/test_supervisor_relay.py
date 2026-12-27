"""The package supervisor's relays to the system (admin.md §1.2): a withdrawal acknowledged for a managed Provider
only when its answer says ``complete: true`` (provider.md §4.3, D3), and every lock change of the types relayed to
Root's ``approve`` with the lock's generation (registry.md §4.6a, D2). In one process: the Configurator's state and
the Admin User's ends are played by the test."""

from __future__ import annotations

from pathlib import Path

import pytest
from entelia_packages import Config, Supervisor
from entelia_packages.engine import ToolError


class Admin:
    """The Admin User: its ends, and an answer for each call through each end, in order."""

    def __init__(self, ends: list[str], answers: dict[str, list[dict]]) -> None:
        self.names, self.answers, self.calls = ends, answers, []

    def ends(self) -> dict:
        return dict.fromkeys(self.names, {})

    def call(self, to: str, req: dict, timeout: float = 60.0) -> dict:
        self.calls.append((to, req))
        return self.answers[to].pop(0)


def supervisor(tmp_path: Path, state: dict, admin: Admin) -> Supervisor:
    sup = Supervisor(Config(engine="http://engine.invalid", engine_admin_token="t", admin_token="a", home=tmp_path),
                     log=lambda line: None)
    sup.admin = admin  # type: ignore[assignment]
    sup.configurator = lambda: state  # type: ignore[method-assign]
    return sup


POLICY = {"version": 2, "withdrawn": ["acme.pdf"], "complete": 0, "acked": [],
          "log": [[1, "withdraw", ["acme.pdf"]], [2, "allow", []]]}
A, B, C = "bootstrap:run:admin:a", "bootstrap:run:admin:b", "bootstrap:run:admin:c"


def test_a_provider_is_acknowledged_only_when_its_whole_tree_applied_the_version(tmp_path):
    """``a`` applies both versions wholly; ``b`` applies them but a Provider below it does not (``complete: false``);
    ``c`` is already at the version, and its ``policy`` says its tree applied it wholly. Only ``a`` and ``c`` are
    acknowledged; ``b`` is reported with what was not applied."""
    lacking = [{"path": [0], "version": 1, "reason": "version_gap"}]
    admin = Admin([A, B, C, "bootstrap:run:admin:x:peer"], {
        A: [{"ok": {"version": 0, "withdrawn": [], "complete": 0, "subs": []}},
            {"ok": {"version": 1, "withdrawn": ["acme.pdf"], "complete": True}},
            {"ok": {"version": 2, "withdrawn": [], "complete": True}}],
        B: [{"ok": {"version": 1, "withdrawn": ["acme.pdf"], "complete": 1, "subs": []}},
            {"ok": {"version": 2, "withdrawn": [], "complete": False, "not_applied": lacking}}],
        C: [{"ok": {"version": 2, "withdrawn": [], "complete": 2, "subs": []}}],
        "bootstrap:lookup": [{"ok": {}}]})
    got = supervisor(tmp_path, {"policy": POLICY, "lock": {}, "generation": 4}, admin).sync_policy()
    assert got == {"policy": 2, "acknowledged": ["a", "c"], "incomplete": {"b": lacking}}
    assert admin.calls[-1] == ("bootstrap:lookup", {"op": "acknowledged", "version": 2, "providers": ["a", "c"]})
    assert ("bootstrap:run:admin:b", {"op": "allow", "types": [], "version": 2}) in admin.calls
    assert not any(to.endswith(":peer") for to, _ in admin.calls)


def test_a_provider_already_at_the_version_but_not_complete_below_is_not_acknowledged(tmp_path):
    """No change is sent to a Provider at the version; its ``policy`` ``complete`` below the version keeps it out."""
    admin = Admin([C], {C: [{"ok": {"version": 2, "withdrawn": [], "complete": 1, "subs": []}}], "bootstrap:lookup": [{"ok": {}}]})
    got = supervisor(tmp_path, {"policy": POLICY, "lock": {}, "generation": 4}, admin).sync_policy()
    assert got == {"policy": 2, "acknowledged": [], "incomplete": {"c": []}}
    assert [req["op"] for _, req in admin.calls] == ["policy", "acknowledged"]


LOCK = {"acme/pdf": {"version": "2", "digest": "d2", "types": {"acme.pdf": {}, "acme.ocr": {}}},
        "entelia/core": {"version": "1", "digest": "d1", "types": ["std.registry", "std.provider"]}}


def test_the_lock_types_are_relayed_to_roots_approve_with_the_generation(tmp_path):
    """Through Root's admin end (the run's ``ep``, kept as ``run_key``): every type the lock hosts, as version
    ``generation``."""
    admin = Admin([], {"bootstrap:run": [{"ok": {"at": 7}}]})
    got = supervisor(tmp_path, {"policy": POLICY, "lock": LOCK, "generation": 7}, admin).approve()
    types = ["acme.ocr", "acme.pdf", "std.provider", "std.registry"]
    assert admin.calls == [("bootstrap:run", {"op": "approve", "types": types, "at": 7})]
    assert got == {"types": types, "at": 7}


def test_nothing_is_relayed_at_generation_zero_and_a_refusal_is_an_error(tmp_path):
    """At generation 0 Root holds the lock's types from its creation; a refused ``approve`` stops the tool."""
    admin = Admin([], {})
    assert supervisor(tmp_path, {"policy": POLICY, "lock": LOCK, "generation": 0}, admin).approve() is None
    assert admin.calls == []
    admin = Admin([], {"bootstrap:run": [{"refused": "not_permitted"}]})
    with pytest.raises(ToolError, match="approve"):
        supervisor(tmp_path, {"policy": POLICY, "lock": LOCK, "generation": 3}, admin).approve()


def test_a_switch_relays_the_new_lock_to_root_once_it_has_ended(tmp_path):
    """A switch driven to ``active`` changes the lock's types: Root's ``approve`` follows, at the new generation."""
    state = {"policy": {**POLICY, "complete": 2}, "lock": {"acme/pdf": {**LOCK["acme/pdf"], "switch": {
        "id": 3, "phase": "activating", "to": {"version": "2", "digest": "d2", "types": {"acme.pdf": {}}}}}}, "generation": 9}
    admin = Admin([], {"bootstrap:run": [{"ok": {"at": 10}}]})
    sup = supervisor(tmp_path, state, admin)

    def drive(package: str, sid: int) -> dict:
        state["lock"]["acme/pdf"] = {"version": "2", "digest": "d2", "types": {"acme.pdf": {}}}
        state["generation"] = 10
        return {"package": package, "switch": sid, "phase": "active", "version": "2"}
    sup.drive = drive  # type: ignore[method-assign]
    got = sup.switch("acme/pdf")
    assert got["approved"] == {"types": ["acme.pdf"], "at": 10}
    assert admin.calls == [("bootstrap:run", {"op": "approve", "types": ["acme.pdf"], "at": 10})]


# ---- admin.md A.9 change 4: the operator's tool forgets what it has read ------------------------------------------


def admin_over_http(*earlier: dict, **state):
    """A real Admin User (beside a Root registry) in one process, behind the two External API routes the tool uses."""
    import base64
    import json

    import httpx
    from entelia.testing.system import System
    from entelia_core.admin import AdminState, AdminUser as AdminProgram
    from entelia_core.registry import Registry, RegistryState
    from entelia_packages.engine import AdminUser

    s = System([AdminProgram, Registry])
    root = s.channel()
    s.add("admin", AdminProgram, AdminState(ends={"root": root[0]}, **state), [root[0]])
    s.add("root", Registry, RegistryState(admins={root[1]}), [root[1]])
    s.orders = []
    for body in earlier:                    # orders by another tool, or an earlier run, answered before
        s.input("admin", json.dumps(body).encode())
    s.run()

    def route(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = base64.b64decode(json.loads(request.content)["input"])
            s.orders.append(json.loads(body))
            s.input("admin", body)
            return httpx.Response(200, json={})
        s.run()
        return httpx.Response(200, json={"data": s.executors["admin"].data.to_json(), "journal_length": len(s.journal),
                                         "generation": 1})

    tool = AdminUser("http://engine.invalid", "a")
    tool.http = httpx.Client(base_url="http://engine.invalid", transport=httpx.MockTransport(route))
    return s, tool


def test_three_hundred_successive_calls_never_meet_no_room():
    """Each answer read is forgotten (with the note of the previous ``forget``): the 256 keys are never used up."""
    s, tool = admin_over_http()
    for _ in range(300):
        assert tool.call("root", {"op": "list"}, timeout=5) == {"ok": {"entries": []}}
    s.run()
    x = s.state("admin")
    assert len(x.results) <= 1 and len(x.notes) <= 1 and x.refused == 0


def test_a_no_room_note_is_returned_at_once():
    import time

    from entelia_core.admin import Limits

    s, tool = admin_over_http({"op": "call", "key": "other:a", "to": "root", "req": {"op": "list"}}, limits=Limits(keys=1))
    t0 = time.monotonic()
    assert tool.call("root", {"op": "list"}, timeout=30) == {"refused": "no_room"}
    assert time.monotonic() - t0 < 5


def test_results_an_earlier_run_gave_up_on_are_read_and_forgotten_on_start():
    s, tool = admin_over_http({"op": "call", "key": "packages:list:aa", "to": "root", "req": {"op": "list"}},
                              {"op": "call", "key": "other:b", "to": "root", "req": {"op": "list"}})
    assert "ok" in tool.call("root", {"op": "list"}, timeout=5)
    s.run()
    assert tool.late == {"packages:list:aa": {"ok": {"entries": []}}}
    assert set(s.state("admin").results) == {"other:b"}, "another tool's result is left alone"
