"""The Admin User against admin.md Part II-A (format 5): admission with result room reserved for every call
outstanding and every call order not yet sent (``no_room``), the notes ring that never overwrites an unread note,
``forget``, ``give_back``, ``end``, and an answer too large to keep. In one process, with the contract checkers."""

from __future__ import annotations

import json

from entelia.testing.system import System, crash_everywhere
from entelia_core.admin import AdminState, AdminUser, Limits, Phase
from entelia_core.registry import Registry, RegistryState
from entelia_std import bounds
from entelia_std import protocol as P
from inprocess import judged

UNANSWERED = ("root",)          # Root played by the test


def bench(limits: Limits = Limits(), played: bool = False) -> System:
    """The Admin User with an end ``root``: a real Registry, or (``played``) the test, which reads and need not answer."""
    s = System([AdminUser, Registry])
    s.keep = True
    r = s.channel()
    s.add("admin", AdminUser, AdminState(ends={"root": r[0]}, limits=limits), [r[0]])
    if played:
        s.root = s.outside("root", [r[1]])
    else:
        s.add("root", Registry, RegistryState(admins={r[1]}), [r[1]])
    s.far = r[1]
    return s


def order(s, **body) -> None:
    s.input("admin", json.dumps(body).encode())


def call(key: str, req: dict, **more) -> dict:
    return {"op": "call", "key": key, "to": "root", "req": req, **more}


def noted(s) -> dict:
    return {n.key: n.out for n in s.state("admin").notes}


def test_room_is_reserved_for_every_result_including_orders_not_yet_sent():
    """C1: with Root silent, calls are taken only while a result of the largest size fits for each; the next is
    ``no_room``, also when the taken ones are still orders in the same turn."""
    s = bench(played=True)
    fit = bounds.state() // bounds.result()
    for i in range(fit + 2):
        order(s, **call(f"c{i}", {"op": "list"}))
    s.run()
    x = s.state("admin")
    taken = len(x.calls) + len([o for o in x.orders if o.kind == "call"])
    assert 0 < taken <= fit and noted(s) and all(v == P.refused("no_room") for v in noted(s).values())
    assert taken + len(noted(s)) == fit + 2
    calls = s.root.read(P.Call)
    for c in calls:                                     # answered: room again
        s.root.send(s.far, P.Reply(c.key, c.req, P.ok({"entries": []})))
    s.run()
    order(s, **call("later", {"op": "list"}))
    s.run()
    x = s.state("admin")
    assert [c.about for c in x.calls.values()] == ["later"] and "later" not in noted(s)
    judged(s)


def test_the_key_limit_refuses_with_no_room():
    s = bench(Limits(keys=2))
    for k in ("a", "b", "c"):
        order(s, **call(k, {"op": "list"}))
    s.run()
    x = s.state("admin")
    assert set(x.results) == {"a", "b"} and noted(s) == {"c": P.refused("no_room")}
    order(s, op="forget", key="f", keys=["a", "c"])
    order(s, **call("d", {"op": "list"}))
    s.run()
    assert set(s.state("admin").results) == {"b", "d"} and noted(s) == {"f": P.ok()}
    judged(s)


def test_a_full_notes_ring_is_never_overwritten_and_counts_what_it_could_not_keep():
    s = bench(Limits(notes=3))
    for k in ("a", "b", "c", "d", "e"):
        order(s, op="frobnicate", key=k)
    s.run()
    x = s.state("admin")
    assert noted(s) == {k: P.refused("bad_order") for k in ("a", "b", "c")} and x.refused == 2 and not s.inputs["admin"]
    order(s, op="forget", key="f", keys=["a", "b"])
    order(s, op="frobnicate", key="d")                  # not recorded before: its key is free
    s.run()
    assert noted(s) == {"c": P.refused("bad_order"), "f": P.ok(), "d": P.refused("bad_order")}
    judged(s)


def test_malformed_and_repeated_inputs():
    s = bench()
    order(s, **call("k", {"op": "lookup", "name": "x"}))
    s.run()
    s.input("admin", b"not json")
    order(s, op="call", key="k" * 129, to="root", req={"op": "list"})
    order(s, **call("k", {"op": "list"}))               # a key already answered: nothing
    order(s, op="call", key="m", to="root", req="list")
    order(s, op="forget", key="n", keys="k")
    s.run()
    x = s.state("admin")
    assert x.results == {"k": P.refused("not_found")} and noted(s) == {"m": P.refused("bad_order"), "n": P.refused("bad_order")}
    assert x.orders == [] and x.calls == {} and not s.inputs["admin"]
    judged(s)


def test_an_answer_too_large_to_keep_is_recorded_by_its_size():
    s = bench(played=True)
    order(s, **call("big", {"op": "list"}))
    s.run()
    (c,) = s.root.read(P.Call)
    out = P.ok({"entries": [[f"n{i}", "x" * 200] for i in range(bounds.result() // 200 + 10)]})
    s.root.send(s.far, P.Reply(c.key, c.req, out))
    s.run()
    kept = s.state("admin").results["big"]
    assert kept == {"too_large": {"bytes": bounds.size(out), "outcome": "ok"}}
    judged(s)


def test_give_back_waits_for_the_ends_own_call_and_end_gives_every_end_back():
    """``give_back`` is carried out once no call through the end is open; ``end`` takes no new order and, once nothing
    is outstanding, gives every end back and ends."""
    def build():
        s = bench(played=True)
        s.step = 0
        order(s, **call("a", {"op": "list"}))
        order(s, op="give_back", key="g", name="root")
        return s

    def drive(s):
        while True:
            s.run()
            if s.step == 0:
                s.call = s.root.read(P.Call)[0]
                order(s, op="end", key="e")
                order(s, **call("b", {"op": "list"}))
            elif s.step == 1:
                x = s.state("admin")
                assert x.ending and x.phase is Phase.SERVE and [o.kind for o in x.orders] == ["give_back"], "waits for its call"
                s.root.send(s.far, P.Reply(s.call.key, s.call.req, P.ok({"entries": []})))
            else:
                return
            s.step += 1

    def holds(s):
        assert s.named("std.admin") == [], "ended"
        assert s.far.dual in s.root.endpoints, "the end went back to its service"
        assert s.root.read(P.Call) == [], "b was never sent"
        judged(s, UNANSWERED)
    crash_everywhere(build, drive, holds)


def test_ending_answers_ending_to_new_orders():
    s = bench(played=True)
    order(s, **call("a", {"op": "list"}))
    s.run()
    order(s, op="end", key="e")
    order(s, **call("b", {"op": "list"}))
    s.run()
    x = s.state("admin")
    assert x.ending and x.phase is Phase.SERVE and noted(s) == {"e": P.ok(), "b": P.refused("ending")}
    assert [c.about for c in x.calls.values()] == ["a"], "what was taken is still finished"
    judged(s, UNANSWERED)
