"""Effects of unknown outcome at an Agent's end (agent.md I.8.2, II.5.7; decisions B3, B4, B5 of 26–28 December): the
last answer names them and transfers their resolvers to exactly one party; the Agent never gives a resolver back to its
Tool and does not end while one is still its own. On the program alone (``test_agent.Sim``)."""

from __future__ import annotations

from collections import Counter
from typing import Any

from entelia_agent import Phase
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
