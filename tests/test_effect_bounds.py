"""External effects within the Engine's commit limit (programs.md §18, external-effects.md §6): the room
for an operation's outcome is reserved before it starts, whatever it answers can be recorded and
committed, and what is kept of uncertain effects and their resolutions stays bounded."""

from __future__ import annotations

import json
from collections import Counter
from types import SimpleNamespace

import pytest
from entelia import codec
from entelia_agent import harness
from entelia_mcp import Mcp, McpState
from entelia_model.protocol import result
from entelia_std import bounds, effects, runtime
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from entelia_session import lanes
from entelia_session.state import SessionState
from entelia_session.user import UserSession
from test_agent import SB, U, WS, make, service
from test_commit_bounds import Bench, collect, measured, measured_bench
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

    def bench(effect: str, callers: int = 1, record=lambda own: []) -> Bench:
        return measured_bench(Mcp, lambda own: McpState(server="s", effect=effect, ends="open", record=record(own)), callers)
    return bench, says, ran, Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"])


def invoke(n: int, **more) -> dict:
    return {"op": "invoke", "operation": "t", "input": {"n": n, **more}}


@pytest.mark.parametrize("effect", ["nonrepeatable", "idempotent"])
def test_every_operation_that_starts_has_room_for_its_outcome(tool, effect):
    """Thirty callers at once, each with a small request and a large result: no more start than the
    state has room for, and the rest are served once results are released."""
    bench, _, ran, ledger = tool
    b = bench(effect, 30)
    for i, name in enumerate(b.out):
        b.send(name, (1, invoke(i)))
    for _ in range(30):
        done = [n for n, got in collect(b).items() if got]
        assert bounds.size(b.state.to_value()) <= bounds.state()
        assert sum(r["state"] == "finished" for r in ledger.rows()) == sum(ran.values()) == len(done), "what ran is answered"
        if len(done) == 30:
            break
        for n in done:
            b.send(n, P.Release(2))
    assert len(done) == 30 and set(ran.values()) == {1}


def test_a_call_with_no_room_for_its_outcome_is_not_started(tool):
    """The state is full of what may not go (uncertain effects): the call is not read, so nothing is
    reserved or invoked; once some are settled, the same call runs."""
    bench, _, ran, ledger = tool
    unsure = lambda own: [Kept(Job(vars(own)["1"], 1000 + k, invoke(0, pad="p" * (100 << 10))), St.UNCERTAIN, P.UNCERTAIN)  # noqa: E731
                          for k in range(26)]
    b = bench("nonrepeatable", 2, unsure)
    assert b.ask("0", (1, invoke(1))) == {} and not ran and list(ledger.rows()) == []
    assert len(b.s.incoming[b.own["0"]]) == 1
    fewer = b.state
    fewer.record = fewer.record[:20]
    b.s.executors["it"].data, b.s.executors["it"].declared = codec.typed("std.mcp", fewer.to_value()), None
    assert P.outcome(b.ask("0")[1]) == "ok" and ran == {1: 1}


@pytest.mark.parametrize("effect", ["nonrepeatable", "idempotent"])
def test_a_result_above_its_bound_is_recorded_whole_by_digest_and_told_cut(tool, effect):
    """``result_too_large`` never hides an effect: the ledger has it ``finished`` with the digest and the
    size of the whole result, the Tool records and answers ``ok`` cut, and nothing is uncertain or
    invoked again, also for a state from before."""
    bench, says, ran, ledger = tool
    says[1] = {"content": [{"type": "text", "text": "t" * (2 << 20)}]}
    b = bench(effect)
    out = b.ask("0", (1, invoke(1)))[1]
    assert P.outcome(out) == "ok" and out["ok"]["bytes"] > 2 << 20 and b.kept() == [(1, "done")]
    [row] = ledger.rows()
    assert row["state"] == "finished" and [r[0] for r in row["results"]] == ["done"] and row["body"] is None
    assert row["result"] == {k: effects.bounded(P.ok({"content": [{"type": "text", "text": "t" * (2 << 20)}], "error": False}))[k] for k in ("digest", "size")} and row["result"]["size"] > 2 << 20
    assert not effects.repeatable(row, effects.now_ms()) or effect == "idempotent"
    if effect == "nonrepeatable":  # restored to before the call: it may have taken effect, so it is never run again
        assert P.outcome(bench(effect).ask("0", (1, invoke(1)))[1]) == "uncertain" and ran == {1: 1}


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
    out = b.ask("0", (1, invoke(1)))[1]
    assert P.outcome(out) == "ok" and "truncated" in out["ok"]
    [row] = ledger.rows()
    assert row["state"] == "finished" and [r[0] for r in row["results"]] == ["done"] and ran == {1: 1}


@pytest.mark.parametrize("odd", ODD.values(), ids=ODD)
def test_what_a_call_said_is_told_and_recorded_whatever_it_said_it_with(tool, odd, monkeypatch):
    """``uncertain`` and a refusal too; and what is no answer at all is an invocation that failed."""
    bench, says, ran, ledger = tool
    said = iter([{"uncertain": odd}, {"refused": odd}, odd])
    monkeypatch.setattr(Mcp, "invoke", lambda self, s, job: next(said))
    b = bench("nonrepeatable")
    got = {}
    for key in (1, 2, 3):
        got |= b.ask("0", (key, invoke(key)))
    rows = {r["identity"]["key"]: r for r in ledger.rows()}
    assert got[1] == P.uncertain(rows[1]["call_id"]) and P.outcome(got[2]) == "refused"
    assert got[3] == P.uncertain(rows[3]["call_id"])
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
    first, _ = (b.ask("0", (key, invoke(key))) for key in (1, 2))
    done, unsure = sorted(ledger.rows(), key=lambda r: r["identity"]["key"])
    assert first[1] == json.loads(done["body"]) == P.ok(carried)
    assert done["result"]["digest"] == effects.sha256(P.ok(carried))
    assert json.loads(unsure["body"]) == {"uncertain": carried}
    stated = b.ask("0", (3, {"op": "check_effect", "call_id": unsure["call_id"], "disposition": "happened"}))[3]["ok"]
    assert "result" not in stated and stated["kept"] is False   # an ``uncertain`` answer is no result (tool.md §5, C4)


def test_what_the_tool_says_survives_the_cut():
    big = "b" * (1 << 20)
    assert bounds.fit({"uncertain": {"detail": big}}, 1 << 10, ran=True) == P.UNCERTAIN
    said = bounds.fit(P.refused("no such table: " + big), 4 << 10, ran=True)
    assert said["refused"].startswith('{"refused": "no such table') and bounds.size(said) < 1 << 10
    assert bounds.fit(P.ok(big), 1 << 10, ran=False)["refused"].startswith("result_too_large")


def test_what_is_asked_about_an_effect_fits_whatever_its_result_was(tool, monkeypatch):
    """``check_effect`` for ``happened`` shows what the ledger kept of a result the Tool received, cut to what an
    answer can carry; an ``uncertain`` answer is no result (``kept: false``, tool.md §5, C4); a resolution above its
    bound is refused before it is recorded."""
    bench, _, _, ledger = tool
    monkeypatch.setattr(Mcp, "invoke", lambda self, s, job: {"uncertain": {"half": 0.5, "text": "r" * (60 << 10)}})
    b = bench("nonrepeatable")
    out = b.ask("0", (1, invoke(1)))[1]
    [row] = ledger.rows()
    assert out == P.uncertain(row["call_id"]) and len(row["body"]) > 60 << 10
    got = b.ask("0", (2, {"op": "check_effect", "call_id": row["call_id"], "disposition": "happened"}))[2]["ok"]
    assert got["allowed"] and got["kept"] is False and "result" not in got and bounds.size(got) < bounds.RESOLUTION
    received = effects.kept_result({"body": effects.jcs(P.ok({"half": "0.5", "text": "r" * (60 << 10)}))})
    assert "rrr" in received["truncated"] and bounds.size(received) < bounds.RESOLUTION // 2 + bounds.SMALL
    long = {"resolution_id": "r", "disposition": "happened", "note": "n" * bounds.RESOLUTION}
    out = b.ask("0", (3, {"op": "record_resolution", "call_id": row["call_id"], "resolution": long}))
    assert out == {3: P.refused("bad_request")} and ledger.row(row["call_id"])["resolution"] is None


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
    # every call in one turn: its rounds are not compacted (the current turn), so the context has room for them all
    sim = make(script, ends={"workspace": WS, "sandbox": SB},
               limits={"turn_tool_calls": 1_000_000, "context_chars": 1_000_000, "request_chars": 1_000_000})
    world = sim.world  # type: ignore[attr-defined]

    def answers(req: dict):
        if req["op"] == "run":
            runs.append(req)
            return P.uncertain(f"{len(runs):064}")
        if req["op"] == "resolver":
            return P.ok({"ep": P.ref(sim.give("sandbox"))})
        if req["op"] == "check_effect":
            return P.ok({"allowed": True, "basis": "statement", "at": 1, "result": {"text": "r" * (8 << 10)}})
        if req["op"] == "record_resolution":
            return P.ok({"recorded": req["resolution"]["resolution_id"]})
        return world.sandbox(req)
    sim.answer["sandbox"] = service(answers)
    return sim, runs


def test_an_answer_names_every_uncertain_effect_within_its_bound():
    """As many uncertain effects as an Agent may have, with a long answer: none starts beyond the room to keep it
    (II.3.2), the answer names each within its bound, and the session's list of them fits beside it."""
    sim, runs = uncertain_agent(400, 2000)
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle(5000)
    out = sim.out(1)
    told = out["ok"]["unknown"]
    assert 32 <= len(runs) <= harness.UNKNOWN_MAX and len(sim.s.unsettled) == len(runs), "none started beyond the room"
    assert {u["call_id"] for u in told} == {u.call_id for u in sim.s.unsettled}
    assert bounds.size(out) <= bounds.answer() and all("request" in u["what"] for u in told)
    measured(sim)

    most = lanes.reserved("message", True)
    ctx = SimpleNamespace(state=SessionState(), owns=lambda e: False)
    UserSession.note_effects(ctx, "alloc.1.2.3", U, out, most - bounds.size(out))
    assert {e.call_id for e in ctx.state.effects} == {u["call_id"] for u in told}
    assert bounds.size(out) + bounds.size([e.to_value() for e in ctx.state.effects]) <= most + bounds.SMALL


def test_resolutions_do_not_fill_the_agent():
    """Every uncertain effect resolved at once, with the longest texts: each is decided, the commits
    fit, and what stays of a settled one is its call id, for the last 64 only."""
    sim, runs = uncertain_agent(200, 10)
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle(5000)
    known = [u.call_id for u in sim.s.unsettled]
    before = bounds.size(sim.s.to_value())
    for k, call_id in enumerate(known):
        sim.call(10 + k, {"op": "resolve", "call_id": call_id, "disposition": "happened", "by": "alice", "under": "principal",
                          "evidence": WIDE, "note": WIDE})
    for _ in range(len(known)):     # the caller releases the keys answered, as a caller does (H21): records stay bounded
        sim.settle(5000)
        answered = [k for k in range(len(known)) if sim.out(10 + k) is not None]
        below = 10 + next((k for k in range(len(known)) if k not in answered), len(known))
        if len(answered) == len(known):
            break
        sim.deliver(U, P.Release(below))
    assert all(sim.out(10 + k) == P.ok({"resolved": c}) for k, c in enumerate(known))
    assert sim.s.unsettled == [] and len(sim.s.settled) == min(len(known), 64) and set(sim.s.settled) <= set(known)
    assert bounds.size(sim.s.to_value()) < before + (300 << 10)
    measured(sim)


def test_a_session_lists_the_effects_of_an_answer_it_could_not_keep(worker):  # noqa: F811
    """``result_too_large`` at the session: the Agent's turn ran and may have changed anything. Its answer
    is not kept; the unknown effects it named are, so they can be resolved, and the answer says so
    (session.md §5: ``ok {result_too_large, unknown}``)."""
    w = full()
    n = w.send("message", conversation="c1", text="hi")
    named = [{"call_id": f"{k:064}", "what": {"tool": "sandbox", "op": "run", "request": {"argv": ["a" * 400]}}}
             for k in range(60)]
    said = P.ok({"text": "z" * (200 << 10), "unknown": named})
    w.finish(said=said)
    assert w.told(n)["result"] == P.ok({"result_too_large": {"bytes": bounds.size(said)},
                                        "unknown": [{"call_id": u["call_id"], "what": {"tool": "sandbox"}} for u in named]})
    assert [e.call_id for e in w.u.effects] == [u["call_id"] for u in named]
    assert w.violations() == []


def test_a_resolution_with_the_longest_texts_is_kept_by_the_session(worker, monkeypatch):  # noqa: F811
    from test_session_bounds import ALLOWED, CTRL
    runtime.configure({**runtime.config(), "policy": {"allow": {**ALLOWED, "alice": [*ALLOWED["alice"], "session:resolve"]}}})
    w = full()
    w.send("message", conversation="c1", text="hi")
    w.finish(said=P.ok({"text": "ok", "uncertain": [{"tool": "t", "req": {}, "call_id": "c" * 64}]}))
    k = w.send("resolve", CTRL, conversation="c1", call_id="c" * 64, disposition="happened", evidence=WIDE, note=WIDE)
    w.settle()
    assert "sha256" in w.u.requests[str(k)].resolve["evidence"], "held once, in the outstanding call"
    said = {"resolution": {"resolution_id": "r" * 64, "call_id": "c" * 64, "disposition": "happened", "by": "alice", "evidence": WIDE, "note": WIDE}}
    w.finish(said=P.ok(said))
    assert w.told(k)["result"] == P.ok(said) and w.u.effects == []
    assert json.dumps(said)
