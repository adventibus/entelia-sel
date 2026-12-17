import pytest
from entelia.raw import Endpoint
from entelia.testing.system import System, crash_everywhere
from entelia_std import protocol as P
import entelia.packages, registry as R, agent as A, tool as T
from registry import Registry, RegistryState, Entry
from agent import Agent, AgentState
from model import Model, ModelState
from projection import violations
from collections import Counter
from entelia_std import effects, effects_admin, runtime
from pathlib import Path

TYPES = {"std.registry": Registry, "std.agent": Agent, "std.model": Model}

@pytest.fixture(autouse=True)
def types(monkeypatch):
    def payload(t, params):
        return TYPES[t].initial(TYPES[t].State.from_value({**blank(t), **params}))
    def blank(t):
        v = {}
        for n, f in TYPES[t].State.__dataclass_fields__.items():
            pass
        return TYPES[t].State().to_value()
    monkeypatch.setattr(entelia.packages, "initial_payload", payload)
    monkeypatch.setattr(R, "known", lambda t: t in TYPES)

HOME = []
def new_ledger():
    """Each run its own: the calls of two runs of a scenario have the same names."""
    path = HOME[0] / f"effects-{len(HOME)}.sqlite"; HOME.append(path); ns = effects.new_namespace()
    effects_admin.create(path, ns)
    runtime.configure({**runtime.config(), "effect_ledger": str(path), "system_namespace": ns})

@pytest.fixture(autouse=True)
def ledger(tmp_path):
    old = dict(runtime.config()); HOME[:] = [tmp_path]; new_ledger()
    yield
    runtime.configure(old)

MET = Counter()
def judged(s, played=()):
    """``played``: what the test itself does as another executor, and is not judged."""
    """SEL's own contract checkers, from the Lean statements, on the whole history; and nothing at rest owes an answer."""
    bad = violations(s.history, s.records, {p.type: p for p in s.programs.values()}, MET)
    bad = [b for b in bad if not any(x in b for x in played)]
    assert bad == [], bad[:6]
    for n, e in s.executors.items():
        if e.declared is not None and (t := __import__("entelia").codec.decode_typed(e.data)): assert s.state(n).answers == []

CALLS = []
class Files(T.ToolService):
    type = "t.files"; OPS = frozenset({"write", "narrow"}); effect = "nonrepeatable"; LOCAL = frozenset({"narrow"})
    def invoke(self, s, req):
        CALLS.append(req["path"])
        if req["path"].startswith("boom"): raise OSError("gone")
        return P.ok({"written": req["path"]})
    def local(self, ctx, job):
        mine = ctx.duplicate(job.via)
        return P.ok({"ep": P.ref(mine.dual)})

class Ui(T.ToolService):
    type = "t.ui"; OPS = frozenset({"ask"}); effect = "read"
    def invoke(self, s, req): return P.ok({"answer": "yes"})

class Provider(T.ToolService):
    type = "t.provider"; OPS = LOCAL = frozenset({"prov"}); effect = "idempotent"
    def local(self, ctx, job):
        end = ctx.spawn(Agent, lambda me: AgentState(env_from=me))
        ctx.transfer(end, via=job.via)
        return P.ok({"ep": P.ref(end)})

class Script(Model):
    type = "t.script"
    def invoke(self, s, req):
        ms = req["messages"]; at = max(i for i, m in enumerate(ms) if m["role"] == "user")
        first = ms[at]["text"]; n = sum(m["role"] == "tool" for m in ms[at:])
        def calls(*c): return P.ok({"text": "", "calls": [{"id": str(i), "name": a, "input": b} for i, (a, b) in enumerate(c)], "stop": "tool"})
        if first == "two" and n == 0: return calls(("workspace__write", {"path": "a"}), ("workspace__write", {"path": "b"}))
        if first == "sub" and n == 0: return calls(("workspace__write", {"path": "c"}))
        if first == "booms" and n == 0: return calls(*(("workspace__write", {"path": f"boom{i}"}) for i in range(9)))
        if first.startswith("boom") and n == 0: return calls(("workspace__write", {"path": first}))
        if first.startswith("child:") and n == 0: return calls(("agents__delegate", {"task": first[6:], "prefix": "/x", "write": True}))
        if first == "child" and n == 0: return calls(("agents__delegate", {"task": "sub", "prefix": "/x", "write": True}))
        return P.ok({"text": f"done {first} {n}", "calls": [], "stop": "end"})

def drain(o, s):
    return [m.out for m in o.read(P.Reply)]

def build(*texts, approve=(), close=True, files="files"):
    CALLS.clear(); new_ledger()
    s = System([Agent, Registry, Files, Ui, Provider, Script]); s.keep = True
    c = {n: s.channel() for n in ("user", "env", "model", "workspace", "ui", "agents")}
    ops = {"model": [], "workspace": ["write"], "ui": ["ask"], "agents": ["delegate"]}
    s.add("agent", Agent, AgentState(env=c["env"][0], approve=list(approve)), [c["user"][1], c["env"][0]])
    s.add("reg", Registry, RegistryState(table={n: Entry(c[n][0], {"ops": ops[n]}) for n in ops}), [c["env"][1], *(c[n][0] for n in ops)])
    for n, p in (("model", Script), ("workspace", Files), ("ui", Ui), ("agents", Provider)):
        s.add(n, p, p.State(), [c[n][1]])
    s.u = s.outside("user", [c["user"][0]]); s.e = c["user"][0]; s.out = []
    for i, t in enumerate(texts): s.u.send(s.e, P.Call(i, {"op": "message", "text": t}))
    def drive(s):
        s.run(); s.out += drain(s.u, s)
        if close and not getattr(s, "closed", False) and len(s.out) == len(texts):
            s.closed = True
            s.u.send(s.e, P.Call(99, {"op": "close"})); s.run(); s.out += drain(s.u, s)
        elif close: s.run(); s.out += drain(s.u, s)
    return s, drive

@pytest.mark.parametrize("text,answer,calls", [("hello", "done hello 0", []), ("two", "done two 2", ["a", "b"]), ("child", "done child 1", ["c"])])
def test_agent(text, answer, calls):
    def b(): s, b.drive = build(text, approve=["workspace__write"] if text == "two" else []); return s
    def holds(s):
        answered, closed = s.out
        assert answered["ok"]["text"] == answer, s.out
        given = [c for r in closed["ok"].pop("resolvers", []) if P.ep(r["ep"]) in s.u.endpoints for c in r["calls"]]
        assert closed == {"ok": {}}, s.out
        assert sorted(given) == sorted(u["call_id"] for u in answered["ok"].get("uncertain", [])), "each can still be settled, once"
        assert len(CALLS) == len(set(CALLS)) and set(CALLS) <= set(calls), CALLS   # never twice
        told = [c for c in calls if c not in CALLS]
        unsure = s.out[0]['ok'].get('uncertain', [])
        assert {u['path'] for u in unsure} >= set(told), 'a write that was not made is reported done'
        if s.undisturbed: assert sorted(CALLS) == calls and not unsure
        assert s.named("std.agent") == [], s.named("std.agent")
        assert len(s.named("std.registry")) == 1, "a child registry is left"
        assert len(s.state("reg").members) == 0
        judged(s)
    runs = []
    def first(s):
        if not hasattr(s, "undisturbed"): s.undisturbed = s.crash_at is None
        b.drive(s)
    n = crash_everywhere(b, first, holds)
    print(text, n, "commits")

def test_unknown_effect():
    s, d = build("boom", close=False); d(s)
    assert s.out[0]["ok"]["uncertain"], s.out
    assert CALLS == ["boom"]

def test_registry():
    def b():
        s = System([Registry, Model]); s.keep = True; a, c, m = s.channel(), s.channel(), s.channel()
        u2 = s.channel()
        s.add("root", Registry, RegistryState(table={"model": Entry(m[0])}, admins={a[1]}), [a[1], c[1], m[0]])
        s.add("child", Registry, RegistryState(env=c[0]), [u2[1], c[0]])
        s.add("model", Model, ModelState(), [m[1]])
        s.u = s.outside("u", [a[0], u2[0]])
        for i, (e, r) in enumerate([(u2[0], {"op": "resolve", "name": "model", "budget": 1}), (u2[0], {"op": "resolve", "name": "model", "budget": 3}),
            (u2[0], {"op": "resolve", "name": "model", "budget": 0}), (u2[0], {"op": "lookup", "name": "model"}), (u2[0], {"op": "grantAdmin"}),
            (a[0], {"op": "grantAdmin"}), (a[0], {"op": "create", "name": "m2", "type": "std.model", "init": {"model": "echo"}}),
            (a[0], {"op": "list"}), (u2[0], {"op": "nonsense"})]):
            s.u.send(e, P.Call(i, r))
        s.out = {}
        return s
    def drive(s):
        s.run(); s.out |= {m.key: m.out for m in s.u.read(P.Reply)}
        if 0 in s.out and 100 not in s.out:
            s.u.send(P.ep(P.ok_end(s.out[0])), P.Call(100, {"op": "infer", "messages": [{"role": "user", "text": "hello"}]}))
            s.run(); s.out |= {m.key: m.out for m in s.u.read(P.Reply)}
    def holds(s):
        o = s.out
        assert "ok" in o[0] and "ok" in o[1] and "ok" in o[5] and o[6] == {"ok": {}}
        assert o[2] == o[3] == P.refused("not_found") and o[4] == P.refused("not_admin") and o[8] == P.refused("unknown_op")
        assert o[100]["ok"]["text"] == "hello"
        judged(s)
        assert len(s.named("std.model")) == 2 and len(s.state("root").admins) == 2
    print("registry", crash_everywhere(b, drive, holds), "commits")


def test_stop_while_asking_and_strays():
    s, d = build("two", approve=["workspace__*"], close=False)
    del s.executors["ui"]; ui = s.outside("ui", [e for e in s.incoming if e.chan == s.e.chan][:0])
    end = next(iter(s.state("reg").table["ui"].end for _ in [0])).dual
    s.executors["ui"].endpoints.add(end)
    s.run(); a = s.state("agent")
    assert [w.status.value for w in a.work.values()] == ["asked"] * 2 and s.executable() == []   # nothing runs meanwhile
    asks = [(e, m) for e in list(ui.endpoints) for m in ui.read(P.Call, e)]
    s.u.send(s.e, P.Call(5, {"op": "stop"})); s.run()
    out = {m.key: m.out for m in s.u.read(P.Reply)}
    assert out[5] == P.ok({"stopped": True}) and out[0] == P.ok({"text": "stopped"})
    for e, m in asks:                                                    # yes, too late, and twice
        for _ in range(2): ui.send(e, P.Reply(m.key, m.req, P.ok({"answer": "yes"})))
    s.run(); a = s.state("agent")
    assert CALLS == [] and a.work == {} and a.calls == {} and a.strays == 2 and a.phase.value == "idle"

def test_what_a_child_holds():
    s, d = build("child", close=False); seen = []
    run = s.applied
    def applied(act):
        for n in s.named("std.agent"):
            if n != "agent": seen.append({e for e in s.executors[n].endpoints} & s.executors["agent"].endpoints); seen_n.append((len(s.executors[n].endpoints), set(s.state(n).tools)))
        run(act)
    seen_n = []; s.applied = applied; d(s)
    assert not any(seen) and [x for x in seen_n if x[0]][-1][1] == {"workspace", "model"}, seen_n[-5:]
    assert s.named("std.agent") == ["agent"] and len(s.named("std.registry")) == 1

def test_a_tool_repeats_conflicts_and_releases():
    CALLS.clear(); s = System([Files]); a, b = s.channel(); s.add("t", Files, Files.State(), [b]); u = s.outside("u", [a])
    def ask(k, path):
        u.send(a, P.Call(k, {"op": "write", "path": path})); s.run(); return [m.out for m in u.read(P.Reply)]
    assert ask(0, "a") == ask(0, "a") == [P.ok({"written": "a"})] and CALLS == ["a"]
    assert ask(0, "b") == [P.refused("conflict")] and "uncertain" in (u1 := ask(1, "boom"))[0] and u1 == ask(1, "boom") and CALLS == ["a", "boom"]
    u.send(a, P.Release(2)); s.run()
    assert ask(0, "a") == [P.refused("released")] and [k.st.value for k in s.state("t").record] == ["uncertain"]
