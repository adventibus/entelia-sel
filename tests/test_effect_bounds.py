"""External effects within the Engine's commit limit (programs.md §18, external-effects.md §6): the room
for an operation's outcome is reserved before it starts, whatever it answers can be recorded and
committed, and what is kept of uncertain effects and their resolutions stays bounded."""

from __future__ import annotations

import json
from collections import Counter

import pytest
from entelia_agent import harness
from entelia_agent.resolution import ACKED_KEPT
from entelia_mcp import Mcp, McpState
from entelia_model.protocol import result
from entelia_std import bounds, effects, runtime
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from test_agent import make, service
from test_commit_bounds import Bench, measured
from test_effect_tools import Activation
from test_session_bounds import full, worker  # noqa: F401 — the User executor's configuration

BIG = 250 << 10  # bytes of a result just below its bound


@pytest.fixture
def tool(effect_ledger, monkeypatch, worker):  # noqa: F811
    """An MCP Tool whose server answers ``says[n]`` to the input ``{n}``, and counts what it ran."""
    runtime.configure({**runtime.config(), **effect_ledger, "mcp_servers": {"s": {"command": ["true"]}}})
    ran, says = Counter(), {}

    class Client:
        def session(self, server, requests, secret):
            n = requests[0]["params"]["arguments"]["n"]
            ran[n] += 1
            return [{"result": says.get(n, {"content": [{"type": "text", "text": "t" * BIG}]})}]
    monkeypatch.setattr("entelia_mcp.connect", lambda *a, **k: (Client(), None))
    monkeypatch.setattr("entelia_mcp.credentials.resolve", lambda *a, **k: "s")
    monkeypatch.setattr(runtime, "_invoked", {})

    def bench(effect: str, callers: int = 1, **state) -> Bench:
        b = Bench(Mcp(), McpState(server="s", effect=effect, **state), callers)
        monkeypatch.setattr(runtime, "current", lambda: Activation(7, b.n))
        return b
    return bench, says, ran, Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"])


def invoke(n: int, **more) -> dict:
    return {"op": "invoke", "operation": "t", "input": {"n": n, **more}}


def size(b: Bench) -> int:
    return bounds.weight(b.p.typed_state(b.s))


@pytest.mark.parametrize("effect", ["nonrepeatable", "idempotent"])
def test_every_operation_that_starts_has_room_for_its_outcome(tool, effect):
    """Thirty callers at once, each with a small request and a large result: no more start than the
    state has room for, and the rest are served once results are released."""
    bench, _, ran, ledger = tool
    b = bench(effect, 30)
    for i in range(30):
        b.put(i, P.Call(1, invoke(i)))
    for _ in range(30):
        b.settle()
        assert size(b) <= bounds.state()
        assert sum(r["state"] == "finished" for r in ledger.rows()) == sum(ran.values())
        done = [i for i in range(30) if b.replies(i)]
        assert b.s is not None and len(done) == sum(ran.values()), "what ran is answered"
        if len(done) == 30:
            break
        for i in done:
            b.put(i, P.Release(2))
    assert len(done) == 30 and set(ran.values()) == {1}


def test_a_call_with_no_room_for_its_outcome_is_not_started(tool):
    """The state is full of what may not go (uncertain effects): the call is not read, so nothing is
    reserved or invoked; with the room, the same call runs."""
    bench, _, ran, ledger = tool
    kept = {"via": P.ref(Bench(Mcp(), None, 1).ends[0]), "req": invoke(0, pad="p" * (100 << 10)), "st": "uncertain", "out": None, "x": 1}
    b = bench("nonrepeatable", record=[{**kept, "key": 1000 + k} for k in range(26)])
    b.put(0, P.Call(1, invoke(1)))
    b.settle()
    assert not ran and list(ledger.rows()) == [] and b.replies(0) == {} and len(b.incoming[b.ends[0]]) == 1
    b.s.record = b.s.record[:20]
    b.settle()
    assert ran == {1: 1} and P.outcome(b.replies(0)[1]) == "ok"


@pytest.mark.parametrize("effect", ["nonrepeatable", "idempotent"])
def test_a_result_above_its_bound_is_recorded_whole_by_digest_and_told_cut(tool, effect):
    """``result_too_large`` never hides an effect: the ledger has it ``finished`` with the digest and the
    size of the whole result, the Tool records and answers ``ok`` cut, and nothing is uncertain or
    invoked again, also for a state from before."""
    bench, says, ran, ledger = tool
    says[1] = {"content": [{"type": "text", "text": "t" * (2 << 20)}]}
    b = bench(effect)
    b.put(0, P.Call(1, invoke(1)))
    b.settle()
    out = b.replies(0)[1]
    assert P.outcome(out) == "ok" and out["ok"]["bytes"] > 2 << 20 and b.s.record[0]["st"] == "done"
    [row] = ledger.rows()
    assert row["state"] == "finished" and [r[0] for r in row["results"]] == ["done"] and row["body"] is None
    assert row["result"] == {k: effects.bounded(P.ok({"content": ["t" * (2 << 20)]}))[k] for k in ("digest", "size")} and row["result"]["size"] > 2 << 20
    assert not effects.repeatable(row, effects.now_ms()) or effect == "idempotent"
    if effect == "nonrepeatable":  # restored to before the call: it may have taken effect, so it is never run again
        again = bench(effect)
        monkey = Activation(8, 1)
        runtime.current = lambda: monkey
        again.put(0, P.Call(1, invoke(1)))
        again.settle()
        assert ran == {1: 1} and P.outcome(again.replies(0)[1]) == "uncertain"


def nested(n: int) -> list:
    v: list = []
    for _ in range(n - 1):
        v = [v]
    return v


def endless() -> list:
    v: list = []
    v += [v, v]
    return v


class Unwritable:
    def __repr__(self) -> str:
        raise RuntimeError("no text")


ODD = {"nan": {"v": float("nan")}, "surrogate": {"v": "\ud800"}, "set": {"v": {1, 2}}, "a key": {1: 2}, "unwritable": Unwritable(),
       "65 deep": nested(bounds.DEPTH), "1000 deep": nested(1000), "100000 deep": nested(100_000), "endless": endless(),
       "a large integer": 10 ** 5000}


@pytest.mark.parametrize("effect", ["nonrepeatable", "idempotent"])
@pytest.mark.parametrize("odd", ODD.values(), ids=ODD)
def test_a_result_that_no_commit_can_hold_is_recorded_all_the_same(tool, odd, effect, monkeypatch):
    bench, says, ran, ledger = tool
    monkeypatch.setattr(Mcp, "invoke", lambda self, s, job: ran.update([1]) or P.ok(odd))
    b = bench(effect)
    b.put(0, P.Call(1, invoke(1)))
    b.settle()
    assert P.outcome(b.replies(0)[1]) == "ok" and "truncated" in b.replies(0)[1]["ok"]
    [row] = ledger.rows()
    assert row["state"] == "finished" and [r[0] for r in row["results"]] == ["done"] and ran == {1: 1}


@pytest.mark.parametrize("odd", ODD.values(), ids=ODD)
def test_what_a_call_said_is_told_and_recorded_whatever_it_said_it_with(tool, odd, monkeypatch):
    """``uncertain`` and a refusal too; and what is no answer at all is an invocation that failed."""
    bench, says, ran, ledger = tool
    said = iter([{"uncertain": odd}, {"refused": odd}, odd])
    monkeypatch.setattr(Mcp, "invoke", lambda self, s, job: next(said))
    b = bench("nonrepeatable")
    for key in (1, 2, 3):
        b.put(0, P.Call(key, invoke(key)))
    b.settle()
    rows = {r["identity"]["key"]: r for r in ledger.rows()}
    assert b.replies(0)[1] == P.uncertain(rows[1]["call_id"]) and P.outcome(b.replies(0)[2]) == "refused"
    assert b.replies(0)[3] == P.uncertain(rows[3]["call_id"])
    assert [(rows[k]["state"], rows[k]["results"][-1][0]) for k in (1, 2, 3)] \
        == [("finished", "uncertain"), ("finished", "done"), ("failed", "uncertain")]


def test_a_results_numbers_are_kept_as_they_came(tool, monkeypatch):
    """By the ledger too, so what an operator or a ``happened`` shows is what the service said."""
    bench, _, _, ledger = tool
    came = {"at": {"$number": "0.50"}, "large": {"$number": "1e400"}, "own": 0.1}
    carried = {**came, "own": {"$number": "0.1"}}
    said = iter([P.ok(came), {"uncertain": came}])
    monkeypatch.setattr(Mcp, "invoke", lambda self, s, job: next(said))
    b = bench("nonrepeatable")
    for key in (1, 2):
        b.put(0, P.Call(key, invoke(key)))
    b.settle()
    done, unsure = sorted(ledger.rows(), key=lambda r: r["identity"]["key"])
    assert b.replies(0)[1] == json.loads(done["body"]) == P.ok(carried)
    assert done["result"]["digest"] == effects.sha256(P.ok(carried))
    b.put(0, P.Call(3, {"op": "check_effect", "call_id": unsure["call_id"], "disposition": "happened"}))
    b.settle()
    assert b.replies(0)[3]["ok"]["result"] == {"uncertain": carried}


def test_what_the_tool_says_survives_the_cut():
    big = "b" * (1 << 20)
    assert bounds.fit({"uncertain": {"detail": big}}, 1 << 10, ran=True) == P.UNCERTAIN
    said = bounds.fit(P.refused("no such table: " + big), 4 << 10, ran=True)
    assert said["refused"].startswith('{"refused": "no such table') and bounds.size(said) < 1 << 10
    assert bounds.fit(P.ok(big), 1 << 10, ran=False)["refused"].startswith("result_too_large")


def test_what_is_asked_about_an_effect_fits_whatever_its_result_was(tool, monkeypatch):
    """``check_effect`` for ``happened`` shows what the ledger kept, cut to what an answer can carry;
    a resolution above its bound is refused before it is recorded."""
    bench, _, _, ledger = tool
    monkeypatch.setattr(Mcp, "invoke", lambda self, s, job: {"uncertain": {"half": 0.5, "text": "r" * (60 << 10)}})
    b = bench("nonrepeatable")
    b.put(0, P.Call(1, invoke(1)))
    b.settle()
    [row] = ledger.rows()
    assert b.replies(0)[1] == P.uncertain(row["call_id"]) and len(row["body"]) > 60 << 10
    b.put(0, P.Call(2, {"op": "check_effect", "call_id": row["call_id"], "disposition": "happened"}))
    b.settle()
    got = b.replies(0)[2]["ok"]
    assert got["allowed"] and "rrr" in got["result"]["truncated"] and bounds.size(got) < bounds.RESOLUTION
    long = {"resolution_id": "r", "disposition": "happened", "note": "n" * bounds.RESOLUTION}
    b.put(0, P.Call(3, {"op": "record_resolution", "call_id": row["call_id"], "resolution": long}))
    b.settle()
    assert b.replies(0)[3] == P.refused("bad_request") and ledger.row(row["call_id"])["resolution"] is None


# ---- the Agent and the session ----------------------------------------------------------------------------

WIDE = "\x01" * 1024  # the longest evidence or note, at its largest encoding


def uncertain_agent(effects_: int, chars: int):
    """An Agent whose every command is uncertain, asked for ``effects_`` of them in one turn."""
    runs = []

    def script(req: dict) -> dict:
        if req["messages"][-1]["role"] == "tool":
            return result("e" * (200 << 10)) if len(runs) >= effects_ or len(runs) == script.before else more()
        return more()

    def more() -> dict:
        script.before = len(runs)
        return result(calls=[{"id": f"x{len(runs)}-{j}", "name": "sandbox__run",
                              "input": {"argv": ["rm", str(len(runs) + j), "a" * chars]}} for j in range(4)])
    script.before = -1

    def answers(req: dict):
        if req["op"] == "run":
            runs.append(req)
            return P.uncertain(f"{len(runs):064}")
        if req["op"] == "check_effect":
            return P.ok({"allowed": True, "basis": "statement", "at": 1, "result": {"text": "r" * (8 << 10)}})
        return P.ok({"recorded": req["resolution"]["resolution_id"]})
    sim = make(script, limits={"uncertain": 1_000_000, "turn_tool_calls": 1_000_000})
    sim.answer["sandbox"] = service(answers)
    return sim, runs


def test_an_answer_names_every_uncertain_effect_within_its_bound():
    """As many uncertain effects as an Agent may have, with a long answer: the answer names each, the
    request only where it fits, and the session's list of them fits beside it."""
    sim, runs = uncertain_agent(400, 2000)
    sim.user(1, {"op": "message", "text": "go"})
    sim.settle(5000)
    out = sim.replies[-1]["out"]
    told = out["ok"]["uncertain"]
    assert len(runs) >= 64 and len(sim.s.uncertain) == len(runs)
    assert len(runs) * harness.REFERENCE <= bounds.answer() // 5, "none started beyond what an answer can name"
    assert {u["call_id"] for u in told} == {u["call_id"] for u in sim.s.uncertain}
    assert bounds.size(out) <= bounds.answer() and 0 < sum("req" in u for u in told) < len(told)
    measured(sim)

    from entelia_session.user import answer_most, note_uncertain
    r = {"op": "message", "status": "dispatched", "conversation": "alloc.1.2.3", "out": out}
    s = type("S", (), {"effects": []})()
    note_uncertain(s, r, answer_most(r), out)
    assert {e["call_id"] for e in s.effects} == {u["call_id"] for u in told}
    assert bounds.size(out) + bounds.size(s.effects) <= answer_most(r) + bounds.SMALL


def test_resolutions_do_not_fill_the_agent():
    """Every uncertain effect resolved at once, with the longest texts: each is decided, the commits
    fit, and what stays of a settled one is small, for the last ``ACKED_KEPT`` only."""
    sim, runs = uncertain_agent(200, 10)
    sim.user(1, {"op": "message", "text": "go"})
    sim.settle(5000)
    known = [u["call_id"] for u in sim.s.uncertain]
    before = bounds.size(sim.s.to_value())
    for k, call_id in enumerate(known):
        sim.user(10 + k, {"op": "resolve", "call_id": call_id, "disposition": "happened", "by": "alice", "under": "principal",
                          "evidence": WIDE, "note": WIDE})
    sim.settle(5000)
    outs = {r["key"]: r["out"] for r in sim.replies}
    assert all(outs[10 + k]["ok"]["resolution"]["evidence"] == WIDE for k in range(len(known)))
    assert sim.s.uncertain == [] and {r["st"] for r in sim.s.resolutions} == {"acked"}
    assert len(sim.s.resolutions) == min(len(known), ACKED_KEPT) and bounds.size(sim.s.resolutions) < ACKED_KEPT << 10
    assert bounds.size(sim.s.to_value()) < before + (300 << 10)
    measured(sim)


def test_a_session_lists_the_effects_of_an_answer_it_could_not_keep(worker):  # noqa: F811
    """``result_too_large`` at the session: the Agent's turn ran and may have changed anything. Its answer
    is not kept; the uncertain effects it named are, so they can be resolved."""
    w = full()
    n = w.send("message", conversation="c1", text="hi")
    named = [{"tool": "sandbox", "req": {"op": "run", "argv": ["a" * 400]}, "call_id": f"{k:064}"} for k in range(60)]
    w.finish(said=P.ok({"text": "z" * (200 << 10), "uncertain": named}))
    assert w.told(n)["result"] == P.refused("result_too_large")
    assert [e["call_id"] for e in w.u.effects] == [u["call_id"] for u in named]
    assert w.violations() == []


def test_a_resolution_with_the_longest_texts_is_kept_by_the_session(worker, monkeypatch):  # noqa: F811
    from test_session_bounds import ALLOWED, CTRL
    runtime.configure({**runtime.config(), "policy": {"allow": {**ALLOWED, "alice": [*ALLOWED["alice"], "session:resolve"]}}})
    w = full()
    w.send("message", conversation="c1", text="hi")
    w.finish(said=P.ok({"text": "ok", "uncertain": [{"tool": "t", "req": {}, "call_id": "c" * 64}]}))
    k = w.send("resolve", CTRL, conversation="c1", call_id="c" * 64, disposition="happened", evidence=WIDE, note=WIDE)
    w.settle()
    assert "sha256" in w.u.requests[str(k)]["resolve"]["evidence"], "held once, in the outstanding call"
    said = {"resolution": {"resolution_id": "r" * 64, "call_id": "c" * 64, "disposition": "happened", "by": "alice", "evidence": WIDE, "note": WIDE}}
    w.finish(said=P.ok(said))
    assert w.told(k)["result"] == P.ok(said) and w.u.effects == []
    assert json.dumps(said)
