"""SEL's reference Sandbox against sandbox.md Part II, in one process without a server: the handler rows (H1–H15), the
state function ``serve`` per guard, the runtime's transitions (§5.2), the settlement operations (§5.3), clean-up
(§7), and recovery with the Worker lost after each commit. The issuer of attachments is a second one written from
attachment.md alone (``fixtures.issuer``); the runtime backend is the test's (``Host``), so every outcome of it can
be provoked."""

from __future__ import annotations

from typing import Any

import entelia_sandbox
import pytest
from entelia import codec
from entelia.testing.system import Crash
from entelia_sandbox import Policy, Sandbox, SandboxState
from entelia_sandbox.attachment import NotAttachable
from entelia_sandbox.backend import Gone, UnknownRun, Unsupported
from entelia_sandbox.runtimes import BwrapRuntime
from entelia_std import runtime
from entelia_std import protocol as P
from entelia_std.tool import Unknown
from fixtures.issuer import Grant, Issuer, IssuerState
from inprocess import Bench, judged, steps, taken_within_a_tick

OUT = {"text": "", "cut": False, "bytes": 0}
CHANGES = {"written": [], "deleted": [], "not_deleted": [], "conflicts": [], "pulled": [], "complete": True}


class Host:
    """A runtime backend of version 2 whose every answer the test chooses: what exists, what ran, what fails."""

    def __init__(self) -> None:
        self.abilities = BwrapRuntime.describe()
        self.there: dict[str, str] = {}             # creation ID -> this creation's mark
        self.made = 0
        self.ran: list = []
        self.runs: dict[str, str] = {}
        self.fails: dict[str, BaseException] = {}   # by operation, until removed
        self.not_here = False
        self.disposed: list = []
        self.cancelled: list = []
        self.suspended = 0

    def describe(self) -> dict:
        return self.abilities

    def installed(self) -> None:
        if self.not_here:
            raise runtime.NotHere("not on this Worker")

    def _fail(self, op: str) -> None:
        if op in self.fails:
            raise self.fails[op]

    def _check(self, bid: str) -> None:
        cid, _, mark = bid.partition(".")
        if self.there.get(cid) != mark:
            raise Gone(bid)

    def lookup(self, cid):
        self._fail("lookup")
        return f"{cid}.{self.there[cid]}" if cid in self.there else None

    def ensure(self, cid, generation, attachment, policy, create):
        self._fail("ensure")
        if cid in self.there:
            return {"backend_id": f"{cid}.{self.there[cid]}", "found": "reused"}
        if not create:
            return None
        self.made += 1
        self.there[cid] = f"m{self.made}"
        return {"backend_id": f"{cid}.m{self.made}", "found": "created"}

    def exec(self, bid, argv, rel, env, timeout_s, attachment, policy, tag=None):
        self._check(bid)
        self._fail("exec")
        self.ran.append((argv[0], rel, attachment and attachment["scope"]["prefix"], timeout_s, dict(env)))
        rw = attachment is not None and attachment["scope"]["mode"] == "rw"
        return {"exit": 0, "timed_out": False, "stdout": OUT, "stderr": OUT, "changes": CHANGES if rw else None}

    def launch(self, bid, run, argv, rel, env, timeout_s, attachment, policy):
        self._check(bid)
        self.ran.append((argv[0], rel, attachment and attachment["scope"]["prefix"], timeout_s, dict(env)))
        self.runs[run] = "running"
        return True

    def poll(self, bid, run, attachment, policy, tag=None):
        self._check(bid)
        self._fail("poll")
        if run not in self.runs:
            raise UnknownRun(run)
        if self.runs[run] == "running":
            return {"status": "running"}
        rw = attachment is not None and attachment["scope"]["mode"] == "rw"
        return {"status": self.runs[run], "exit": 0, "timed_out": False, "stdout": OUT, "stderr": OUT,
                "changes": CHANGES if rw else None}

    def alive(self, bid, run):
        return self.runs.get(run) == "running"

    def cancel(self, bid, run):
        self._fail("cancel")
        self.cancelled.append(run)
        if self.runs.get(run) == "running":
            self.runs[run] = "cancelled"
            return True
        return False

    def run_ended(self, bid, run):
        return self.runs.get(run) != "running"

    def suspend(self, bid):
        if not self.abilities["suspend"]:
            raise Unsupported("no")
        self._check(bid)
        self.suspended += 1

    def dispose(self, cid):
        self._fail("dispose")
        cid = cid.partition(".")[0]
        self.disposed.append(cid)
        for r, st in self.runs.items():
            if st == "running":
                self.runs[r] = "cancelled"
        return self.there.pop(cid, None) is not None

    def unwritten(self, bid, attachment):
        return False


@pytest.fixture
def host(monkeypatch, effect_ledger) -> Host:
    h = Host()
    monkeypatch.setattr(entelia_sandbox, "resolve", lambda driver: h)
    return h


def sandbox(mode: str = "rw", spawn: bool = False, scope: tuple = ("/users/alice", "rw"), **state: Any) -> Bench:
    """``a`` holds the management end (the handover end), ``b`` an end with no role, ``p`` its spawn channel; ``b.ws``
    is the test's end of a channel to the issuer, scoped ``scope``."""
    b = Bench(Sandbox, lambda own: SandboxState(mode=mode, connection=None if mode == "standalone" else "copy",
                                                handover=own.a, spawn=own.p if spawn else None, **state),
              "abp", others=(Issuer,))
    mine, theirs = b.s.channel()
    b.s.add("ws", Issuer, IssuerState(scopes=[Grant(theirs, *scope)] if scope else []), [theirs])
    b.me.endpoints.add(mine)
    b.ws = mine
    return b


def bind(b: Bench, key: int = 1, who: Any = "a", end: Any = None) -> dict:
    end = end or b.ws
    b.send(who, (key, {"op": "bind", "ws": P.ref(end)}))
    b.me.give(end, via=b.out[who] if isinstance(who, str) else who)
    return b.ask(who)[key]


def narrow(b: Bench, key: int = 90):
    out = b.ask("a", (key, {"op": "narrow"}))[key]
    return P.ep(out["ok"]["ep"])


def run(*argv: str, **more: Any) -> dict:
    return {"op": "run", "argv": list(argv or ("true",)), **more}


def start(*argv: str, **more: Any) -> dict:
    return {"op": "start", "argv": list(argv or ("sleep",)), **more}


def attaches(b: Bench) -> int:
    return len([m for m in b.s.sent(P.Call) if m.req["op"] == "attach"])


# ---- H1–H6: roles and forms ----------------------------------------------------------------------------------------


def test_the_handover_end_manages_a_narrowed_end_executes_and_any_other_end_has_no_role(host):
    b = sandbox(mode="standalone")
    assert b.ask("b", (1, run()), (2, {"op": "describe"}), (3, {"op": "status"})) == {k: P.refused("no_scope") for k in (1, 2, 3)}
    e = narrow(b)
    assert b.state.ends == {next(iter(b.state.ends)): "execute"} and e in b.me.endpoints
    outs = b.ask(e, (1, {"op": "narrow"}), (2, {"op": "suspend"}), (3, {"op": "dispose"}),
                 (4, {"op": "bind", "ws": P.ref(b.ws)}), (5, run("x")), (6, {"op": "describe"}))
    assert all(outs[k] == P.refused("not_permitted") for k in (1, 2, 3, 4))
    assert "ok" in outs[5] and "ok" in outs[6] and host.ran[0][0] == "x"
    assert host.disposed == [] and b.state.runtime.status == "ready"
    judged(b.s)


def test_a_run_id_is_a_name_not_a_right(host):
    b = sandbox(mode="standalone")
    e1, e2 = narrow(b, 90), narrow(b, 91)
    [started] = b.ask(e1, (1, start())).values()
    rid = started["ok"]["run"]
    assert b.ask(e2, (1, {"op": "poll", "run": rid}), (2, {"op": "cancel", "run": rid})) == \
        {1: P.refused("unknown_run"), 2: P.refused("unknown_run")}
    assert b.ask(e2, (3, {"op": "poll", "run": "run-0000000000000000"}))[3] == P.refused("unknown_run")
    assert b.ask(e1, (2, {"op": "poll", "run": rid}))[2] == P.ok({"status": "running"})
    mine = b.ask(e2, (4, {"op": "status"}))[4]["ok"]
    assert mine["commands"] == [] and b.ask(e1, (3, {"op": "status"}))[3]["ok"]["commands"] == [{"run": rid, "status": "running"}]
    assert b.ask("a", (1, {"op": "status"}))[1]["ok"]["commands"] == [{"run": rid, "status": "running"}]
    assert b.ask("a", (2, {"op": "cancel", "run": rid}))[2] == P.ok({"cancelled": True})  # the management end may
    judged(b.s)


@pytest.mark.parametrize("req, why", [
    ({"op": "run", "argv": []}, "bad_request: argv"),
    ({"op": "run", "argv": ["x", 3]}, "bad_request: argv"),
    ({"op": "run"}, "bad_request: argv"),
    (run(cwd=3), "bad_request: cwd"),
    (run(cwd="/abs"), "bad_request: cwd"),         # standalone: relative to the runtime
    (run(cwd="a/../.."), "bad_request: cwd"),
    (run(timeout_s=0), "bad_request: timeout_s"),
    (run(timeout_s="9"), "bad_request: timeout_s"),
    (run(timeout_s=31), "limit: timeout_s max 30"),
    (start(timeout_s=3601), "limit: timeout_s max 3600"),
    (run(env={"ENTELIA_CALL": "x"}), "bad_request: env"),
    (run(env={"1A": "x"}), "bad_request: env"),
    (run(env={"A": 1}), "bad_request: env"),
    (run(env={"A": "x" * 5000}), "limit: env max 4096"),
    (run(dir="/users/alice"), "bad_request: dir"),  # ``dir`` is now ``cwd``
    ({"op": "poll", "run": "x"}, "bad_request: run"),
    ({"op": "cancel"}, "bad_request: run"),
])
def test_a_request_of_the_wrong_form_is_refused_and_nothing_runs(host, req, why):
    b = sandbox(mode="standalone")
    b.ask("a", (0, {"op": "status"}))                 # C0 has fixed the policy in force
    assert b.ask("a", (1, req))[1] == P.refused(why)
    assert host.ran == [] and b.state.record[-1].job.key == 0
    judged(b.s)


def test_a_standalone_command_states_its_own_directory_timeout_and_environment(host):
    b = sandbox(mode="standalone")
    out = b.ask("a", (1, run("make", cwd="src/", timeout_s=5, env={"A": "1"})), (2, run("ls", cwd="")))
    assert out[1]["ok"] == {"exit": 0, "timed_out": False, "stdout": OUT, "stderr": OUT, "changes": None,
                            "runtime": {"generation": 0, "found": "created"}}
    assert out[2]["ok"]["runtime"] == {"generation": 0, "found": "reused"}
    assert host.ran == [("make", "src", None, 5, {"A": "1"}), ("ls", "", None, 30, {})] and attaches(b) == 0
    judged(b.s)


# ---- H4, H5, H10, H11: bind ----------------------------------------------------------------------------------------


def test_bind_only_through_the_management_end_and_once(host):
    b = sandbox()
    assert b.ask("a", (0, run())) == {0: P.refused("unbound")}
    e = narrow(b)
    other, _ = b.s.channel()                          # an end of nobody's: the bind refused before any attach
    b.me.endpoints.add(other)
    assert bind(b, 1, who=e, end=other) == P.refused("not_permitted") and other in b.me.endpoints  # back to its sender
    assert bind(b, 2) == P.ok({}) and b.state.ws == b.ws and b.state.binding is None
    again, _ = b.s.channel()
    b.me.endpoints.add(again)
    assert bind(b, 3, end=again) == P.refused("not_bindable") and again in b.me.endpoints
    assert b.ask("a", (4, {"op": "bind", "ws": P.ref(again)}))[4] == P.refused("not_bindable")  # not transferred
    assert b.ask("a", (5, run()))[5]["ok"]["runtime"]["found"] == "created" and attaches(b) == 2
    judged(b.s)


def test_a_standalone_sandbox_is_never_bound(host):
    b = sandbox(mode="standalone")
    assert bind(b) == P.refused("standalone") and b.ws in b.me.endpoints and b.state.ws is None
    judged(b.s)


@pytest.mark.parametrize("scope, lie, why", [
    (None, {}, "no_scope"),                            # an end without a scope
    (("/users/alice", "r"), {}, "beyond_scope"),       # rw asked through an r end
    (("/users/alice", "rw"), {"kind": "memory/v1"}, "kind"),
    (("/users/alice", "rw"), {"scope": {"prefix": "/users/alice", "mode": "r"}}, "mode"),
    (("/users/alice", "rw"), {"connection": "direct"}, "connection"),
])
def test_a_refused_bind_gives_the_workspace_end_back_to_its_requester(host, scope, lie, why):
    b = sandbox(scope=scope)
    st = b.s.state("ws")
    st.lie = lie
    b.s.executors["ws"].data = codec.typed(Issuer.type, st.to_value())
    b.send("a", (1, {"op": "bind", "ws": P.ref(b.ws)}), (2, run()))   # a run read with it: unbound until answered
    b.me.give(b.ws, via=b.out["a"])
    assert b.ask("a") == {1: P.refused(f"not_attachable: {why}"), 2: P.refused("unbound")}
    assert b.ws in b.me.endpoints and b.state.binding is None and b.state.ws is None and b.state.returns == []
    judged(b.s)


def issuer(b: Bench, **change: Any) -> None:
    st = b.s.state("ws")
    for k, v in change.items():
        setattr(st, k, v)
    b.s.executors["ws"].data = codec.typed(Issuer.type, st.to_value())


def test_a_refused_bind_whose_requester_is_gone_gives_the_end_back_to_the_workspace(host):
    b = sandbox(scope=None)
    issuer(b, hold=True)
    b.send("a", (1, {"op": "bind", "ws": P.ref(b.ws)}))
    b.me.give(b.ws, via=b.out["a"])
    b.s.run()
    b.me.give(b.out["a"], via=b.out["a"])             # the requester gives its end back before the answer
    b.s.run()
    issuer(b, hold=False)
    b.s.run()
    # over itself, to the Workspace, which then holds both ends and closes the channel
    assert all(b.ws not in e.endpoints and b.ws.dual not in e.endpoints for e in b.s.executors.values())
    assert b.ws not in b.me.endpoints and b.state.binding is None and b.state.returns == []
    judged(b.s)


def test_a_bind_whose_workspace_channel_came_back_unanswered_is_refused(host):
    b = sandbox()
    st = b.s.state("ws")
    st.silent = True
    b.s.executors["ws"].data = codec.typed(Issuer.type, st.to_value())
    b.send("a", (1, {"op": "bind", "ws": P.ref(b.ws)}))
    b.me.give(b.ws, via=b.out["a"])
    b.s.run()
    assert b.state.binding == b.ws and len(b.state.attaching) == 1
    theirs = b.ws.dual
    b.s.executors["ws"].endpoints.discard(theirs)     # the issuer gives its end back
    b.s.executors["it"].endpoints.add(theirs)
    assert b.ask("a") == {1: P.refused("not_attachable: closed")}
    # SEL-4: the attach stays outstanding, as no reply was read; the bind is answered, and never binds
    assert b.state.binding is None and b.state.ws is None and [a.refused for a in b.state.attaching] == [True]
    assert list(b.state.calls) == [b.state.attaching[0].asked] and b.ws in b.s.executors["it"].endpoints
    assert bind(b, 2, end=b.ws) == P.refused("not_bindable")   # its end is the Sandbox's already: not transferred
    judged(b.s)


# ---- H1, H2, H10, H11: attachments for commands ---------------------------------------------------------------------


def test_each_attached_command_is_attached_for_itself_and_stays_within_the_scope(host):
    b = sandbox()
    bind(b)
    outs = b.ask("a", (2, run("x")), (3, run("y", cwd="/users/alice/d")), (4, run("z", cwd="/users/bob")),
                 (5, run("z", cwd="/users/alice/../bob")), (6, run("e", cwd="")), (7, run("r", cwd="rel")))
    assert all("ok" in outs[k] for k in (2, 3, 6))
    assert outs[4] == outs[5] == outs[7] == P.refused("out_of_scope: cwd must be within /users/alice")
    assert sorted(h[:3] for h in host.ran) == [("e", "", "/users/alice"), ("x", "", "/users/alice"), ("y", "d", "/users/alice")]
    assert outs[2]["ok"]["changes"] == CHANGES and attaches(b) == 7 and b.state.attaching == []
    kept = next(k for k in b.state.record if k.job.key == 2)
    assert kept.given["attachment"]["kind"] == "filesystem/v1"   # committed with its intent
    judged(b.s)


def test_an_attachment_that_does_not_fit_refuses_the_command_and_a_refused_attach_is_attach_failed(host):
    b = sandbox()
    bind(b)
    st = b.s.state("ws")
    st.lie = {"kind": "memory/v1"}
    b.s.executors["ws"].data = codec.typed(Issuer.type, st.to_value())
    assert b.ask("a", (2, run())) == {2: P.refused("not_attachable: kind")}
    st.lie, st.scopes = {}, []
    b.s.executors["ws"].data = codec.typed(Issuer.type, st.to_value())
    assert b.ask("a", (3, run())) == {3: P.refused("attach_failed")} and host.ran == []
    judged(b.s)


def test_a_read_only_sandbox_reports_no_changes(host):
    b = sandbox(mode="r", scope=("/users/alice", "r"))
    bind(b)
    assert b.ask("a", (2, run()))[2]["ok"]["changes"] is None and host.ran[0][2] == "/users/alice"
    judged(b.s)


def test_poll_attaches_only_to_write_back_and_cancel_never(host):
    b = sandbox()
    bind(b)
    rid = b.ask("a", (2, start()))[2]["ok"]["run"]
    before = attaches(b)
    st = b.s.state("ws")
    st.silent = True                                  # the Workspace no longer answers
    b.s.executors["ws"].data = codec.typed(Issuer.type, st.to_value())
    assert b.ask("a", (3, {"op": "cancel", "run": rid}))[3] == P.ok({"cancelled": True}) and attaches(b) == before
    b.send("a", (4, {"op": "poll", "run": rid}))
    b.s.run()
    assert attaches(b) == before + 1 and len(b.state.attaching) == 1  # waits for its attachment


def test_a_read_only_poll_attaches_nothing(host):
    s2 = sandbox(mode="r", scope=("/users/alice", "r"))
    bind(s2)
    started = s2.ask("a", (2, start()))[2]
    assert "ok" in started, started
    rid = started["ok"]["run"]
    host.runs[rid] = "exited"
    n = attaches(s2)
    assert s2.ask("a", (3, {"op": "poll", "run": rid}))[3]["ok"]["status"] == "exited" and attaches(s2) == n


# ---- H7, H8, H12–H15 -----------------------------------------------------------------------------------------------


def test_notices_and_stray_replies_are_read_and_counted_never_answered(host):
    b = sandbox(mode="standalone")
    b.send("a", P.Stop(), P.Reply(77, {"op": "attach"}, P.ok({})), P.Release(-1))
    b.s.run()
    assert b.state.strays == 3 and b.me.read(P.Reply, b.out["a"]) == [] and b.s.named("std.sandbox") == ["it"]
    judged(b.s, played=(" u:",))


def test_a_repeat_is_answered_from_the_record_and_runs_once(host):
    b = sandbox()
    bind(b)
    first = b.ask("a", (2, run()))
    assert b.ask("a", (2, run())) == first and len(host.ran) == 1 and attaches(b) == 2
    assert b.ask("a", (2, run("other")))[2] == P.refused("conflict")
    judged(b.s, played=(" u:",))


# ---- the policy: C0, NotHere, unsupported_policy --------------------------------------------------------------------


def test_a_policy_the_driver_can_never_enforce_refuses_all_but_describe_status_and_dispose(host):
    b = sandbox(mode="standalone", policy=Policy(isolation="container"))
    outs = b.ask("a", (1, run()), (2, {"op": "narrow"}), (3, {"op": "suspend"}), (4, {"op": "describe"}),
                 (5, {"op": "status"}), (6, {"op": "dispose"}))
    assert all(outs[k] == P.refused("unsupported_policy: isolation") for k in (1, 2, 3))
    assert all("ok" in outs[k] for k in (4, 5, 6)) and host.ran == [] and b.state.setup == "isolation"
    for field, value in (("memory_mb", 64), ("network", "open"), ("lifetime_s", 60)):
        c = sandbox(mode="standalone", policy=Policy(**{field: value}))
        assert c.ask("a", (1, run()))[1] == P.refused(f"unsupported_policy: {field}")
    host.abilities = {**host.abilities, "enforces": [*host.abilities["enforces"], "memory_mb"]}
    c = sandbox(mode="standalone", policy=Policy(memory_mb=64))
    assert "ok" in c.ask("a", (1, run()))[1]


def test_a_worker_that_cannot_enforce_the_policy_commits_nothing_and_another_serves(host):
    b = sandbox(mode="standalone")
    host.not_here = True
    b.send("a", (1, run()))
    with pytest.raises(runtime.NotHere):
        b.s.run()
    assert b.commits == [] and host.ran == []
    host.not_here = False                             # another Worker
    assert "ok" in b.ask("a")[1] and b.state.setup == "ok"


def test_the_policy_in_force_is_committed_and_described(host):
    b = sandbox(mode="standalone", policy=Policy(command_s=5, parallel=1))
    d = b.ask("a", (1, {"op": "describe"}))[1]["ok"]
    assert d["mode"] == "standalone" and d["connection"] is None and d["isolation"] == "namespaces"
    assert d["policy"]["command_s"] == 5 and d["policy"]["parallel"] == 1 and d["policy"]["background_s"] == 3600
    assert d["effects"]["class"] == "nonrepeatable" and d["effects"]["reconcile"] is False
    assert d["effects"]["fences"] == ["process_gone"] and "run" not in d["effects"]["repeat_safe"]
    assert {"run", "start", "poll", "cancel"} == {t["name"] for t in d["offer"]["tools"]}
    assert all(t["revision"] == d["ops"][t["operation"]]["revision"] for t in d["offer"]["tools"])
    assert b.ask("a", (2, run(timeout_s=6)))[2] == P.refused("limit: timeout_s max 5")
    assert "ok" in b.ask("a", (3, start()))[3] and b.ask("a", (4, start()))[4] == P.refused("too_many_runs: max 1")


# ---- the runtime (§5.2) --------------------------------------------------------------------------------------------


def test_a_lost_attached_runtime_is_made_again_from_the_workspace(host):
    b = sandbox()
    bind(b)
    assert b.ask("a", (2, run()))[2]["ok"]["runtime"] == {"generation": 0, "found": "created"}
    host.there.clear()                                # the host restarted
    assert b.ask("a", (3, run()))[3]["ok"]["runtime"] == {"generation": 1, "found": "recreated"}
    r = b.state.runtime
    assert (r.generation, r.lost, r.status, r.last_lost.key) == (1, 1, "ready", 3) and host.made == 2
    judged(b.s)


def test_a_lost_standalone_runtime_is_never_made_again(host):
    b = sandbox(mode="standalone")
    b.ask("a", (1, run()))
    host.there.clear()
    assert b.ask("a", (2, run()))[2] == P.refused("runtime_lost: generation 0")
    assert b.state.runtime.status == "lost" and host.made == 1
    assert b.ask("a", (3, run()), (4, start())) == {3: P.refused("runtime_lost: generation 0"), 4: P.refused("runtime_lost: generation 0")}
    assert b.ask("a", (5, {"op": "dispose"}))[5] == P.ok({"disposed": False}) and b.state.runtime.status == "disposed"
    judged(b.s)


def test_a_creation_with_no_clear_outcome_is_looked_up_and_never_made_twice(host):
    b = sandbox(mode="standalone")
    host.fails["ensure"] = Unknown("no answer")
    assert P.uncertain_call(b.ask("a", (1, run()))[1]) and b.state.runtime.status == "uncertain"
    del host.fails["ensure"]
    host.fails["lookup"] = OSError("cannot tell")
    assert b.ask("a", (2, run()))[2] == P.refused("runtime_unknown") and host.ran == []
    del host.fails["lookup"]                          # nothing was made: made now, generation 0
    assert b.ask("a", (3, run()))[3]["ok"]["runtime"] == {"generation": 0, "found": "created"} and host.made == 1


def test_an_uncertain_runtime_found_again_is_reused_and_one_lost_after_it_was_had_is_lost(host):
    b = sandbox(mode="standalone")
    b.ask("a", (1, run()))
    host.fails["exec"] = Unknown("lost")
    b.ask("a", (2, run()))
    del host.fails["exec"]
    b.state  # noqa: B018
    st = b.state
    st.runtime.status = "uncertain"                   # as a recovered intent leaves it
    b.s.executors["it"].data = codec.typed(Sandbox.type, st.to_value())
    assert b.ask("a", (3, run()))[3]["ok"]["runtime"] == {"generation": 0, "found": "reused"}
    st = b.state
    st.runtime.status = "uncertain"
    b.s.executors["it"].data = codec.typed(Sandbox.type, st.to_value())
    host.there.clear()
    assert b.ask("a", (4, run()))[4] == P.refused("runtime_lost: generation 0") and host.made == 1


def test_suspend_stops_the_runtime_and_the_next_command_resumes_it(host):
    host.abilities = {**host.abilities, "suspend": True}
    b = sandbox(mode="standalone")
    assert b.ask("a", (1, {"op": "suspend"}))[1] == P.ok({"status": "dormant"}) and host.suspended == 0  # none yet
    b.ask("a", (2, run()))
    rid = b.ask("a", (3, start()))[3]["ok"]["run"]
    assert b.ask("a", (4, {"op": "suspend"}))[4] == P.refused("busy: 1 runs")
    host.runs[rid] = "exited"
    b.ask("a", (5, {"op": "poll", "run": rid}))
    assert b.ask("a", (6, {"op": "suspend"}))[6] == P.ok({"status": "dormant"}) and b.state.runtime.status == "dormant"
    assert b.ask("a", (7, run()))[7]["ok"]["runtime"] == {"generation": 0, "found": "resumed"}
    host.abilities = {**host.abilities, "suspend": False}
    c = sandbox(mode="standalone")
    assert c.ask("a", (1, {"op": "suspend"}))[1] == P.refused("unsupported")
    judged(b.s)


def test_dispose_cancels_every_started_run_and_refuses_later_commands(host):
    b = sandbox(mode="standalone")
    e = narrow(b)
    rid = b.ask(e, (1, start()))[1]["ok"]["run"]
    assert b.ask("a", (1, {"op": "dispose"}))[1] == P.ok({"disposed": True})
    assert b.state.commands[rid].status == "cancelled" and b.state.runtime.status == "disposed"
    assert b.ask(e, (2, {"op": "poll", "run": rid}))[2]["ok"]["status"] == "cancelled"
    assert b.ask(e, (3, run()), (4, start())) == {3: P.refused("disposed"), 4: P.refused("disposed")}
    assert b.ask("a", (2, {"op": "suspend"}))[2] == P.refused("disposed")
    judged(b.s)


# ---- (h): returned ends and the owner gone ------------------------------------------------------------------------


def test_a_returned_execution_end_has_its_runs_cancelled_and_is_closed(host):
    b = sandbox(mode="standalone")
    e = narrow(b)
    rid = b.ask(e, (1, start()))[1]["ok"]["run"]
    b.give_back(e)
    assert host.cancelled == [rid] and rid not in b.state.commands and b.state.ends == {}
    assert b.state.runtime.status == "ready"          # its owner still holds the management end
    judged(b.s)


def test_with_no_management_end_left_the_runtime_is_disposed_and_the_sandbox_ends(host):
    b = sandbox(mode="standalone", spawn=True)
    e = narrow(b)
    b.ask(e, (1, run()))
    b.give_back("a")
    assert host.disposed == [b.state.runtime.id] and b.state.runtime.status == "disposed"
    assert b.ask(e, (2, run()))[2] == P.refused("disposed")
    b.give_back(e)
    b.give_back("b")
    assert b.s.named("std.sandbox") == []
    judged(b.s)


def test_the_owner_gone_waits_while_a_holder_may_still_poll_an_ended_run(host):
    b = sandbox(mode="standalone")
    e = narrow(b)
    rid = b.ask(e, (1, start()))[1]["ok"]["run"]
    host.runs[rid] = "exited"
    b.give_back("a")
    assert b.state.runtime.status == "ready" and host.disposed == []   # a write-back may be owed to e's holder
    assert b.ask(e, (2, {"op": "poll", "run": rid}))[2]["ok"]["status"] == "exited"
    assert b.state.runtime.status == "disposed"


def test_a_running_background_run_holds_the_disposal_until_it_ends_or_its_time_passes(host):
    b = sandbox(mode="standalone")
    rid = b.ask("a", (1, start(timeout_s=100)))[1]["ok"]["run"]
    s = b.state
    assert Sandbox().still_running(s) > 0
    host.runs[rid] = "exited"
    assert Sandbox().still_running(s) == 0
    host.runs[rid] = "running"
    s.commands[rid].started_ms -= 200_000             # past its time
    assert Sandbox().still_running(s) == 0


def test_a_failed_disposal_is_tried_again_at_its_time_alone_and_new_input_waits_a_tick_at_most(host, monkeypatch):
    """README §8a: a backend ``dispose`` that failed is tried again from ``retry_at``, woken by that time with no other
    traffic; a call that arrives meanwhile is answered within a tick."""
    b = sandbox(mode="standalone")
    monkeypatch.setattr(entelia_sandbox, "now_ms", lambda: 1_000_000 + b.s.time)
    e = narrow(b)
    b.ask(e, (1, run()))
    host.fails["dispose"] = OSError("the backend is away")
    b.give_back("a")
    assert host.disposed == [] and b.state.runtime.status == "disposing"
    assert b.state.retry_at - b.s.rested_at["it"] > entelia_sandbox.TICK_MS >= b.s.executors["it"].not_before - b.s.rested_at["it"]
    assert "ok" in taken_within_a_tick(b, e, (2, {"op": "describe"}), entelia_sandbox.TICK_MS)
    del host.fails["dispose"]
    b.s.time = b.state.retry_at - 1_000_000                 # nothing arrives: woken by its own time
    b.s.run()
    assert host.disposed == [b.state.runtime.id] and b.state.runtime.status == "disposed" and b.state.retry_at == 0


# ---- settlement (§5.3) and superseding (§6) -----------------------------------------------------------------------


def test_an_uncertain_command_is_never_fenced_and_is_settled_by_its_caller(host):
    b = sandbox(mode="standalone")
    host.fails["exec"] = Unknown("the runtime stopped answering")
    [out] = b.ask("a", (1, run())).values()
    call = P.uncertain_call(out)
    got = b.ask("a", (2, {"op": "check_effect", "call_id": call, "disposition": "not_happened"}))[2]["ok"]
    assert got["allowed"] is False and got["fenced"] is None
    assert b.ask("a", (3, {"op": "reconcile", "call_id": call}))[3] == P.refused("unsupported")
    assert [c["call_id"] for c in b.ask("a", (4, {"op": "unsettled"}))[4]["ok"]["calls"]] == [call]
    res = {"resolution_id": "r1", "call_id": call, "disposition": "happened"}
    assert "ok" in b.ask("a", (5, {"op": "record_resolution", "call_id": call, "resolution": res}))[5]
    assert b.ask("a", (6, {"op": "unsettled"}))[6]["ok"]["calls"] == []


def test_a_cancel_whose_outcome_is_unknown_is_superseded_by_a_later_cancel_of_the_same_run(host):
    b = sandbox(mode="standalone")
    rid = b.ask("a", (1, start()))[1]["ok"]["run"]
    host.fails["cancel"] = Unknown("no answer")
    first = P.uncertain_call(b.ask("a", (2, {"op": "cancel", "run": rid}))[2])
    del host.fails["cancel"]
    assert b.ask("a", (3, {"op": "cancel", "run": rid}))[3] == P.ok({"cancelled": True})
    later = next(k.call_id for k in b.state.record if k.job.key == 3)
    got = b.ask("a", (4, {"op": "check_effect", "call_id": first, "disposition": "superseded", "by": later}))[4]["ok"]
    assert got["allowed"] is True and got["basis"] == "superseded" and got["fenced"] == "process_gone"


# ---- clean-up (§7) -------------------------------------------------------------------------------------------------


def test_an_ended_runs_record_goes_once_its_poll_is_released(host):
    b = sandbox(mode="standalone")
    rid = b.ask("a", (1, start()))[1]["ok"]["run"]
    b.send("a", P.Release(2))
    b.s.run()
    assert rid in b.state.commands                    # running: kept, though its start is released
    host.runs[rid] = "exited"
    assert b.ask("a", (2, {"op": "poll", "run": rid}))[2]["ok"]["status"] == "exited"
    assert rid in b.state.commands
    b.send("a", P.Release(3))
    b.ask("a", (3, {"op": "status"}))
    assert rid not in b.state.commands


# ---- recovery: the Worker lost after each commit ------------------------------------------------------------------


@pytest.mark.parametrize("at", range(1, 14))
def test_an_attached_run_lost_after_any_commit_is_answered_once_and_never_run_twice(host, at):
    b = sandbox()
    bind(b)
    b.send("a", (2, run("x")))
    b.s.crash_at = len(b.s.journal) + at
    try:
        b.s.run()
    except Crash:
        pass
    b.s.crash_at = None
    b.s.run()
    [out] = b.me.read(P.Reply, b.out["a"])[-1:]
    assert out.key == 2 and ("ok" in out.out or P.uncertain_call(out.out))
    assert len(host.ran) <= 1 and (len(host.ran) == 1 or not ("ok" in out.out))
    assert b.state.runtime.status in ("ready", "uncertain", "provisioning")
    judged(b.s)


def test_a_worker_lost_while_the_runtime_is_made_leaves_it_uncertain_and_it_is_looked_up(host):
    b = sandbox(mode="standalone")
    host.fails["ensure"] = Crash()                    # the Worker dies inside the creation
    b.send("a", (1, run()))
    with pytest.raises(Crash):
        b.s.run()
    assert b.state.runtime.status == "provisioning"
    del host.fails["ensure"]
    host.there[b.state.runtime.id] = "m0"             # the creation had happened
    out = b.ask("a")
    assert P.uncertain_call(out[1]) and b.state.runtime.status == "uncertain"
    assert b.ask("a", (2, run()))[2]["ok"]["runtime"] == {"generation": 0, "found": "reused"} and host.made == 0
    judged(b.s)


@pytest.mark.parametrize("at", range(1, 6))
def test_the_owners_disposal_survives_a_worker_lost_after_any_commit(host, at):
    b = sandbox(mode="standalone", spawn=True)
    b.ask("a", (1, run()))
    b.s.crash_at = len(b.s.journal) + at
    try:
        b.give_back("a")
    except Crash:
        pass
    b.s.crash_at = None
    b.s.run()
    assert b.state.runtime.status == "disposed" and set(host.disposed) == {b.state.runtime.id}
    b.give_back("b")
    assert b.s.named("std.sandbox") == []
    judged(b.s)


def test_an_unknown_effect_holds_its_end_and_the_sandbox(host):
    b = sandbox(mode="standalone", spawn=True)
    host.fails["exec"] = Unknown("lost")
    b.ask("a", (1, run()))
    b.ask("a", (2, {"op": "dispose"}))
    b.give_back("a")
    b.give_back("b")
    assert b.s.named("std.sandbox") == ["it"] and (1, "uncertain") in b.kept()


def test_a_driver_this_worker_does_not_have_is_never_answered_nor_intended(effect_ledger):
    b = sandbox(mode="standalone", driver="nfs-vm")
    b.send("a", (1, run()))
    with pytest.raises(entelia_sandbox.Unresolvable):
        b.s.run()
    assert b.commits == []


def test_not_attachable_before_running_is_a_refusal(host):
    b = sandbox()
    bind(b)
    host.fails["ensure"] = NotAttachable("no such storage here", "storage")
    assert b.ask("a", (2, run())) == {2: P.refused("not_attachable: storage")} and host.ran == []
    assert b.state.runtime.status == "unallocated"
    judged(b.s)


# ---- the control states (sandbox.md Part II): each outside request from its own state -------------------------------


def test_a_new_sandbox_checks_its_policy_in_check_and_serves_after(host):
    b = sandbox(mode="standalone")
    b.ask("a", (1, run()))
    assert steps(b.s, first="CHECK")[:2] == ["CHECK", "SERVE"] and host.ran


def test_attach_requests_are_sent_by_attach_alone(host):
    b = sandbox()
    bind(b)
    b.ask("a", (2, run("x")))
    seen = steps(b.s, first="CHECK")
    assert "ATTACH" in seen and attaches(b) >= 1
    judged(b.s)


def test_a_returned_end_is_cancelled_in_cancel_and_the_disposal_made_in_dispose(host):
    b = sandbox(mode="standalone", spawn=True)
    e = narrow(b)
    rid = b.ask(e, (1, start()))[1]["ok"]["run"]
    b.give_back(e)
    assert host.cancelled == [rid] and "CANCEL" in steps(b.s, first="CHECK")
    b.give_back("a")
    assert host.disposed == [b.state.runtime.id] and "DISPOSE" in steps(b.s, first="CHECK")
    b.give_back("b")
    seen = steps(b.s, first="CHECK")
    assert seen[-2:] == ["ENDING", "ENDED"] and b.s.named("std.sandbox") == []
    judged(b.s)
