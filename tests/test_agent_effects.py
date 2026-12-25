"""Effects of unknown outcome at an Agent's end (agent.md §5.6a): its last answer names them and gives the right to settle
them to one other executor, and it does not end before that one has them all. On the program alone (``test_agent.Sim``)."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from entelia.wire import Endpoint
from entelia_agent import Phase
from entelia_agent.state import Found
from entelia_model.protocol import result
from entelia_std import bounds
from entelia_std import protocol as P

from test_agent import AUTH, ENV, U, WS, Sim, agent, calling, child_end, delegating, fresh, make, registry, service, workspace


class Sandbox:
    """Every command's outcome is unknown. A resolver is a new channel, or refused."""

    def __init__(self, sim: Sim, refuses: bool = False) -> None:
        self.sim, self.refuses, self.n = sim, refuses, 0
        self.given: dict[Endpoint, list[str]] = {}
        sim.answer["sandbox"] = service(self)
        sim.answer["resolver"] = service(lambda req: P.ok({"allowed": True, "basis": "statement", "at": 1}) if req["op"] == "check_effect"
                                         else P.ok({"recorded": "r"}))

    def __call__(self, req: dict) -> dict:
        if req["op"] != "resolver":
            self.n += 1
            return P.uncertain(f"call-{self.n}")
        assert req["rights"] == ["check", "settle"]
        if self.refuses:
            return P.refused("too_many_resolvers")
        end = self.sim.give("resolver")
        self.given[end] = req["calls"]
        return P.ok({"ep": P.ref(end)})


def out_of(sim: Sim, key: int) -> Any:
    return next((r["out"] for r in sim.replies if r["key"] == key), None)


def ended(sim: Sim) -> bool:
    return sim.s.phase is Phase.ENDED and sim.incoming == {}


def test_the_answer_to_close_names_what_is_unsettled_and_gives_the_right_to_settle_it():
    sim = make(calling(("sandbox__run", {"argv": ["a"]}), ("sandbox__run", {"argv": ["b"]})))
    box = Sandbox(sim)
    sim.settle()
    sim.user(1, {"op": "message", "text": "go"})
    sim.settle()
    assert len(out_of(sim, 1)["ok"]["uncertain"]) == 2 and "resolvers" not in out_of(sim, 1)["ok"]
    sim.user(2, {"op": "close"})
    sim.settle()
    [(end, calls)] = box.given.items()
    assert sorted(calls) == ["call-1", "call-2"]
    assert out_of(sim, 2) == P.ok({"resolvers": [{"ep": P.ref(end), "calls": calls}]})      # named before: not again
    assert end not in sim.incoming and ended(sim)


def test_a_tool_that_gives_no_resolver_leaves_them_to_the_operator():
    sim = make(calling(("sandbox__run", {"argv": ["a"]})))
    Sandbox(sim, refuses=True)
    sim.settle()
    sim.user(1, {"op": "task", "text": "go"})
    sim.settle()
    [told] = out_of(sim, 1)["ok"]["uncertain"]
    assert told["call_id"] == "call-1" and not {"resolvers", "more"} & set(out_of(sim, 1)["ok"]) and ended(sim)


def test_a_stopped_one_shot_agent_answers_once_with_what_became_of_everything_it_had_sent():
    sim = make(calling(("sandbox__run", {"argv": ["a"]})), held=("sandbox",))
    held = Sandbox(sim)
    sim.answer["sandbox"] = lambda req, force=False: held(req) if force or req["op"] == "resolver" else None
    sim.settle()
    sim.user(1, {"op": "task", "text": "go"})
    sim.settle()
    sim.user(2, {"op": "stop"})
    sim.settle()
    assert out_of(sim, 2) == P.ok({"stopped": True}) and out_of(sim, 1) is None
    sim.release()
    sim.settle()
    out = out_of(sim, 1)["ok"]
    assert out["text"] == "stopped" and [u["call_id"] for u in out["uncertain"]] == ["call-1"] and len(out["resolvers"]) == 1
    assert ended(sim)


def test_what_does_not_fit_in_the_last_answer_is_asked_for_by_whoever_got_it_and_by_nobody_else(monkeypatch):
    from entelia_agent import effects
    n = {"i": 0}

    def script(req: dict) -> dict:
        n["i"] += 1
        return result("done") if n["i"] > 12 else result(calls=[{"id": f"x{n['i']}", "name": "sandbox__run", "input": {"argv": [str(n["i"])]}}])
    sim = make(script)
    box = Sandbox(sim)
    sim.settle()
    monkeypatch.setattr(effects, "room", lambda: 500)
    other = fresh()
    sim.names[other], sim.incoming[other] = "other", Counter()
    sim.user(1, {"op": "task", "text": "go"})
    sim.settle()
    got, key = [out_of(sim, 1)["ok"]], 1
    assert got[0]["more"] > 0 and sim.s.phase is Phase.CLOSING and not ended(sim)
    sim.deliver(other, P.Call(1, {"op": "unresolved"}))
    sim.settle()
    [refused] = [P.Reply.from_bytes(m) for c in sim.commits for st in c.steps if type(st).__name__ == "Write" and st.ep == other
                 for m, _ in st.value.items()]
    assert refused.out == P.refused("not_yours")
    while got[-1].get("more"):
        key += 1
        sim.user(key, {"op": "unresolved"})
        sim.settle()
        got.append(out_of(sim, key)["ok"])
    assert len(got) > 2 and ended(sim)
    named = [u["call_id"] for g in got for u in g["uncertain"]]
    given = [c for g in got for r in g.get("resolvers", []) for c in r["calls"]]
    assert sorted(named) == sorted(given) == sorted(f"call-{k}" for k in range(1, box.n + 1))
    assert all(bounds.size({k: g[k] for k in ("uncertain", "resolvers") if k in g}) < 1200 for g in got)


def test_a_one_shot_agent_whose_session_is_gone_ends_without_telling():
    """Whoever got its last answer gave its end back: nobody will ask for the rest."""
    n = {"i": 0}

    def script(req: dict) -> dict:
        n["i"] += 1
        return result("done") if n["i"] > 12 else result(calls=[{"id": f"x{n['i']}", "name": "sandbox__run", "input": {"argv": [str(n["i"])]}}])
    from entelia_agent import effects
    sim = make(script)
    Sandbox(sim)
    sim.settle()
    room, effects.room = effects.room, lambda: 500
    try:
        sim.user(1, {"op": "task", "text": "go"})
        sim.settle()
        assert out_of(sim, 1)["ok"]["more"] and not ended(sim)
        sim.incoming[U.dual] = Counter()    # both ends are here: it has ended
        sim.settle()
    finally:
        effects.room = room
    assert sim.s.phase is Phase.ENDED


def test_a_subagents_unknown_effects_are_the_parents_with_the_right_to_settle_them():
    """Its answer names them and gives a channel; the Model sees the names, never a channel; what did not fit is asked for;
    the same call is blocked here too; and the user's word settles one through the subagent's channel."""
    narrowed, derived = fresh(), fresh()
    sim, _ = delegating(lambda r: P.ok({"ep": P.ref(narrowed)}), lambda r: P.ok({"ep": P.ref(derived)}))
    for e, name in ((narrowed, "narrowed"), (derived, "derived")):
        sim.names[e], sim.incoming[e] = name, Counter()
    sim.answer["first"] = service(lambda req: P.ok({"allowed": True, "basis": "statement", "at": 1}) if req["op"] == "check_effect" else P.ok({"recorded": "r"}))
    sim.user(1, {"op": "message", "text": "delegate"})
    sim.settle()
    g = child_end(sim)
    [(_, task)] = sim.held
    first, second = sim.give("first"), sim.give("second")
    sim.deliver(g, P.Reply(task.key, task.req, P.ok({"text": "child done", "more": 1, "resolvers": [{"ep": P.ref(first), "calls": ["c-1"]}],
                                                     "uncertain": [{"tool": "sandbox", "call_id": "c-1", "digest": "d1", "req": {"op": "run"}}]})))
    sim.settle()
    [seen] = [e["content"] for e in sim.s.events if e["kind"] == "result"]
    assert set(seen["ok"]) == {"text", "uncertain"}
    rest = next(c for _, c in sim.held if c.req == {"op": "unresolved"})
    sim.deliver(g, P.Reply(rest.key, rest.req, P.ok({"resolvers": [{"ep": P.ref(second), "calls": ["c-2"]}],
                                                     "uncertain": [{"tool": "sandbox", "call_id": "c-2", "digest": "d2"}]})))
    sim.settle()
    assert [(u.call_id, u.digest, u.end) for u in sim.s.uncertain] == [("c-1", "d1", first), ("c-2", "d2", second)]
    assert [u["call_id"] for u in out_of(sim, 1)["ok"]["uncertain"]] == ["c-1"]
    sim.user(2, {"op": "resolve", "call_id": "c-1", "disposition": "happened", "by": "alice"})
    sim.settle()
    assert "ok" in out_of(sim, 2) and [r["op"] for n, r in sim.sent if n == "first"] == ["check_effect", "record_resolution"]
    assert [u.call_id for u in sim.s.uncertain] == ["c-2"] and not any(n == "sandbox" for n, _ in sim.sent)
    sim.incoming[g.dual] = Counter()        # the subagent has ended
    sim.settle()
    sim.user(3, {"op": "close"})
    sim.settle()
    out = out_of(sim, 3)["ok"]
    assert out["resolvers"] == [{"ep": P.ref(second), "calls": ["c-2"]}] and [u["call_id"] for u in out["uncertain"]] == ["c-2"]   # passed on as it is


@pytest.mark.parametrize("derive", [True, False])
def test_what_was_made_for_a_subagent_that_never_starts_goes_back(derive):
    """The narrowed workspace and the derived Auth end return to the services that made them."""
    narrowed, derived = fresh(), fresh()
    sim, _ = delegating(lambda r: P.ok({"ep": P.ref(narrowed)}), lambda r: P.ok({"ep": P.ref(derived)}) if derive else P.refused("not_allowed"))
    for e, name in ((narrowed, "narrowed"), (derived, "derived")):
        sim.names[e], sim.incoming[e] = name, Counter()
    stopped = sim.answer["auth"]
    sim.answer["auth"] = lambda req, force=False: stopped(req) if force or req["op"] != "derive" else None
    sim.user(1, {"op": "message", "text": "delegate"})
    sim.settle()
    if derive:
        sim.user(2, {"op": "stop"})
        sim.settle()
    sim.release(lambda n, r: n == "auth")
    sim.settle()
    back = {st.ep for c in sim.commits for st in c.steps if type(st).__name__ == "Xfer" and st.ep == st.via}
    assert back == ({narrowed, derived} if derive else {narrowed})
    assert [c.req["op"] for _, c in sim.held] == ["close"]


# ---- the environment ---------------------------------------------------------------------------------------------------


def waiting_for_its_environment() -> Sim:
    """An Agent as a provider makes it: its environment comes on the handover channel (C6.1)."""
    ref: list = []
    handover = fresh()
    sim = Sim(agent(env=P.pending_env(P.ref(handover)), skills=""),
              {"registry": registry(ref), "workspace": workspace({}), "model": service(lambda r: P.ok(result("hello"))),
               "mcp": service(lambda r: P.ok({"tools": []}))})
    ref.append(sim)
    del sim.incoming[ENV]
    sim.names[handover], sim.incoming[handover] = "user", Counter()
    sim.handover = handover     # type: ignore[attr-defined]
    return sim


def test_an_environment_handed_over_is_committed_before_the_notice_goes_through_it():
    sim = waiting_for_its_environment()
    sim.settle()
    assert sim.commits == [] and sim.s.phase is Phase.STARTING
    sim.deliver(U, P.Env(ep=P.ref(AUTH)))   # not on the handover channel: kept, and nothing follows from it
    sim.settle()
    assert P.env_kind(sim.s.env) == "pending"
    sim.incoming[ENV] = Counter()
    sim.deliver(sim.handover, P.Env(ep=P.ref(ENV)))
    sim.deliver(sim.handover, P.Call(1, {"op": "task", "text": "hi"}))
    n = len(sim.commits)
    sim.settle()
    first = sim.commits[n]
    assert [type(st).__name__ for st in first.steps if type(st).__name__ == "Write"] == [] and first.states[-1].env == P.endpoint_env(P.ref(ENV))
    write = next(st for c in sim.commits[n:] for st in c.steps if type(st).__name__ == "Write")
    assert write.ep == ENV and P.Member.from_bytes(next(iter(dict(write.value.items())))) == P.Member()
    assert out_of(sim, 1) == P.ok({"text": "hello"}) and sim.s.phase is Phase.ENDED


def test_an_agent_closed_before_it_has_an_environment_ends():
    sim = waiting_for_its_environment()
    sim.deliver(sim.handover, P.Call(1, {"op": "close"}))
    sim.settle()
    assert out_of(sim, 1) == P.ok() and ended(sim) and not sim.sent


def test_a_stop_ends_a_refresh_and_the_discovery_it_began_is_finished_first():
    """The refresh is refused; the next message waits until everything is found again."""
    sim = make(calling(), tools={"workspace": WS})
    sim.settle()
    listing = sim.answer["mcp"]
    sim.answer["mcp"] = lambda req, force=False: listing(req) if force or req["op"] != "list" else None
    sim.user(1, {"op": "refresh"})
    sim.settle()
    sim.user(2, {"op": "message", "text": "go"})
    sim.user(3, {"op": "stop"})
    sim.settle()
    assert out_of(sim, 1) == P.refused("stopped") and out_of(sim, 3) == P.ok({"stopped": True}) and out_of(sim, 2) is None
    assert sim.s.found["mcp:mcp"].st is Found.ASKED
    sim.release()
    sim.settle()
    assert out_of(sim, 2) == P.ok({"text": "done"})
