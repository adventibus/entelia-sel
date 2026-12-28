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
from entelia_sandbox import Policy, Sandbox, SandboxState, Timed
from entelia_sandbox.attachment import NotAttachable
from entelia_sandbox.backend import Gone, UnknownRun, Unsupported
from entelia_sandbox.runtimes import BwrapRuntime
from entelia_std import runtime, timing
from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.tool import Unknown
from fixtures.issuer import Grant, Issuer, IssuerState
from inprocess import Bench, judged, steps

OUT = {"text": "", "cut": False, "bytes": 0}
CHANGES = {"written": [], "deleted": [], "not_deleted": [], "conflicts": [], "pulled": [], "complete": True, "pending": False}
WROTE = {"written": [], "deleted": [], "not_deleted": [], "conflicts": [], "complete": True}
BASE_MS = 10_000_000_000            # the Workers' clock (``timing.clock``) at the system's time 0
BENCH: list = [None]                # the bench whose system time is the clock


class Host:
    """A runtime backend of version 3 whose every answer the test chooses: what exists, what ran, what fails."""

    def __init__(self) -> None:
        self.abilities = BwrapRuntime.describe()
        self.there: dict[str, str] = {}             # creation ID -> this creation's mark
        self.stopped: set[str] = set()              # suspended runtimes
        self.made = 0
        self.ran: list = []
        self.runs: dict[str, str] = {}
        self.fails: dict[str, BaseException] = {}   # by operation, until removed
        self.not_here = False
        self.disposed: list = []
        self.kept: list = []                        # ``keep_data`` of each dispose
        self.cancelled: list = []
        self.suspended = 0
        self.polled: list = []                      # each poll: (system time, run)
        self.written: list = []                     # each write-back's tag
        self.wrote = dict(WROTE)                    # what a write-back answers
        self.proves = "ended"                       # what a dispose proves of the processes
        self.dirty = False                          # the copy holds changes a write-back would make (``unwritten``)
        self.results: dict = {}                     # kept results
        self.pulling: str | None = None             # the prefix of the last pull, for the command after it
        self.calls: list = []                       # every operation, in order

    def describe(self) -> dict:
        return self.abilities

    def installed(self) -> None:
        if self.not_here:
            raise runtime.NotHere("not on this Worker")

    def _fail(self, op: str) -> None:
        self.calls.append(op)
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
            found = "resumed" if cid in self.stopped else "reused"
            self.stopped.discard(cid)
            return {"backend_id": f"{cid}.{self.there[cid]}", "found": found}
        if not create:
            return None
        self.made += 1
        self.there[cid] = f"m{self.made}"
        return {"backend_id": f"{cid}.m{self.made}", "found": "created"}

    def refresh(self, bid, attachment, policy):
        self._check(bid)
        self._fail("refresh")
        self.pulling = attachment["scope"]["prefix"]
        return {"pulled": [], "conflicts": [], "complete": True}

    def _ran(self, argv, rel, timeout_s, env) -> None:
        self.ran.append((argv[0], rel, self.pulling, timeout_s, dict(env)))
        self.pulling = None

    def exec(self, bid, argv, rel, env, timeout_s, policy):
        self._check(bid)
        self._fail("exec")
        self._ran(argv, rel, timeout_s, env)
        return {"exit": 0, "timed_out": False, "stdout": OUT, "stderr": OUT}

    def launch(self, bid, run, argv, rel, env, timeout_s, policy):
        self._check(bid)
        self._fail("launch")
        self._ran(argv, rel, timeout_s, env)
        self.runs[run] = "running"
        return True

    def poll(self, bid, run):
        self._check(bid)
        self._fail("poll")
        self.polled.append((BENCH[0].s.time if BENCH[0] else 0, run))
        if run not in self.runs:
            raise UnknownRun(run)
        if self.runs[run] in ("running", "lost"):
            return {"status": self.runs[run]}
        return {"status": self.runs[run], "exit": 0, "timed_out": False, "stdout": OUT, "stderr": OUT}

    def write_back(self, bid, attachment, tag):
        self._check(bid)
        self._fail("write_back")
        if attachment["scope"]["mode"] != "rw":
            return None
        self.written.append(tag)
        return dict(self.wrote)

    def keep_result(self, bid, run, result):
        self.results[run] = result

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
        self._fail("suspend")
        self.suspended += 1
        self.stopped.add(bid.partition(".")[0])

    def dispose(self, cid, keep_data=False, call_ids=()):
        self._fail("dispose")
        cid = cid.partition(".")[0]
        self.disposed.append(cid)
        self.kept.append(keep_data)
        for r, st in self.runs.items():
            if st == "running":
                self.runs[r] = "cancelled"
        self.there.pop(cid, None)
        return {"processes": self.proves, "home": "kept" if keep_data else "deleted",
                "data": f"/kept/{cid}" if keep_data else None}

    def unwritten(self, bid, attachment):
        return self.dirty


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The Workers' clock is the system's time (from ``BASE_MS``): a Wait sleeps until the test moves it."""
    BENCH[0] = None
    monkeypatch.setattr(timing, "clock", lambda: BASE_MS + (BENCH[0].s.time if BENCH[0] is not None else 0))


def at(b: Bench, ms: int) -> None:
    """Moves the system's clock to ``ms`` on the Workers' clock, and lets everything run."""
    b.s.time = ms - BASE_MS
    b.s.run()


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
    BENCH[0] = b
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


def issuer(b: Bench, **change: Any) -> None:
    st = b.s.state("ws")
    for k, v in change.items():
        setattr(st, k, v)
    b.s.executors["ws"].data = codec.typed(Issuer.type, st.to_value())


def set_state(b: Bench, change: Any) -> None:
    """The Sandbox's committed state, changed as a lost or earlier activation would have left it."""
    st = b.state
    change(st)
    b.s.executors["it"].data = codec.typed(Sandbox.type, st.to_value())


def effects_rows() -> list:
    from entelia_std import effects
    return list(effects.ledger().rows())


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
    ({"op": "run", "argv": []}, P.why("bad_request", field="argv")),
    ({"op": "run", "argv": ["x", 3]}, P.why("bad_request", field="argv")),
    ({"op": "run"}, P.why("bad_request", field="argv")),
    (run(cwd=3), P.why("bad_request", field="cwd")),
    (run(cwd="/abs"), P.why("bad_request", field="cwd")),         # standalone: relative to the runtime
    (run(cwd="a/../.."), P.why("bad_request", field="cwd")),
    (run(timeout_s=0), P.why("bad_request", field="timeout_s")),
    (run(timeout_s="9"), P.why("bad_request", field="timeout_s")),
    (run(timeout_s=31), P.why("limit", name="timeout_s", max=30)),
    (start(timeout_s=3601), P.why("limit", name="timeout_s", max=3600)),
    (run(env={"ENTELIA_CALL": "x"}), P.why("bad_request", field="env")),
    (run(env={"1A": "x"}), P.why("bad_request", field="env")),
    (run(env={"A": 1}), P.why("bad_request", field="env")),
    (run(env={"A": "x" * 5000}), P.why("limit", name="env", max=4096)),
    (run(dir="/users/alice"), P.why("bad_request", field="dir")),  # ``dir`` is now ``cwd``
    ({"op": "poll", "run": "x"}, P.why("bad_request", field="run")),
    ({"op": "cancel"}, P.why("bad_request", field="run")),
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
    assert out[2]["ok"]["runtime"] == {"generation": 0, "found": "created"}   # it too waited for the creation
    assert host.ran == [("make", "src", None, 5, {"A": "1"}), ("ls", "", None, 30, {})] and attaches(b) == 0
    assert b.ask("a", (3, run()))[3]["ok"]["runtime"] == {"generation": 0, "found": "reused"}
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
    assert b.ask("a") == {1: P.refused("not_attachable", cause=why), 2: P.refused("unbound")}
    assert b.ws in b.me.endpoints and b.state.binding is None and b.state.ws is None and b.state.returns == []
    judged(b.s)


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
    assert b.ask("a") == {1: P.refused("not_attachable", cause="closed")}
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
    assert outs[4] == outs[5] == outs[7] == P.refused("out_of_scope", prefix="/users/alice")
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
    assert b.ask("a", (2, run())) == {2: P.refused("not_attachable", cause="kind")}
    st.lie, st.scopes = {}, []
    b.s.executors["ws"].data = codec.typed(Issuer.type, st.to_value())
    assert b.ask("a", (3, run())) == {3: P.refused("attach_failed")} and host.ran == []
    judged(b.s)


def test_a_read_only_sandbox_reports_no_changes(host):
    b = sandbox(mode="r", scope=("/users/alice", "r"))
    bind(b)
    assert b.ask("a", (2, run()))[2]["ok"]["changes"] is None and host.ran[0][2] == "/users/alice"
    judged(b.s)


def test_poll_and_cancel_never_attach(host):
    """change 5 (attachment.md change 1): a ``poll`` reads the record and never attaches; a ``cancel`` never attaches."""
    b = sandbox()
    bind(b)
    rid = b.ask("a", (2, start()))[2]["ok"]["run"]
    before = attaches(b)
    issuer(b, silent=True)                            # the Workspace no longer answers
    assert b.ask("a", (3, {"op": "cancel", "run": rid}))[3] == P.ok({"cancelled": True}) and attaches(b) == before
    assert b.ask("a", (4, {"op": "poll", "run": rid}))[4]["ok"]["status"] in ("running", "cancelled")
    assert attaches(b) == before and b.state.attaching == []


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
    assert all(outs[k] == P.refused("unsupported_policy", policy="isolation") for k in (1, 2, 3))
    assert all("ok" in outs[k] for k in (4, 5, 6)) and host.ran == [] and b.state.setup == "isolation"
    for field, value in (("memory_mb", 64), ("network", "open")):
        c = sandbox(mode="standalone", policy=Policy(**{field: value}))
        assert c.ask("a", (1, run()))[1] == P.refused("unsupported_policy", policy=field)
    for timed in (Timed(idle_ms=60_000), Timed(lifetime_ms=60_000)):  # change 12: these need ``suspend``
        c = sandbox(mode="standalone", timed=timed)
        name = "idle_ms" if timed.idle_ms else "lifetime_ms"
        assert c.ask("a", (1, run()))[1] == P.refused("unsupported_policy", policy=name)
    c = sandbox(mode="standalone", timed=Timed(lifetime_ms=60_000), policy=Policy(data="disposable"))
    assert "ok" in c.ask("a", (9, run()))[9]           # a disposable runtime's lifetime releases it: no suspend needed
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
    assert d["mode"] == "standalone" and d["connection"] is None and d["capabilities"]["isolation"] == "namespaces"
    assert d["policy"]["command_s"] == 5 and d["policy"]["parallel"] == 1 and d["policy"]["background_s"] == 3600
    assert d["effects"]["class"] == "nonrepeatable" and d["effects"]["reconcile"] is True   # for ``dispose`` only
    assert d["effects"]["fences"] == ["process_gone"] and "run" not in d["effects"]["repeat_safe"]
    assert {"run", "start", "poll", "cancel"} == {t["name"] for t in d["offer"]["tools"]}
    assert all(t["revision"] == d["ops"][t["operation"]]["revision"] for t in d["offer"]["tools"])
    assert b.ask("a", (2, run(timeout_s=6)))[2] == P.refused("limit", name="timeout_s", max=5)
    assert "ok" in b.ask("a", (3, start()))[3] and b.ask("a", (4, start()))[4] == P.refused("too_many_runs", max=1)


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
    assert b.ask("a", (2, run()))[2] == P.refused("runtime_lost", generation=0)
    assert (b.state.runtime.status, b.state.runtime.cause) == ("disposed", "lost") and host.made == 1
    assert b.ask("a", (3, run()), (4, start())) == {3: P.refused("runtime_lost", generation=0), 4: P.refused("runtime_lost", generation=0)}
    assert b.ask("a", (5, {"op": "dispose"}))[5] == P.ok({"disposed": False, "processes": None, "home": None})
    assert b.state.runtime.status == "disposed" and host.disposed == []
    judged(b.s)


def test_an_unknown_allocation_refuses_runtime_unknown_and_nothing_ran(host):
    """change 3: an ``ensure`` whose outcome is unknown refuses the command ``runtime_unknown`` (nothing ran: no
    reservation, no ``uncertain``) and leaves the runtime ``allocating``; the next ``ALLOCATE`` looks it up first, and
    never makes a second one."""
    b = sandbox(mode="standalone")
    host.fails["ensure"] = Unknown("no answer")
    assert b.ask("a", (1, run()))[1] == P.refused("runtime_unknown") and b.state.runtime.status == "allocating"
    assert host.ran == [] and effects_rows() == []
    del host.fails["ensure"]
    host.fails["lookup"] = OSError("cannot tell")
    assert b.ask("a", (2, run()))[2] == P.refused("runtime_unknown") and host.ran == []
    del host.fails["lookup"]                          # nothing was made: made now, generation 0
    assert b.ask("a", (3, run()))[3]["ok"]["runtime"] == {"generation": 0, "found": "created"} and host.made == 1
    judged(b.s)


def test_an_allocating_runtime_found_again_is_reused_and_one_lost_after_it_was_had_is_lost(host):
    b = sandbox(mode="standalone")
    b.ask("a", (1, run()))
    set_state(b, lambda st: setattr(st.runtime, "status", "allocating"))   # as a lost ALLOCATE leaves it
    assert b.ask("a", (3, run()))[3]["ok"]["runtime"] == {"generation": 0, "found": "reused"}
    set_state(b, lambda st: setattr(st.runtime, "status", "allocating"))
    host.there.clear()
    assert b.ask("a", (4, run()))[4] == P.refused("runtime_lost", generation=0) and host.made == 1


def test_suspend_stops_the_runtime_and_the_next_command_resumes_it(host):
    host.abilities = {**host.abilities, "suspend": True}
    b = sandbox(mode="standalone")
    assert b.ask("a", (1, {"op": "suspend"}))[1] == P.ok({"status": "suspended"}) and host.suspended == 0  # none yet
    b.ask("a", (2, run()))
    rid = b.ask("a", (3, start()))[3]["ok"]["run"]
    assert b.ask("a", (4, {"op": "suspend"}))[4] == P.refused("busy", runs=1)
    host.runs[rid] = "exited"
    b.ask("a", (5, {"op": "status"}))                 # an activation: its end noticed and synced
    assert b.ask("a", (6, {"op": "suspend"}))[6] == P.ok({"status": "suspended"}) and b.state.runtime.status == "suspended"
    assert b.ask("a", (7, run()))[7]["ok"]["runtime"] == {"generation": 0, "found": "resumed"}
    host.abilities = {**host.abilities, "suspend": False}
    c = sandbox(mode="standalone")
    assert c.ask("a", (1, {"op": "suspend"}))[1] == P.refused("unsupported")
    judged(b.s)


def test_dispose_cancels_every_started_run_and_refuses_later_commands(host):
    b = sandbox(mode="standalone")
    e = narrow(b)
    rid = b.ask(e, (1, start()))[1]["ok"]["run"]
    assert b.ask("a", (1, {"op": "dispose"}))[1] == P.ok({"disposed": True, "processes": "ended", "home": "kept"})
    assert host.kept == [True]                        # standalone data is kept unless ``disposable``
    c = b.state.commands[rid]
    assert (c.status, c.end) == ("synced", "cancelled") and b.state.runtime.status == "disposed"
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
    assert host.cancelled == [rid] and b.state.ends == {}
    assert b.state.runtime.status == "ready"          # its owner still holds the management end
    polled = b.ask("a", (7, {"op": "poll", "run": rid}))[7]    # §2: the management end still polls it, settled
    assert polled["ok"]["status"] == "cancelled", polled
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


def test_the_owner_gone_notices_ended_runs_first_and_a_holder_still_polls_their_result(host):
    b = sandbox(mode="standalone")
    e = narrow(b)
    rid = b.ask(e, (1, start()))[1]["ok"]["run"]
    host.runs[rid] = "exited"
    b.give_back("a")
    assert b.state.runtime.status == "disposed" and host.disposed == [b.state.runtime.id]
    assert b.state.commands[rid].end == "exited"      # noticed and synced before the runtime went
    assert b.ask(e, (2, {"op": "poll", "run": rid}))[2]["ok"]["status"] == "exited"


def test_a_running_background_run_holds_the_owners_release_until_it_ends_or_its_time_passes(host):
    b = sandbox(mode="standalone")
    rid = b.ask("a", (1, start(timeout_s=100)))[1]["ok"]["run"]
    started = b.state.commands[rid].started_ms
    b.give_back("a")
    rel = b.state.release
    assert (rel.reason, rel.phase, rel.next_ms) == ("owner_gone", "wait", started + 105_000) and host.disposed == []
    assert any(w.until_ms == started + 105_000 for w in b.state.waits)
    at(b, started + 105_000)                          # its Wait's time: the run is past its time limit
    assert host.disposed == [b.state.runtime.id] and b.state.runtime.status == "disposed"
    judged(b.s)


def test_an_uncertain_command_is_never_fenced_and_is_settled_by_its_caller(host):
    b = sandbox(mode="standalone")
    host.fails["exec"] = Unknown("the runtime stopped answering")
    [out] = b.ask("a", (1, run())).values()
    call = P.uncertain_call(out)
    got = b.ask("a", (2, {"op": "check_effect", "call_id": call, "disposition": "not_happened"}))[2]["ok"]
    assert got["allowed"] is False and got["fenced"] is None
    assert b.ask("a", (3, {"op": "reconcile", "call_id": call}))[3] == P.ok({"disposition": "unknown"})   # never a command's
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


def test_ended_commands_beyond_the_kept_number_poll_as_unknown_run(host, monkeypatch):
    """Part I §9: the last ``KEPT_ENDED`` ended commands are kept; an older one polls as ``unknown_run``. A running one
    is never dropped."""
    monkeypatch.setattr(entelia_sandbox, "KEPT_ENDED", 2)
    b = sandbox(mode="standalone")
    rid = b.ask("a", (1, start()))[1]["ok"]["run"]
    b.ask("a", (2, run()), (3, run()), (4, run()))
    b.ask("a", (5, {"op": "status"}))
    kept = {c.key for c in b.state.commands.values() if c.kind == "run"}
    assert rid in b.state.commands and len(kept) == 2 and kept < {2, 3, 4}
    [gone] = {2, 3, 4} - kept
    assert b.ask("a", (6, {"op": "poll", "run": entelia_sandbox.run_id(Job(b.own["a"], gone, {}))}))[6] == P.refused("unknown_run")


# ---- recovery: the Worker lost after each commit ------------------------------------------------------------------


@pytest.mark.parametrize("n", range(1, 20))
def test_an_attached_run_lost_after_any_commit_is_answered_once_and_never_run_twice(host, n):
    """change 2: also after each commit of ``ALLOCATE`` (C6a, C6b), ``EXECUTE`` (C7a, C7b) and ``SYNC`` (C9a, C9b). Only a
    Worker lost between ``started`` and ``finished`` makes it ``uncertain``."""
    b = sandbox()
    bind(b)
    b.send("a", (2, run("x")))
    b.s.crash_at = len(b.s.journal) + n
    try:
        b.s.run()
    except Crash:
        pass
    b.s.crash_at = None
    b.s.run()
    [out] = b.me.read(P.Reply, b.out["a"])[-1:]
    assert out.key == 2 and ("ok" in out.out or P.uncertain_call(out.out))
    assert len(host.ran) <= 1 and (len(host.ran) == 1 or not ("ok" in out.out))
    assert b.state.runtime.status in ("ready", "allocating") and len(host.written) <= 2
    assert all(c.status == "synced" for c in b.state.commands.values())
    judged(b.s)


def test_a_worker_lost_while_the_runtime_is_made_looks_it_up_and_never_makes_two(host):
    b = sandbox(mode="standalone")
    host.fails["ensure"] = Crash()                    # the Worker dies inside the creation
    b.send("a", (1, run()))
    with pytest.raises(Crash):
        b.s.run()
    assert b.state.runtime.status == "allocating"     # C6a
    del host.fails["ensure"]
    host.there[b.state.runtime.id] = "m0"             # the creation had happened
    out = b.ask("a")
    assert out[1]["ok"]["runtime"] == {"generation": 0, "found": "reused"} and host.made == 0
    assert host.calls[-4:-2] == ["lookup", "ensure"]  # looked up first
    judged(b.s)


@pytest.mark.parametrize("n", range(1, 8))
def test_the_owners_disposal_survives_a_worker_lost_after_any_commit(host, n):
    b = sandbox(mode="standalone", spawn=True)
    b.ask("a", (1, run()))
    b.s.crash_at = len(b.s.journal) + n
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
    assert b.ask("a", (2, run())) == {2: P.refused("not_attachable", cause="storage")} and host.ran == []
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


def test_a_returned_end_is_cancelled_in_cancel_and_the_release_made_in_remove(host):
    b = sandbox(mode="standalone", spawn=True)
    e = narrow(b)
    rid = b.ask(e, (1, start()))[1]["ok"]["run"]
    b.give_back(e)
    assert host.cancelled == [rid] and "CANCEL" in steps(b.s, first="CHECK")
    b.give_back("a")
    assert host.disposed == [b.state.runtime.id] and "REMOVE" in steps(b.s, first="CHECK")
    b.give_back("b")
    seen = steps(b.s, first="CHECK")
    assert seen[-2:] == ["ENDING", "ENDED"] and b.s.named("std.sandbox") == []
    judged(b.s)


# ---- sandbox.md Part II §9: the record lifecycles, the states' own work, the timed duties ------------------------------


def suspendable(host: Host) -> None:
    host.abilities = {**host.abilities, "suspend": True}


def test_status_shows_the_runtime_and_command_lifecycles(host):
    """change 1."""
    b = sandbox(mode="standalone")
    rid = b.ask("a", (1, start()))[1]["ok"]["run"]
    got = b.ask("a", (2, {"op": "status"}))[2]["ok"]
    assert got["runtime"]["status"] == "ready" and got["runtime"]["generation"] == 0 and got["runtime"]["backend_id"]
    assert got["commands"] == [{"run": rid, "status": "running"}]
    host.runs[rid] = "exited"
    b.ask("a", (3, {"op": "status"}))                 # the activation that notices its end
    got = b.ask("a", (4, {"op": "status"}))[4]["ok"]
    assert got["commands"] == [{"run": rid, "status": "synced", "end": "exited"}]
    judged(b.s)


def test_describe_repeats_the_timed_settings(host):
    b = sandbox(mode="standalone", timed=Timed(release_retry_ms=30_000))
    t = b.ask("a", (1, {"op": "describe"}))[1]["ok"]["timed"]
    assert {k: t[k] for k in ("idle_ms", "lifetime_ms", "release_retry_ms")} == \
        {"idle_ms": None, "lifetime_ms": None, "release_retry_ms": 30_000} and "adopt_ms" in t


def test_the_sandbox_describes_its_attachment_as_holder_enforced(host):
    """attachment.md change 4."""
    b = sandbox()
    assert b.ask("a", (1, {"op": "describe"}))[1]["ok"]["attachment"] == {"kinds": ["filesystem/v1", "s3/v1"], "enforced": "holder"}


def test_serve_calls_no_backend_operation(host, monkeypatch):
    """change 2: ``SERVE`` accepts and answers what is local; every backend operation is another state's."""
    inside = [False]
    serving = Sandbox.serving

    def watched(self, ctx):
        inside[0] = True
        try:
            return serving(self, ctx)
        finally:
            inside[0] = False

    monkeypatch.setattr(Sandbox, "serving", watched)
    fail = host._fail

    def checked(op):
        assert not inside[0], f"{op} called in SERVE"
        fail(op)

    host._fail = checked
    b = sandbox()
    bind(b)
    rid = b.ask("a", (2, start()), (3, run()))[2]["ok"]["run"]
    b.ask("a", (4, {"op": "poll", "run": rid}), (5, {"op": "status"}), (6, {"op": "cancel", "run": rid}))
    assert b.ask("a", (7, {"op": "dispose"}))[7]["ok"]["disposed"] is True
    assert {"ensure", "launch", "exec", "write_back", "cancel", "dispose"} <= set(host.calls)


def test_a_run_whose_worker_is_lost_after_finished_is_synced_and_answered_ok(host, monkeypatch):
    """change 4: the Worker lost after ``finished`` (C7b), before ``SYNC``: the next activation writes back and
    answers ``ok``; the command ran once."""
    lost = [True]
    syncing = Sandbox.syncing

    def once(self, ctx):
        if lost[0] and any(c.status == "finished" and not c.syncing for c in ctx.state.commands.values()):
            lost[0] = False
            raise Crash()
        return syncing(self, ctx)

    monkeypatch.setattr(Sandbox, "syncing", once)
    b = sandbox()
    bind(b)
    b.send("a", (2, run("x")))
    with pytest.raises(Crash):
        b.s.run()
    assert not lost[0] and [c.status for c in b.state.commands.values()] == ["finished"]
    out = b.ask("a")[2]
    assert out["ok"]["changes"]["complete"] is True and len(host.ran) == 1 and len(host.written) == 1
    judged(b.s)


def test_poll_calls_no_backend_and_answers_the_committed_record(host):
    """change 5: ``running`` until the end is noticed and synced; then the recorded result, every time."""
    b = sandbox(mode="standalone")
    rid = b.ask("a", (1, start()))[1]["ok"]["run"]
    host.runs[rid] = "exited"                         # ended at the backend; not yet noticed
    assert b.ask("a", (2, {"op": "poll", "run": rid}))[2] == P.ok({"status": "running"})   # the record's answer
    first = b.ask("a", (3, {"op": "poll", "run": rid}))[3]   # the activation after the first noticed and synced it
    assert first["ok"]["status"] == "exited"
    n = len(host.polled)
    del host.runs[rid]                                # the backend forgets it: the record answers, unread
    assert b.ask("a", (4, {"op": "poll", "run": rid}))[4] == first and len(host.polled) == n


def test_a_background_end_is_noticed_and_synced_with_no_poll_at_its_own_wait(host):
    """change 5, attachment.md change 1: nobody polls; the command's due wakes the Sandbox, which reads it, writes
    back and keeps the result."""
    b = sandbox()
    bind(b)
    rid = b.ask("a", (2, start(timeout_s=60)))[2]["ok"]["run"]
    c = b.state.commands[rid]
    due = c.started_ms + 60_000 + entelia_sandbox.GRACE_MS
    assert any(w.until_ms == due for w in b.state.waits)
    host.runs[rid] = "exited"
    n = len(host.written)
    at(b, due)
    c = b.state.commands[rid]
    assert (c.status, c.end) == ("synced", "exited") and len(host.written) == n + 1 and rid in host.results
    assert not any(w.until_ms == due for w in b.state.waits)
    judged(b.s)


def test_a_background_end_is_noticed_at_any_activation_before_its_due(host):
    b = sandbox(mode="standalone")
    rid = b.ask("a", (1, start(timeout_s=600)))[1]["ok"]["run"]
    host.runs[rid] = "exited"
    b.ask("a", (2, run()))                            # any traffic: its end is read before its due
    assert b.state.commands[rid].status == "synced"
    assert b.ask("a", (3, {"op": "poll", "run": rid}))[3]["ok"]["status"] == "exited"


def test_observe_reads_the_backend_at_most_once_per_activation(host):
    b = sandbox(mode="standalone")
    rids = [b.ask("a", (k, start()))[k]["ok"]["run"] for k in (1, 2)]
    n = len(host.polled)
    b.ask("a", (3, {"op": "status"}), (4, {"op": "status"}), (5, {"op": "status"}))
    read = host.polled[n:]
    assert sorted(r for _, r in read) == sorted(set(r for _, r in read)) and set(r for _, r in read) <= set(rids)


def test_a_write_back_refused_before_any_write_answers_ok_with_changes_pending_and_the_next_sync_finishes(host):
    """change 6: ``NotWritten`` (nothing written: the outcome known) is ``ok`` with ``changes.pending``; the copy keeps
    the duty and the next command's write-back takes it."""
    b = sandbox()
    bind(b)
    host.fails["write_back"] = entelia_sandbox.NotWritten("storage not reached")
    out = b.ask("a", (2, run("x")))[2]
    assert out["ok"]["changes"]["pending"] is True and out["ok"]["changes"]["complete"] is False and host.written == []
    del host.fails["write_back"]
    out = b.ask("a", (3, run("y")))[3]
    assert out["ok"]["changes"]["pending"] is False and len(host.written) == 1
    judged(b.s)


def test_a_write_back_cut_short_with_an_unknown_outcome_answers_uncertain_and_keeps_the_duty(host):
    b = sandbox()
    bind(b)
    host.fails["write_back"] = Unknown("the storage stopped answering")
    out = b.ask("a", (2, run("x")))[2]
    assert P.uncertain_call(out) and len(host.ran) == 1
    [row] = [r for r in effects_rows() if r["call_id"] == out["uncertain"]["call_id"]]
    assert row["results"][-1][0] == "uncertain"
    del host.fails["write_back"]
    assert "ok" in b.ask("a", (3, run("y")))[3] and len(host.written) == 1   # the copy still held it: written now


def test_a_sync_found_begun_answers_complete_false(host):
    b = sandbox()
    bind(b)
    host.fails["write_back"] = Crash()                # the Worker lost inside the write-back (after C9a)
    b.send("a", (2, run("x")))
    with pytest.raises(Crash):
        b.s.run()
    del host.fails["write_back"]
    out = b.ask("a")[2]
    assert out["ok"]["changes"]["complete"] is False and len(host.ran) == 1
    judged(b.s)


def test_a_returned_ends_failed_cancel_is_tried_again_on_a_waits_woke_then_left_to_its_timeout(host):
    """change 7: 60 s, then 300 s, then given up: the run is left to its own time limit."""
    b = sandbox(mode="standalone")
    e = narrow(b)
    rid = b.ask(e, (1, start(timeout_s=3000)))[1]["ok"]["run"]
    at(b, BASE_MS + b.s.time + timing.SLICE_MS)        # past the spawn slice of the command's own Wait (B3)
    host.fails["cancel"] = OSError("cannot reach it")
    b.me.give(e, via=e)
    b.s.run()
    t0 = BASE_MS + b.s.time
    assert host.calls.count("cancel") == 1 and b.state.cancel_attempts == 1
    assert any(w.until_ms == b.state.cancel_next_ms for w in b.state.waits)
    at(b, b.state.cancel_next_ms)
    assert host.calls.count("cancel") == 2 and b.state.cancel_next_ms >= t0 + 60_000 + 300_000
    at(b, b.state.cancel_next_ms)
    assert host.calls.count("cancel") == 3 and b.state.cancel_attempts == 3
    assert entelia_sandbox.CANCEL_TRIES == 3 and b.state.commands[rid].status == "running"   # left to its time limit
    assert b.state.cancel_next_ms not in {w.until_ms for w in b.state.waits}


def test_an_idle_container_is_suspended_on_a_waits_woke_with_no_other_traffic(host):
    """change 8."""
    suspendable(host)
    b = sandbox(mode="standalone", timed=Timed(idle_ms=600_000))
    b.ask("a", (1, run()))
    due = b.state.runtime.active_ms + 600_000
    assert any(w.until_ms == due for w in b.state.waits) and host.suspended == 0
    at(b, due)
    assert host.suspended == 1 and b.state.runtime.status == "suspended"
    assert b.ask("a", (2, run()))[2]["ok"]["runtime"]["found"] == "resumed"
    judged(b.s)


def test_a_command_accepted_before_the_idle_wake_keeps_the_runtime_ready(host):
    suspendable(host)
    b = sandbox(mode="standalone", timed=Timed(idle_ms=600_000))
    b.ask("a", (1, run()))
    due = b.state.runtime.active_ms + 600_000
    b.s.time = due - BASE_MS - 1
    b.send("a", (2, run()))
    b.s.time = due - BASE_MS
    b.s.run()                                         # the command and the Wait's woke in one run: the command first
    assert host.suspended == 0 and b.state.runtime.status == "ready" and len(host.ran) == 2
    assert any(w.until_ms > due for w in b.state.waits)


# ---- RELEASE and REMOVE ------------------------------------------------------------------------------------------------


def test_docker_refusing_rm_keeps_the_home_and_answers_uncertain(host):
    """change 9 (the container driver's refusal, as ``ContainerRuntime.dispose`` raises it: ``Unknown``; its CLI
    tests are in tests/test_sandbox_runtime.py): ``dispose`` is ``uncertain``, never ``ok``; the runtime stays."""
    b = sandbox(mode="standalone", timed=Timed(release_retry_ms=60_000))
    b.ask("a", (1, run()))
    host.fails["dispose"] = Unknown("rm: permission denied")
    out = b.ask("a", (2, {"op": "dispose"}))[2]
    assert P.uncertain_call(out) and b.state.runtime.status == "ready" and b.state.release.phase == "remove"
    assert b.state.release.home is None and b.state.runtime.id in host.there      # nothing claimed of the home
    assert b.ask("a", (3, {"op": "status"}))[3]["ok"]["runtime"]["release"] == \
        {"reason": "dispose", "phase": "remove", "attempts": 1, "processes": "unconfirmed", "home": None}
    assert b.ask("a", (4, run()))[4] == P.refused("disposed")


def test_a_daemon_that_cannot_be_reached_is_uncertain_and_retried_at_its_due(host):
    b = sandbox(mode="standalone", timed=Timed(release_retry_ms=60_000))
    b.ask("a", (1, run()))
    host.fails["dispose"] = Unknown("Cannot connect to the Docker daemon")
    assert P.uncertain_call(b.ask("a", (2, {"op": "dispose"}))[2])
    due = b.state.release.next_ms
    assert 0 <= BASE_MS + b.s.time + 60_000 - due < 1_000 and any(w.until_ms == due for w in b.state.waits)
    del host.fails["dispose"]
    at(b, due)
    assert b.state.runtime.status == "disposed" and b.state.release is None and host.disposed == [b.state.runtime.id]


def test_a_hanging_cli_is_uncertain(host):
    b = sandbox(mode="standalone", timed=Timed(release_retry_ms=60_000))
    b.ask("a", (1, run()))
    host.fails["dispose"] = Unknown("docker rm: timed out after 60 s")
    assert P.uncertain_call(b.ask("a", (2, {"op": "dispose"}))[2]) and b.state.release.attempts == 1


def test_a_late_success_is_observed_and_reconciled_happened(host):
    """The removal answered nothing, yet happened: the next attempt observes the absence, and ``reconcile`` of the
    ``dispose`` answers ``happened``."""
    b = sandbox(mode="standalone", timed=Timed(release_retry_ms=60_000))
    b.ask("a", (1, run()))
    host.fails["dispose"] = Unknown("no answer")
    call = b.ask("a", (2, {"op": "dispose"}))[2]["uncertain"]["call_id"]
    host.there.clear()                                # it went after all
    del host.fails["dispose"]
    at(b, b.state.release.next_ms)
    assert b.state.runtime.status == "disposed"
    assert b.ask("a", (3, {"op": "reconcile", "call_id": call}))[3] == P.ok({"disposition": "happened"})


def test_giving_up_hands_the_release_to_the_operator_report_never_ok(host):
    b = sandbox(mode="standalone", timed=Timed(release_retry_ms=1_000))
    b.ask("a", (1, run()))
    host.fails["dispose"] = Unknown("no answer")
    call = b.ask("a", (2, {"op": "dispose"}))[2]["uncertain"]["call_id"]
    for _ in range(entelia_sandbox.RELEASE_TRIES):
        if b.state.release.phase == "given_up":
            break
        at(b, b.state.release.next_ms)
    rel = b.state.release
    assert rel.phase == "given_up" and rel.attempts == entelia_sandbox.RELEASE_TRIES and not b.state.waits
    rows = {r["call_id"]: r for r in effects_rows()}
    assert rows[rel.call_id]["results"][-1][0] == "uncertain" and rows[call]["results"][-1][0] == "uncertain"
    assert b.ask("a", (5, {"op": "status"}))[5]["ok"]["runtime"]["release"]["phase"] == "given_up"


def test_standalone_data_is_kept_on_dispose_and_owner_gone_unless_disposable(host):
    for data, kept in ((None, True), ("disposable", False)):
        b = sandbox(mode="standalone", policy=Policy(data=data))
        b.ask("a", (1, run()))
        assert b.ask("a", (2, {"op": "dispose"}))[2]["ok"]["home"] == ("kept" if kept else "deleted")
        c = sandbox(mode="standalone", policy=Policy(data=data))
        c.ask("a", (1, run()))
        c.give_back("a")
        assert c.state.runtime.status == "disposed"
    assert host.kept == [True, True, False, False]


def test_an_attached_release_writes_back_first_and_conflicts_refuse_unsynced(host):
    """attachment.md change 2: the copy is written back before the runtime goes; changes the Workspace changed too
    refuse ``dispose`` ``unsynced`` and keep the runtime; ``discard`` goes on and names them."""
    b = sandbox()
    bind(b)
    b.ask("a", (2, run()))
    n = len(host.written)
    host.dirty = True                                 # the copy changed since its last write-back
    host.wrote = {**WROTE, "conflicts": ["/users/alice/a.txt"], "complete": True}
    out = b.ask("a", (3, {"op": "dispose"}))[3]
    assert out == {"refused": {"why": "unsynced", "paths": ["/users/alice/a.txt"], "complete": True}}
    assert len(host.written) == n + 1 and host.disposed == [] and b.state.runtime.status == "ready"
    out = b.ask("a", (4, {"op": "dispose", "discard": True}))[4]
    assert out["ok"]["disposed"] is True and out["ok"]["discarded"] == ["/users/alice/a.txt"]
    assert host.calls.index("write_back", len(host.calls) - 4) < host.calls.index("dispose")
    judged(b.s)


def test_a_lifetime_release_of_an_attached_runtime_is_made_again_at_the_next_command(host):
    b = sandbox(timed=Timed(lifetime_ms=600_000))
    bind(b)
    b.ask("a", (2, run()))
    due = b.state.runtime.ready_ms + 600_000
    at(b, due)
    r = b.state.runtime
    assert (r.status, r.generation, r.backend_id) == ("unallocated", 1, None) and len(host.disposed) == 1
    assert b.ask("a", (3, run()))[3]["ok"]["runtime"] == {"generation": 1, "found": "recreated"}
    judged(b.s)


def test_a_failed_release_is_tried_again_on_a_waits_woke_with_no_other_traffic(host):
    b = sandbox(mode="standalone", spawn=True, timed=Timed(release_retry_ms=60_000))
    b.ask("a", (1, run()))
    host.fails["dispose"] = OSError("busy")
    b.give_back("a")
    assert len(host.calls) and host.calls.count("dispose") == 1 and b.state.release.attempts == 1
    del host.fails["dispose"]
    at(b, b.state.release.next_ms)                    # nothing else arrives: the Wait wakes it
    assert host.calls.count("dispose") == 2 and b.state.release is None and b.state.runtime.status == "disposed"


def test_wait_sync_and_remove_each_run_in_their_own_activation(host):
    b = sandbox()
    bind(b)
    rid = b.ask("a", (2, start(timeout_s=10)))[2]["ok"]["run"]
    host.runs[rid] = "exited"
    b.ask("a", (3, {"op": "status"}))
    host.dirty = True                                 # the copy changed since its last write-back
    b.ask("a", (4, {"op": "dispose"}))
    order = [x for x in steps(b.s, first="CHECK") if x in ("RELEASE", "SYNC", "REMOVE", "ATTACH")]
    tail = order[order.index("RELEASE"):]
    assert tail[:1] == ["RELEASE"] and "REMOVE" in tail and tail.index("SYNC") < tail.index("REMOVE")
    journal = [x for x in steps(b.s, first="CHECK")]
    assert all(journal.count(x) >= 1 for x in ("RELEASE", "SYNC", "REMOVE"))


def test_a_release_with_nothing_unwritten_removes_without_a_write_back(host):
    """sandbox.md C12: ``SYNC`` only for an attached ``rw`` copy with ``unwritten`` changes. A copy already written back,
    or a runtime no longer there (a restore to before an earlier dispose), goes straight to ``REMOVE``: a write-back of
    nothing, or of a copy that is gone, could never succeed and only delays the answer."""
    b = sandbox()
    bind(b)
    b.ask("a", (2, run()))
    n = len(host.written)
    out = b.ask("a", (3, {"op": "dispose"}))[3]
    assert out["ok"]["disposed"] is True and len(host.written) == n and host.calls.count("write_back") == n
    order = [x for x in steps(b.s, first="CHECK") if x in ("RELEASE", "SYNC", "REMOVE", "ATTACH")]
    assert "SYNC" not in order[order.index("RELEASE"):] and "REMOVE" in order[order.index("RELEASE"):]
    judged(b.s)


def test_local_dispose_answers_uncertain_and_hands_over_at_once_with_the_home_deleted(host):
    host.abilities = {**host.abilities, "release": "home"}
    host.proves = "unconfirmed"
    b = sandbox(mode="standalone", policy=Policy(data="disposable"))
    b.ask("a", (1, run()))
    out = b.ask("a", (2, {"op": "dispose"}))[2]
    rel = b.state.release
    assert P.uncertain_call(out) and host.calls.count("dispose") == 1
    assert (rel.phase, rel.home, rel.processes) == ("given_up", "deleted", "unconfirmed")
    assert b.ask("a", (3, {"op": "status"}))[3]["ok"]["runtime"]["release"]["home"] == "deleted"


def test_bwrap_dispose_is_ok_only_once_every_commands_namespace_is_gone(host):
    host.proves = "unconfirmed"                       # a command's namespace not yet proven gone
    b = sandbox(mode="standalone", timed=Timed(release_retry_ms=60_000))
    b.ask("a", (1, run()))
    assert P.uncertain_call(b.ask("a", (2, {"op": "dispose"}))[2])
    host.proves = "ended"
    at(b, b.state.release.next_ms)
    assert b.state.runtime.status == "disposed" and b.state.release is None


def test_each_due_is_woken_by_one_wait_and_a_wait_no_due_needs_is_given_back(host):
    """change 11."""
    b = sandbox(mode="standalone")
    rid = b.ask("a", (1, start(timeout_s=100)))[1]["ok"]["run"]
    due = b.state.commands[rid].started_ms + 100_000 + entelia_sandbox.GRACE_MS
    assert [w.until_ms for w in b.state.waits] == [due]
    host.runs[rid] = "exited"
    b.ask("a", (2, {"op": "status"}))                 # noticed before its due: no due is left
    assert [w.until_ms for w in b.state.waits] == [due]   # kept for the rest of the slice (B5)
    at(b, BASE_MS + b.s.time + timing.SLICE_MS)
    b.ask("a", (3, {"op": "status"}))                 # then given back
    assert b.state.waits == []
    judged(b.s)


def test_ending_gives_back_every_live_wait(host):
    b = sandbox(mode="standalone", spawn=True)
    rid = b.ask("a", (1, start(timeout_s=100)))[1]["ok"]["run"]
    assert b.state.waits
    host.runs[rid] = "exited"
    b.give_back("a")
    b.give_back("b")
    assert b.s.named("std.sandbox") == [] and b.s.named("std.wait") == []


def test_a_sandbox_whose_release_was_handed_over_ends(host):
    """change 13."""
    host.abilities = {**host.abilities, "release": "home"}
    host.proves = "unconfirmed"
    b = sandbox(mode="standalone", spawn=True)
    b.ask("a", (1, run()))
    b.give_back("a")
    assert b.state.release.phase == "given_up"
    b.give_back("b")
    assert b.s.named("std.sandbox") == [] and host.calls.count("dispose") == 1


def test_every_sandbox_step_is_a_sandbox_function():
    """change 14: each control state names a function of ``Sandbox`` itself, none inherited."""
    mine = {k[1]: f for k, f in Sandbox._table.items() if k[0] == "state"}
    assert set(mine) == {"CHECK", "SERVE", "RECOVER", "ADOPT", "WAKE", "ATTACH", "ALLOCATE", "EXECUTE", "OBSERVE",
                         "SYNC", "CANCEL", "SUSPEND", "RELEASE", "REMOVE", "ENDING", "ENDED"}
    for f in mine.values():
        assert f in vars(Sandbox), f                  # defined by the Sandbox, not inherited


def test_no_retry_later_is_left_in_the_sandbox():
    import pathlib
    root = pathlib.Path(entelia_sandbox.__file__).parent
    assert not [p for p in root.rglob("*.py") if "RetryLater" in p.read_text()]


def test_a_recovered_row_of_an_open_run_is_the_call_its_call_id_names(host, effect_ledger):
    """X1 over a recovery (tool.md change 7): the Worker lost during a ``run``, then the ledger; the row ``recover``
    rebuilds from the intent's recorded target (the runtime) is the call its ``call_id`` names."""
    from pathlib import Path
    from test_effect_tools import Lost, recovered_after_loss
    b = sandbox(mode="standalone")
    e = narrow(b)
    host.fails["exec"] = Lost()
    b.send(e, (1, run("x")))
    with pytest.raises(Lost):
        b.s.run()
    row = recovered_after_loss(b, Sandbox(), run("x"), Path(effect_ledger["effect_ledger"]), effect_ledger["system_namespace"])
    assert row["identity"]["target"] == {"runtime": b.state.runtime.id}
