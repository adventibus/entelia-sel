"""Effects of unknown outcome at an Agent's end (agent.md I.8.2, II.5.7; decisions B3, B4, B5 of 26–28 December): the
last answer names them and transfers their resolvers to exactly one party; the Agent never gives a resolver back to its
Tool and does not end while one is still its own. On the program alone (``test_agent.Sim``)."""

from __future__ import annotations

from collections import Counter
from typing import Any

from entelia_agent import Phase, harness
from entelia_agent import agent as agent_module
from entelia_model.protocol import result
from entelia_std import protocol as P

from test_agent import AUTH, MCP, U, Sim, World, calling, make, said, service


def uncertain(sim: Sim, world: World) -> list:
    """Every MCP call's outcome is unknown; a resolver is a new channel."""
    ends: list = []
    calls = iter(range(1, 1000))

    def mcp(req: dict) -> Any:
        if req["op"] == "invoke":
            return P.uncertain(f"call-{next(calls)}")
        if req["op"] == "resolver":
            ends.append(sim.give("resolver"))
            return P.ok({"ep": P.ref(ends[-1])})
        return world.mcp(req)
    sim.answer["mcp"] = service(mcp)
    return ends


def test_a_task_answer_names_its_unknown_effects_and_carries_their_resolvers():
    world = World(calling(("mcp__word_stats", {"text": "a"})))
    sim = make(world.script, world, ends={"mcp": MCP, "auth": AUTH})
    ends = uncertain(sim, world)
    sim.call(1, {"op": "task", "text": "go"})
    sim.settle()
    out = said(sim, 1)
    assert out["unknown"] == [{"call_id": "call-1", "what": out["unknown"][0]["what"]}]
    assert out["resolvers"] == [{"ep": P.ref(ends[0]), "calls": ["call-1"]}]
    assert ("user", ends[0]) in sim.transferred and ("mcp", ends[0]) not in sim.transferred   # never back to the Tool
    assert sim.s.phase is Phase.ENDED


def test_a_stop_then_close_of_a_long_conversation_gives_the_resolvers_with_the_close_answer():
    world = World(calling(("mcp__word_stats", {"text": "a"})))
    sim = make(world.script, world, ends={"mcp": MCP, "auth": AUTH})
    ends = uncertain(sim, world)
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    assert said(sim, 1)["unknown"][0]["call_id"] == "call-1" and "resolvers" not in said(sim, 1)
    sim.deliver(U, P.Stop())
    sim.call(2, {"op": "close"})
    sim.settle()
    out = said(sim, 2)
    assert out["resolvers"] == [{"ep": P.ref(ends[0]), "calls": ["call-1"]}]
    [(_, ended)] = [x for x in sim.notices if x[1]["p"] == "ended"]
    assert ended["resolvers"] is None and ended["unknown"][0]["call_id"] == "call-1"


def test_handover_creator_the_heir_gone_and_the_rest_goes_to_the_creators_end():
    world = World(calling(("mcp__word_stats", {"text": "a"}), ("mcp__word_stats", {"text": "b"})))
    sim = make(world.script, world, ends={"mcp": MCP, "auth": AUTH}, handover="creator")
    ends = uncertain(sim, world)
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    asker = sim.give("caller")
    sim.s.rights[asker] = ["manage"]
    sim.call(2, {"op": "close"}, via=asker)
    sim.step()
    del sim.incoming[asker]                 # the closer is gone before its answer
    sim.settle()
    handed = [m for to, m in sim.notices if m["p"] == "handover"]
    assert len(handed) == 1 and sorted(c for r in handed[0]["resolvers"] for c in r["calls"]) == ["call-1", "call-2"]
    assert all(("mcp", e) not in sim.transferred for e in ends) and sim.s.phase is Phase.ENDED
    assert Counter(to for to, m in sim.notices if m["p"] == "handover") == Counter({"user": 1})


# ---- Auth calls: their class from ``describe``, an ``uncertain`` kept (change 7) ----------------------------------


def credentialed(acquire: Any) -> tuple[World, Sim]:
    """An MCP tool that takes a credential (``MCP_LISTING``); ``acquire(req)`` answers Auth's ``acquireCredential``
    (``None``: held); a ``resolver`` is a new channel."""
    world = World(calling(("mcp__word_stats", {"text": "a"})))
    sim = make(world.script, world, ends={"mcp": MCP, "auth": AUTH})

    def auth(req: dict) -> Any:
        if req["op"] == "resolver":
            return P.ok({"ep": P.ref(sim.give("resolver"))})
        return acquire(req) if req["op"] == "acquireCredential" else world.auth(req)
    sim.answer["auth"] = service(auth)
    return world, sim


def results(sim: Sim) -> list:
    return [e["content"] for e in sim.s.events if e["kind"] == "result"]


def acquired(sim: Sim) -> int:
    return sum(1 for n, r in sim.sent if n == "auth" and r["op"] == "acquireCredential")


def test_an_uncertain_credential_is_an_unsettled_entry_with_its_resolver():
    _, sim = credentialed(lambda req: P.uncertain("cred-1"))
    sim.call(1, {"op": "task", "text": "go"})
    sim.settle()
    assert results(sim) == [P.refused("no_credential: uncertain")] and "invoke" not in sim.ops("mcp")
    out = said(sim, 1)
    assert out["unknown"][0]["call_id"] == "cred-1" and out["unknown"][0]["what"]["tool"] == "auth"
    assert out["resolvers"][0]["calls"] == ["cred-1"] and "resolver" in sim.ops("auth")
    assert sim.s.unsettled == [] or all(u.given for u in sim.s.unsettled)
    assert sim.s.phase is Phase.ENDED


def test_an_open_credential_effect_is_not_repeated():
    """I.6.3: while the same Auth call's effect is open, the Agent does not ask it again."""
    _, sim = credentialed(lambda req: P.uncertain("cred-1"))
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    sim.call(2, {"op": "message", "text": "again"})
    sim.settle()
    assert results(sim) == [P.refused("no_credential: uncertain"), P.refused("uncertain_not_repeated")]
    assert acquired(sim) == 1 and len(sim.s.unsettled) == 1


def test_worker_lost_between_the_credential_commits_changes_nothing():
    def run(recover: bool) -> Sim:
        _, sim = credentialed(lambda req: P.uncertain("cred-1"))
        sim.recover = sim.twice = recover
        sim.call(1, {"op": "message", "text": "go"})
        sim.settle()
        sim.call(2, {"op": "close"})
        sim.settle()
        return sim
    plain, again = run(False), run(True)

    def outs(sim: Sim) -> list:                     # a resolver's end is a fresh channel in each run: its name aside
        return [{**r["out"], "ok": {**r["out"]["ok"], "resolvers": [x["calls"] for x in r["out"]["ok"].get("resolvers", [])]}}
                if "ok" in r["out"] else r["out"] for r in sim.replies]
    assert again.sent == plain.sent and outs(again) == outs(plain)
    assert again.s.phase is plain.s.phase is Phase.ENDED


def held_credential(monkeypatch: Any) -> tuple[World, Sim, list]:
    clock = [10_000_000]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    world, sim = credentialed(lambda req: None)
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    clock[0] += 600_000
    sim.settle()
    assert results(sim) == [P.refused("no_credential: no_answer")]
    return world, sim, clock


def test_a_late_credential_reference_is_kept(monkeypatch):
    world, sim, _ = held_credential(monkeypatch)
    sim.answer["auth"] = service(world.auth)
    sim.release()
    sim.settle()
    bid = sim.s.active_bindings["auth"]
    assert sim.s.credentials["mcp "] == {"ref": "c1", "principal": "alice", "binding": bid}
    sim.call(2, {"op": "message", "text": "again"})
    sim.settle()
    assert acquired(sim) == 1 and [r.get("cred") for n, r in sim.sent if n == "mcp" and r["op"] == "invoke"] == ["c1"]


def test_a_late_credential_keeps_the_principal_and_binding_it_was_asked_under(monkeypatch):
    """README §8c: a late reference is kept for the principal and ``auth`` binding of its send, never for the binding
    active at the answer; a work under the new binding asks that one."""
    world, sim, _ = held_credential(monkeypatch)
    old = sim.s.active_bindings["auth"]
    other = sim.give("auth2")
    sim.answer["auth2"] = service(lambda req: P.ok({"principal": "bob", "grants": None}) if req["op"] == "describe"
                                  else P.ok({"cred": "b1", "resource": "mcp", "scope": None, "expires_at": 0}))
    sim.call(2, {"op": "configure", "bindings": {"auth": P.ref(other)}})
    sim.settle()
    sim.answer["auth"] = service(world.auth)
    sim.release()
    sim.settle()
    assert sim.s.credentials["mcp "] == {"ref": "c1", "principal": "alice", "binding": old}
    assert harness.credential(sim.s, "mcp", None) is None                       # not the active binding's
    sim.call(3, {"op": "message", "text": "again"})
    sim.settle()
    assert ("auth2", {"op": "acquireCredential", "resource": "mcp"}) in sim.sent
    assert [r.get("cred") for n, r in sim.sent if n == "mcp" and r["op"] == "invoke"] == ["b1"]


# ---- late answers read against what was sent (change 13) ---------------------------------------------------------


def test_a_late_uncertain_infer_is_judged_by_the_model_it_went_to(monkeypatch):
    """T21: whether a late ``uncertain`` may carry an effect is the class of the Model it was sent to, not of the one
    bound when it comes."""
    for sent_to, now, kept in (("write", "read", True), ("read", "write", False)):
        clock = [10_000_000]
        monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
        world = World(lambda req: result("x"), model_class=sent_to)
        sim = make(world.script, world, ends={})
        sim.answer["model"] = service(lambda req: world.model(req) if req["op"] == "describe" else None)
        sim.call(1, {"op": "message", "text": "hi"})
        sim.settle()
        first = sim.s.active_bindings["model"]
        clock[0] += 600_000
        sim.settle()
        assert said(sim, 1)["status"] == "failed"
        other = sim.give("model2")
        sim.answer["model2"] = service(lambda req, c=now: P.ok({**world.model({"op": "describe"})["ok"],
                                                               "effects": {"class": c}}))
        sim.call(2, {"op": "configure", "bindings": {"model": P.ref(other)}})
        sim.settle()
        sim.answer["model"] = service(lambda req: P.uncertain("inf-1"))
        sim.release()
        sim.settle()
        assert [(u.binding, u.call_id) for u in sim.s.unsettled] == ([(first, "inf-1")] if kept else []), sent_to


def test_a_late_tool_result_is_read_with_the_entry_its_inference_showed(monkeypatch):
    """H43 reads ``stop``, ``files`` and ``answer`` from the entry recorded with the call (``sent.entry``), not from the
    tool table at the answer: an MCP ``error`` answer is an error by the entry it was sent under."""
    clock = [10_000_000]
    monkeypatch.setattr(agent_module, "now_ms", lambda: clock[0])
    world = World(calling(("mcp__word_stats", {"text": "a"})))
    sim = make(world.script, world, ends={"mcp": MCP, "auth": AUTH})
    sim.answer["mcp"] = service(lambda req: None if req["op"] == "invoke" else world.mcp(req))
    sim.call(1, {"op": "message", "text": "go"})
    sim.settle()
    [(k, p)] = [(k, p) for k, p in sim.s.pending.items() if p.purpose == "invoke"]
    assert p.sent.entry == {"answer": "content"}
    clock[0] += 600_000
    sim.settle()
    row = sim.s.tool_table["mcp__word_stats"]
    row.entry = {k: v for k, v in row.entry.items() if k != "answer"}          # a later listing: another entry
    sim.answer["mcp"] = service(lambda req: P.ok({"content": [{"type": "text", "text": "boom"}], "error": True}))
    sim.release()
    sim.settle()
    last = sim.s.events[-1]
    assert last["kind"] == "result" and last.get("late") is True and last.get("error") is True
