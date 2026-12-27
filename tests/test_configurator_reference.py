"""The Configurator against admin.md Part II-B (format 5): who may change the lock (the run end only, C1),
``Stop`` through the management end also before ``run`` (A6), a stopping Configurator finishing only switches past
``prepared`` (A5), paged and bounded ``status`` and ``lock`` (C2), and a refused ``run`` giving its end back. In one
process, with the contract checkers."""

from __future__ import annotations

from entelia.testing.system import System
from entelia_core.configurator import Configurator, ConfiguratorState, Phase
from entelia_core.registry import Registry
from entelia_std import protocol as P
from inprocess import judged, replies

PLAN = [{"id": "a", "to": "root", "req": {"op": "lookup", "name": "x"}}]
PLAYED = ("root",)


def entry(version: str, switch: dict | None = None) -> dict:
    return {"version": version, "digest": f"d{version}", "types": {}, **({"switch": switch} if switch else {})}


def bench(manage: bool = True, **fields) -> System:
    """The Configurator with its management end held by the test (``s.m``), an administrator ``s.u`` (ends ``s.a``,
    ``s.b``) and Root played by the test (``s.root`` through ``s.far``; ``s.ep`` is the admin end handed over)."""
    s = System([Configurator, Registry])
    s.keep = True
    a, b, r, m = s.channel(), s.channel(), s.channel(), s.channel()
    s.add("conf", Configurator, ConfiguratorState(manage=m[1] if manage else None, **fields), [a[1], b[1], m[1]])
    s.u = s.outside("u", [a[0], b[0], r[0]])
    s.boss = s.outside("boss", [m[0]])
    s.root = s.outside("root", [r[1]])
    s.a, s.b, s.ep, s.far, s.m = a[0], b[0], r[0], r[1], m[0]
    return s


def run(s, plan=PLAN, lock=None) -> None:
    s.u.give(s.ep, via=s.a)
    s.u.send(s.a, P.Call(1, {"op": "run", "plan": plan, "ep": P.ref(s.ep), "namespace": "ns", **({"lock": lock} if lock else {})}))
    s.run()


def finish(s) -> None:
    for c in s.root.read(P.Call):
        s.root.send(s.far, P.Reply(c.key, c.req, P.ok({"ep": None})))
    s.run()


def test_a_stop_through_the_management_end_before_run_ends_it_and_run_is_refused():
    """A6: ``Stop`` through the management end (its creator's) ends an idle Configurator, and a ``run`` in the same
    turn is refused ``ending`` with its admin end given back."""
    s = bench()
    s.boss.send(s.m, P.Stop())
    run(s)
    assert replies(s.u) == {1: P.refused("ending")} and s.ep in s.u.endpoints
    assert s.named("std.configurator") == []
    judged(s)


def test_a_stop_through_another_end_is_read_and_means_nothing():
    s = bench()
    s.u.send(s.b, P.Stop())
    s.run()
    x = s.state("conf")
    assert not x.stopping and x.strays == 1 and x.phase is Phase.IDLE
    judged(s)


def test_the_management_end_given_back_is_a_stop():
    s = bench()
    s.boss.give(s.m, via=s.m)
    s.run()
    assert s.named("std.configurator") == []
    judged(s)


def test_a_refused_run_gives_its_admin_end_back():
    s = bench()
    s.u.give(s.ep, via=s.a)
    s.u.send(s.a, P.Call(1, {"op": "run", "plan": [], "ep": P.ref(s.ep)}))
    s.run()
    assert replies(s.u) == {1: P.refused("bad_plan")} and s.ep in s.u.endpoints and s.state("conf").returning == []
    judged(s)


def test_only_the_run_end_changes_the_lock():
    """C1: before ``run``: ``not_configured``; after, through another end: ``not_permitted``; through the run end it is
    recorded, and the same key again gets the same answer, another request under it ``conflict``."""
    s = bench()
    s.u.send(s.b, P.Call(1, {"op": "withdraw", "package": "p"}))
    s.run()
    assert replies(s.u) == {1: P.refused("not_configured")}
    run(s, lock={"p": entry("1")})
    finish(s)
    assert replies(s.u)[1]["ok"]["phase"] == "done"
    out = {}
    for k, end, req in [(2, s.b, {"op": "withdraw", "package": "p"}), (3, s.a, {"op": "withdraw", "package": "p"}),
                        (3, s.a, {"op": "withdraw", "package": "p"}), (3, s.a, {"op": "allow", "package": "p"})]:
        s.u.send(end, P.Call(k, req))
        s.run()
        out.setdefault(k, []).extend(m.out for m in s.u.read(P.Reply))
    assert out[2] == [P.refused("not_permitted")]
    assert out[3] == [P.ok({"withdrawn": "p", "policy": 1})] * 2 + [P.refused("conflict")]
    assert s.state("conf").lock["p"]["withdrawn"] is True
    judged(s, PLAYED + ("caller/key-reused",))


def test_status_and_lock_are_paged_and_bounded():
    """C2: ``status`` over many steps and ``lock`` over many entries come in pages that fit a result; ``status`` of one
    step; a lock cursor goes stale once the lock changes."""
    plan = [{"id": f"s{i:03}", "to": "root", "req": {"op": "lookup", "name": f"n{i}"}} for i in range(300)]
    lock = {f"p{i:03}": entry("1") for i in range(100)}
    s = bench()
    run(s, plan, lock)
    seen, cursor, k = {}, None, 10
    while True:
        k += 1
        page = ask(s, s.b, k, {"op": "status", "limit": 128, **({"cursor": cursor} if cursor else {})})["ok"]
        assert len(page["steps"]) <= 128 and page["phase"] == "running"
        seen |= page["steps"]
        if (cursor := page.get("next")) is None:
            break
    assert list(seen) == [st["id"] for st in plan] and all(v == {"st": "sent", "outcome": None, "bytes": 0} for v in seen.values())
    assert ask(s, s.b, 20, {"op": "status", "step": "s007"}) == P.ok({"id": "s007", "st": "sent", "out": None})
    assert ask(s, s.b, 21, {"op": "status", "step": "zz"}) == P.refused("no_such_step")
    assert ask(s, s.b, 22, {"op": "status", "limit": 0}) == P.refused("bad_request")
    names, cursor, k = [], None, 30
    while True:
        k += 1
        page = ask(s, s.b, k, {"op": "lock", "limit": 32, **({"cursor": cursor} if cursor else {})})["ok"]
        names += list(page["lock"])
        if (cursor := page.get("next")) is None:
            break
    assert names == sorted(lock) and k == 34
    first = ask(s, s.b, 40, {"op": "lock", "limit": 1})["ok"]
    s.u.send(s.a, P.Call(41, {"op": "withdraw", "package": "p000"}))
    s.run()
    assert ask(s, s.b, 42, {"op": "lock", "cursor": first["next"]}) == P.refused("cursor_stale")
    judged(s, PLAYED)


def ask(s, end, k, req) -> dict:
    s.u.send(end, P.Call(k, req))
    s.run()
    return replies(s.u)[k]


def test_a_stopping_configurator_finishes_only_switches_past_prepared():
    """A5: on ``Stop`` a ``prepared`` switch is abandoned, a ``fencing`` one is finished by ``advance`` through the run
    end; any other change is refused ``ending``; once no switch remains it gives every end back and ends."""
    lock = {"new": entry("2", {"id": 1, "phase": "prepared", "to": entry("2"), "from": None}),
            "old": entry("1", {"id": 2, "phase": "fencing", "to": entry("3"), "from": {"version": "1", "digest": "d1"}})}
    s = bench()
    run(s, lock=lock)
    finish(s)
    assert replies(s.u)[1]["ok"]["phase"] == "done"
    s.boss.send(s.m, P.Stop())
    s.run()
    x = s.state("conf")
    assert x.stopping and "new" not in x.lock and x.lock["old"]["switch"]["phase"] == "fencing"
    assert ask(s, s.a, 2, {"op": "withdraw", "package": "old"}) == P.refused("ending")
    assert ask(s, s.a, 3, {"op": "advance", "package": "old", "id": 2, "phase": "activating"}) == P.refused("no_evidence")
    out = ask(s, s.a, 4, {"op": "advance", "package": "old", "id": 2, "phase": "activating", "evidence": {"disabled": ["1"]}})
    assert out["ok"]["switch"]["phase"] == "activating"
    out = ask(s, s.a, 5, {"op": "advance", "package": "old", "id": 2, "phase": "active"})
    assert out["ok"]["switch"]["phase"] == "active"
    s.run()
    assert s.named("std.configurator") == [] and s.m in s.boss.endpoints
    judged(s, PLAYED)


def test_an_uncertain_step_hands_back_a_resolver(effect_ledger):
    """admin.md B.9 change 4: a step calling a ``nonrepeatable`` Tool answered ``uncertain`` is ``uncertain`` and the run
    ``failed``; its answer carries a resolver for the step's ``call_id``, asked once (a Worker lost after the
    ``ASK_RESOLVERS`` commit asks no second one); a step answered ``uncertain`` with no ``call_id`` asks none and is
    listed with ``call_id: null``."""
    from entelia.budget import Budget
    from entelia.testing.system import crash_everywhere
    from entelia_std import bounds
    from inprocess import Timed
    from test_tool_reference import Once

    Once.budget = Budget(bytes=bounds.commit_bytes())       # as ``runtime.worker`` gives it
    plan = [{"id": "t", "to": "root", "req": {"op": "lookup", "name": "tool"}},
            {"id": "x", "to": "t", "req": {"op": "do", "text": "cannot tell"}, "after": ["t"]},
            {"id": "odd", "to": "root", "req": {"op": "lookup", "name": "odd"}, "after": ["t"]}]   # sent with x

    def build():
        s = Timed([Configurator, Registry, Once])
        s.keep = True
        a, r, t = s.channel(), s.channel(), s.channel()
        s.add("conf", Configurator, ConfiguratorState(), [a[1]])
        s.add("tool", Once, Once.State(), [t[1]])
        s.u, s.root = s.outside("u", [a[0], r[0]]), s.outside("root", [r[1], t[0]])
        s.a, s.ep, s.far, s.t, s.out = a[0], r[0], r[1], t[0], {}
        s.u.give(s.ep, via=s.a)
        s.u.send(s.a, P.Call(1, {"op": "run", "plan": plan, "ep": P.ref(s.ep), "namespace": "ns"}))
        return s

    def drive(s):
        while 1 not in s.out:
            s.run()
            calls = s.root.read(P.Call)
            for c in calls:
                if c.req["name"] == "tool":
                    s.root.give(s.t, via=s.far)
                    s.root.send(s.far, P.Reply(c.key, c.req, P.ok({"ep": P.ref(s.t)})))
                else:
                    s.root.send(s.far, P.Reply(c.key, c.req, {"uncertain": {}}))
            s.run()
            s.out |= replies(s.u)
            if not calls and 1 not in s.out:
                raise AssertionError("no progress")

    def holds(s):
        out = s.out[1]["ok"]
        assert out["phase"] == "failed" and out["failed"] == "x" and out["steps"]["x"] == "uncertain"
        (cid,) = [u["call_id"] for u in out["unknown"] if u["what"]["step"] == "x"]
        (r,) = out["resolvers"]
        assert cid is not None and r["calls"] == [cid] and P.ep(r["ep"]) in s.u.endpoints
        assert len(s.state("tool").resolvers) == 1, "one resolver asked"
        odd = [u["call_id"] for u in out["unknown"] if u["what"]["step"] == "odd"]
        # ``odd`` goes out one commit after ``x``: a Worker lost between them, the run has failed before it is sent
        assert odd == [None] if out["steps"]["odd"] == "uncertain" else (odd == [] and out["steps"]["odd"] == "waiting")
        judged(s, ("root",))

    s = build()
    drive(s)
    holds(s)
    assert s.out[1]["ok"]["steps"] == {"t": "done", "x": "uncertain", "odd": "uncertain"}, "with no Worker lost"
    crash_everywhere(build, drive, holds)
