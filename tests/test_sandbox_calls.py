"""The Sandbox (SEL12): bound once, each run attached for itself, its runtime's history, and its own ending. The
Workspace behind it is the real one; the runtime is the test's."""

from __future__ import annotations

from typing import Any

import entelia_sandbox
import pytest
from entelia.testing.system import Crash
from entelia_sandbox import Runtime, Sandbox, SandboxState
from entelia_sandbox.attachment import NotAttachable
from entelia_std import process
from entelia_std import protocol as P
from entelia_workspace import Scope, Workspace, WorkspaceState
from inprocess import Bench, judged


class Host:
    """A host's runtimes: what exists there, and what ran."""

    def __init__(self) -> None:
        self.there: set[str] = set()
        self.ran: list = []
        self.refuses = False
        self.synced: Any = True

    def ensure(self, rid, attached):
        if self.refuses:
            raise NotAttachable("no such storage here")
        made = rid not in self.there
        self.there.add(rid)
        return made

    def exec(self, rid, argv, rel, attached, tag=None):
        self.ran.append((argv[0], rel, attached["prefix"]))
        return {"exit": 0, "stdout": "", "stderr": "", "synced": self.synced}

    def dispose(self, rid):
        self.there.discard(rid)
        return True


@pytest.fixture
def host(monkeypatch, effect_ledger) -> Host:
    h = Host()
    monkeypatch.setattr(entelia_sandbox, "resolve", lambda driver: h)
    return h


def sandbox(spawn: bool = False, **state) -> Bench:
    """Its provisioner is ``a``, which binds it; ``w`` is the Workspace's end for it."""
    b = Bench(Sandbox, lambda own: SandboxState(spawn=own.p if spawn else None, **state), "abp", others=(Workspace,))
    mine, theirs = b.s.channel()
    b.s.add("ws", Workspace, WorkspaceState(resource="r", scopes=[Scope(theirs, "/users/alice", "rw")]), [theirs])
    b.me.endpoints.add(mine)
    b.ws = mine
    return b


def bind(b: Bench, key: int = 1) -> dict:
    b.send("a", (key, {"op": "bind", "ws": P.ref(b.ws)}))
    b.me.give(b.ws, via=b.out["a"])
    return b.ask("a")[key]


def run(*argv, **more) -> dict:
    return {"op": "run", "argv": list(argv or ("true",)), **more}


def test_bound_once_and_unbound_refuses_to_run(host):
    b = sandbox()
    assert b.ask("a", (0, run())) == {0: P.refused("unbound")}
    assert bind(b) == P.ok() and b.state.ws == b.ws
    b.ws, _ = b.s.channel()
    b.me.endpoints.add(b.ws)
    assert bind(b, 2) == P.refused("not_bindable") and b.state.ws != b.ws
    assert b.ask("a", (3, {"op": "bind", "ws": P.ref(b.ws)}), (4, {"op": "bind"})) == {k: P.refused("not_bindable") for k in (3, 4)}


def test_a_run_is_attached_for_itself_and_stays_within_the_bound_scope(host):
    b = sandbox()
    bind(b)
    outs = b.ask("a", (2, run("x")), (3, run("y", dir="/users/alice/d")), (4, run("z", dir="/users/bob")),
                 (5, run("z", dir="/users/alice/../bob")), (6, run("e", dir="")), (7, run("n", dir=3)), (8, {"op": "run", "argv": []}))
    assert all("ok" in outs[k] for k in (2, 3, 6))  # models fill optional fields with "": no directory given
    assert outs[4] == outs[5] == P.refused("out_of_scope: dir must be within /users/alice")
    assert outs[7] == outs[8] == P.refused("bad_request")
    assert sorted(host.ran) == [("e", "", "/users/alice"), ("x", "", "/users/alice"), ("y", "d", "/users/alice")]
    assert len([m for m in b.s.sent(P.Call) if m.req["op"] == "attach"]) == 5 and b.state.attaching == []
    judged(b.s)


@pytest.mark.parametrize("first, second", [(1, 2), (2, 1)])
def test_a_run_read_together_with_the_bind_it_needs_is_attached_or_refused(host, first, second):
    """A channel has no order: the run may be read before the ``bind``. Either way nothing behind it waits for ever."""
    b = sandbox()
    b.send("a", (first, {"op": "bind", "ws": P.ref(b.ws)}), (second, run("x")))
    b.me.give(b.ws, via=b.out["a"])
    out = b.ask("a")
    assert out[first] == P.ok() and b.state.attaching == [] and b.state.work == []
    assert out[second] == P.refused("unbound") if not host.ran else "ok" in out[second]
    assert "ok" in b.ask("a", (3, run("y")))[3]
    judged(b.s)


def test_only_the_host_a_command_ran_on_can_tell_that_it_is_gone(monkeypatch):
    class Driver:
        def ended(self, rid, call_id): return True
        def unwritten(self, rid): return False
    monkeypatch.setattr(entelia_sandbox, "resolve", lambda driver: Driver())
    s = SandboxState(runtime=Runtime("sbx-1"))
    row = lambda *hosts: {"call_id": "c", "attempts": [{"owner": {"host": h}} for h in hosts]}  # noqa: E731
    here = process.host_id()
    assert Sandbox().gone(s, row(here)) is True and Sandbox().gone(s, row(here, "another")) is None


def test_the_same_run_read_again_is_answered_from_the_record(host):
    b = sandbox()
    bind(b)
    first = b.ask("a", (2, run()))
    assert b.ask("a", (2, run())) == first and len(host.ran) == 1
    assert len([m for m in b.s.sent(P.Call) if m.req["op"] == "attach"]) == 1
    judged(b.s)


def test_a_run_that_cannot_tell_whether_its_files_were_written_is_uncertain(host):
    b = sandbox()
    bind(b)
    host.synced = None
    [out] = b.ask("a", (2, run())).values()
    assert P.uncertain_call(out)


def test_the_runtime_is_named_at_bind_and_disposal_stops_runs(host):
    """sandbox-runtime-lifecycle.md: its identity is committed before anything outside is done."""
    b = sandbox(driver="process")
    bind(b)
    rid = b.state.runtime.id
    assert b.state.runtime == Runtime(rid) and rid.startswith("sbx-") and not host.there
    again = sandbox(driver="process")
    bind(again)
    assert again.state.runtime.id == rid  # computed again: the same
    [out] = b.ask("a", (2, {"op": "status"})).values()
    assert out["ok"]["runtime"]["id"] == rid and out["ok"]["runtime"]["status"] == "bound" and out["ok"]["running"] == []
    b.ask("a", (3, run()))
    assert b.ask("a", (4, {"op": "dispose"}))[4] == P.ok({"disposed": True}) and not host.there
    assert b.ask("a", (5, run())) == {5: P.refused("disposed")}


def test_the_history_of_its_runtime_is_in_the_commit_of_the_run_that_found_it(host):
    b = sandbox()
    bind(b)
    assert b.ask("a", (2, run()))[2]["ok"]["runtime"] == "created" and b.state.runtime.provisioned
    assert b.ask("a", (3, run()))[3]["ok"]["runtime"] == "reused" and b.state.runtime.lost == 0
    host.there.clear()  # the host restarted
    assert b.ask("b", (2, run()))[2]["ok"]["runtime"] == "recreated"
    assert b.state.runtime.lost == 1 and (b.state.runtime.last_lost.via, b.state.runtime.last_lost.key) == (b.own["b"], 2)
    b.send("b", P.Release(3))
    b.s.run()
    assert b.state.runtime.lost == 1  # it outlives the record's entry
    b.ask("a", (4, run()))
    assert b.state.runtime.lost == 1


def test_a_storage_this_host_cannot_attach_is_refused_before_anything_ran(host):
    b = sandbox()
    bind(b)
    host.refuses = True
    assert b.ask("a", (2, run())) == {2: P.refused("not_attachable")} and host.ran == []


def test_a_driver_this_worker_does_not_have_is_never_answered_nor_intended(effect_ledger):
    b = sandbox(driver="nfs-vm")
    bind(b)
    b.send("a", (2, run()))
    with pytest.raises(entelia_sandbox.Unresolvable):
        b.s.run()
    assert b.kept() == [(1, "done")] and not [m for m in b.s.sent(P.Call) if m.req["op"] == "attach"]


@pytest.mark.parametrize("at", range(8))
def test_it_ends_once_nobody_can_reach_it_also_if_a_worker_dies_on_the_way(host, at):
    b = sandbox(spawn=True)
    bind(b)
    b.ask("a", (2, run()))
    b.ask("a", (3, {"op": "dispose"}))
    b.s.crash_at = at and len(b.s.journal) + at or None
    for who in "ab":
        try:
            b.give_back(who)
        except Crash:
            pass
    b.s.crash_at = None
    b.s.run()
    assert b.s.named("std.sandbox") == [] and {b.out["p"], b.out["p"].dual} <= b.me.endpoints
    assert b.s.named("std.workspace") == ["ws"]
    judged(b.s)


def test_an_unknown_effect_holds_its_end(host):
    b = sandbox(spawn=True)
    bind(b)
    host.synced = None
    b.ask("a", (2, run()))
    b.ask("a", (3, {"op": "dispose"}))
    b.give_back("a")
    b.give_back("b")
    assert b.s.named("std.sandbox") == ["it"] and (2, "uncertain") in b.kept()
