"""examples/compositions: executors that use the standard services with no Agent, on the real programs in one process.
Each scenario runs undisturbed, then once for every commit with the Worker dying right after it."""
import json
import sys
from pathlib import Path

import pytest
from entelia import codec
from entelia.budget import Budget
from entelia.testing.system import Crash, System
from entelia_auth import Auth, AuthState, Bound, Grant
from entelia_conformance import checks
from entelia_conformance.contracts import checked
from entelia_mcp import Bound as McpBound, Mcp, McpState
from entelia_model import Model, ModelState
from entelia_sandbox import Runtime, Sandbox, SandboxState
from entelia_std import bounds, effects, effects_admin, protocol as P, runtime
from entelia_workspace import EffectClass, Scope, Workspace, WorkspaceState, targets
from entelia_workspace.storage import LocalStorage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples" / "compositions"))
from analyst import Analyst, AnalystState  # noqa: E402
from script_runner import RunnerState, ScriptRunner  # noqa: E402
from word_count import WordCount, WordCountState  # noqa: E402

HERE = Path(__file__).resolve().parent


POLICY = {"alice": ["credential:mcp"]}


@pytest.fixture
def world(tmp_path):
    """Makes a new world for a run: storage, a secret, the policy, an MCP server and an effect ledger. One for each run,
    because a ledger never lets the same call happen again."""
    old, made = dict(runtime.config()), []

    def fresh() -> Path:
        d = tmp_path / str(len(made))
        made.append(d)
        home = d / "files/users/a"
        home.mkdir(parents=True)
        for n in "xy":
            (home / f"{n}.txt").write_text(f"text {n}")
        (d / "secrets.json").write_text(json.dumps({"mcp": "s3cret"}))
        (d / "vault").mkdir()
        cfg = {"effect_ledger": str(d / "e.sqlite"), "system_namespace": effects.new_namespace(),
               "storage": {"r": str(d / "files")}, "sandbox_root": str(d / "sandboxes"), "vault_dir": str(d / "vault"),
               "resource_secrets_file": str(d / "secrets.json"), "policy": {"allow": POLICY},
               "mcp_servers": {"tools": {"command": [sys.executable, str(HERE / "mcp_server.py"), str(d / "secrets.json")]}}}
        effects_admin.create(Path(cfg["effect_ledger"]), cfg["system_namespace"])
        runtime.configure(cfg)
        targets.stamp(LocalStorage(cfg), "r")
        return d
    yield fresh
    runtime.configure(old)


class Build:
    def __init__(self, *programs):
        for p in programs:
            p.budget = Budget(bytes=bounds.commit_bytes())
        self.s = System(programs)
        self.s.keep = True

    def put(self, name, program, state, ends):
        self.s.add(name, program, program.State(), ends)
        self.s.executors[name].data = codec.typed(program.type, state.to_value())


def analyst():
    b = Build(Analyst, Workspace, Model)
    (f, fw), (m, mw), (u, a) = (b.s.channel() for _ in range(3))
    # read only, nobody else writes there: the creator's one-writer statement holds, so its reads are repeated after a
    # lost Worker (``idempotent``) rather than said ``uncertain`` (the default ``nonrepeatable``, workspace.md §6.1)
    b.put("files", Workspace, WorkspaceState(resource="r", effect_class=EffectClass.IDEMPOTENT, scopes=[Scope(fw, "/users/a", "r")]), [fw])
    b.put("model", Model, ModelState(), [mw])
    b.put("it", Analyst, AnalystState(files=f, model=m), [f, m, a])
    return b.s, b.s.outside("user", [u]), u


def word_count(principal="alice"):
    b = Build(WordCount, Auth, Mcp)
    (c, cw), (m, mw), (u, a) = (b.s.channel() for _ in range(3))
    b.put("auth", Auth, AuthState(bound=[Bound(cw, principal, [Grant("mcp")])]), [cw])
    b.put("mcp", Mcp, McpState(server="tools", narrowed=[McpBound(mw)]), [mw])    # the end it is made with carries its tools
    b.put("it", WordCount, WordCountState(auth=c, mcp=m), [c, m, a])
    return b.s, b.s.outside("user", [u]), u


def runner():
    b = Build(ScriptRunner, Workspace, Sandbox)
    (f, fw), (w, ww), (x, xw), (u, a) = (b.s.channel() for _ in range(4))
    b.put("files", Workspace, WorkspaceState(resource="r", scopes=[Scope(fw, "/users/a", "rw"), Scope(ww, "/users/a", "rw")]), [fw, ww])
    b.put("box", Sandbox, SandboxState(driver="process", handover=xw, ws=w, runtime=Runtime("sbx-" + "a" * 20)), [w, xw])
    b.put("it", ScriptRunner, RunnerState(files=f, sandbox=x, folder="/users/a"), [f, x, a])
    return b.s, b.s.outside("user", [u]), u


def conforms(s) -> None:
    """Every committed state, under every contract SEL's services declare."""
    h = [checks.Snapshot(x) for x in s.history]
    bad = checked(h, s.records, lambda who, action: action in POLICY.get(who, []))[0] + checks.member_records(h) \
        + checks.acyclic(h) + checks.declared_contracts(h)
    assert bad == []


def play(build, *requests, crash=None):
    s, me, u = build()
    s.crash_at = crash
    for k, req in enumerate(requests, 1):
        me.send(u, P.Call(k, req))
    while True:
        try:
            s.run()
            break
        except Crash:
            pass
    conforms(s)
    return s, {m.key: m.out for m in me.read(P.Reply, u)}


def test_documents_are_analysed_in_parallel_within_the_scope(world):
    asks = [{"op": "analyse", "path": p} for p in ("/users/a/x.txt", "/users/a/y.txt", "/users/b/z.txt")] + [{"op": "analyse"}]
    world()
    s, out = play(analyst, *asks)
    assert "text x" in out[1]["ok"]["summary"] and "text y" in out[2]["ok"]["summary"]
    assert out[3]["refused"].startswith("read: ") and "out_of_scope" in out[3]["refused"] and out[4] == P.refused("bad_request")
    for c in range(1, len(s.journal) + 1):
        world()
        assert play(analyst, *asks, crash=c)[1] == out


def test_an_outside_tool_is_called_with_a_reference_and_never_twice(world):
    asks = [{"op": "count", "text": "one two three"}, {"op": "count", "text": "four"}]
    world()
    s, out = play(word_count, *asks)
    assert out == {k: P.ok({"content": [{"type": "text", "text": f"words: {n}"}], "error": False}) for k, n in ((1, 3), (2, 1))}
    assert not any("s3cret" in repr(x) for x in s.history)
    unknown = 0
    for c in range(1, len(s.journal) + 1):
        log = world() / "mcp.log"
        got = play(word_count, *asks, crash=c)[1]
        assert all(got[k] in (out[k], P.UNCERTAIN) for k in out), (c, got)
        unknown += P.UNCERTAIN in got.values()
        assert not log.exists() or len(log.read_text().splitlines()) <= 2       # one call at most for each request
    assert unknown                                          # a Worker lost around a call: said, not hidden


def test_a_principal_without_the_right_is_refused_before_anything_is_sent(world):
    d = world()
    _, out = play(lambda: word_count("bob"), {"op": "count", "text": "x"})
    assert out == {1: P.refused("credential: not_allowed")} and not (d / "mcp.log").exists()


def test_a_script_runs_over_the_workspaces_files_and_never_twice(world):
    asks = [{"op": "run", "script": "echo a >> /RAN; cat x.txt y.txt > both", "output": "both"},
            {"op": "run", "script": "echo b >> /RAN; exit 3", "output": "nothing"}]

    def once(crash=None):
        d = world()
        s, got = play(runner, *({**a, "script": a["script"].replace("/RAN", str(d / "ran"))} for a in asks), crash=crash)
        return d, s, got, (d / "ran").read_text() if (d / "ran").exists() else ""

    d, s, out, ran = once()
    assert out == {1: P.ok({"exit": 0, "output": "text xtext y"}), 2: P.ok({"exit": 3, "output": None})}
    assert (d / "files/users/a/both").read_text() == "text xtext y" and sorted(ran.split()) == ["a", "b"]
    unknown = 0
    for c in range(1, len(s.journal) + 1):
        _, _, got, ran = once(c)
        assert all(got[k] in (out[k], P.UNCERTAIN) for k in out), (c, got)
        unknown += P.UNCERTAIN in got.values()
        assert ran.count("a") <= 1 and ran.count("b") <= 1, (c, ran)
    assert unknown


def test_today_outcomes_nobody_can_settle_block_their_caller_for_good(world, monkeypatch):
    """The gap of docs/spec/executors §5: as things are, not as they should be. The program passes ``uncertain`` on, as it
    must, and has no way to settle it: from the 65th call on, the Tool refuses it."""
    import entelia_mcp

    class Lost:
        def session(self, server, calls, secret):
            raise ConnectionError("lost after sending")
    world()
    monkeypatch.setattr(entelia_mcp, "connect", lambda server, cfg: (Lost(), None))
    s, me, u = word_count()
    out = {}
    for k in range(1, 71):
        me.send(u, P.Call(k, {"op": "count", "text": str(k)}))
        s.run()
        out |= {m.key: m.out for m in me.read(P.Reply, u)}
        me.send(u, P.Release(k + 1))
        s.run()
    assert all(out[k] == P.UNCERTAIN for k in range(1, 65))
    assert all(out[k] == P.refused("tool: unresolved_effects") for k in range(65, 71))
