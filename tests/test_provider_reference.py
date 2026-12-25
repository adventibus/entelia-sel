"""The Provider against provider.md Part II (format 4): ``describe``, request schemas and ``bad_def``, the type judged
by committed policies (D2), partial application through the tree with ``complete`` / ``not_applied``,
``lagging_below``, ``retry`` and ``detach`` (D3), the own bound of changes passing, ``changes`` trimmed, and the ways it
ends. Providers below are played by the test where their answers must be chosen; in one process, with the contract
checkers on every history."""

from __future__ import annotations

import pytest
from entelia import codec
from entelia.testing.system import System, crash_everywhere
from entelia_core import provider as provider_module
from entelia_core.configurator import Configurator
from entelia_core.provider import Below, Change, ConfiguredProvider, ProviderState
from entelia_core.registry import Registry
from entelia_std import protocol as P
from entelia_std.keyed import ServiceState
from entelia_std.runtime import NotHere
from inprocess import judged, replies
from test_core_construction import POLICIES, REF, Echo

PROGRAMS = [ConfiguredProvider, Registry, Configurator, Echo]
W = "std.registry"


def bench(subs: int = 0, version: int = 4, **fields) -> System:
    """A provider ``prov`` with an admin end ``s.a`` and a use end ``s.p``; ``subs`` providers below it, played by the
    test (``s.sub[i]``, through ``s.down[i]``), each at ``version``."""
    s = System(PROGRAMS)
    s.keep = True
    a, u, e = s.channel(), s.channel(), s.channel()
    down = [s.channel() for _ in range(subs)]
    below = {d[0]: Below(i, version) for i, d in enumerate(down)}
    s.add("prov", ConfiguredProvider, ProviderState(), [a[1], u[1], e[0], *(d[0] for d in down)])
    state = ProviderState(**{"grants": {"echo": e[0]}, "policies": POLICIES, "admin": a[1], "policy_version": version,
                             "below": below, "next_id": subs, **fields})
    s.executors["prov"].data = codec.typed(ConfiguredProvider.type, state.to_value())     # a provider with providers below
    s.add("echo", Echo, ServiceState(), [e[1]])
    s.u, s.a, s.p, s.out = s.outside("u", [a[0], u[0]]), a[0], u[0], {}
    s.sub = [s.outside(f"sub{i}", [d[1]]) for i, d in enumerate(down)]
    s.down = [d[1] for d in down]
    return s


def ask(s, end, *reqs) -> dict:
    for k, req in reqs:
        s.u.send(end, P.Call(k, req))
    s.run()
    return replies(s.u)


def asked(s, i) -> list:
    return s.sub[i].read(P.Call, s.down[i])


def answer(s, i, call, out) -> None:
    s.sub[i].send(s.down[i], P.Reply(call.key, call.req, out))


def withdraw(v: int, op: str = "withdraw") -> dict:
    return {"op": op, "types": [W], "version": v}


PLAYED = ("sub0", "sub1")      # the providers below the test plays are not judged


def test_describe_lists_what_can_be_made_now_across_pages():
    s = bench(withdrawn=["std.admin"])
    first = ask(s, s.p, (1, {"op": "describe", "limit": 2}))[1]["ok"]
    assert set(first["types"]) == {"std.configurator", "std.provider"} and first["withdrawn"] == ["std.admin"]
    assert first["version"] == 4 and first["ops"]["prov"] == {"revision": "1"} and first["next"] == "4:std.provider"
    rest = ask(s, s.p, (2, {"op": "describe", "cursor": first["next"]}))[2]["ok"]
    assert set(rest["types"]) == {W} and "next" not in rest and rest["types"][W] == {"overrides": {}}
    assert ask(s, s.a, (3, withdraw(5))) == {3: P.ok({"version": 5, "withdrawn": ["std.admin", W], "complete": True})}
    assert ask(s, s.p, (4, {"op": "describe", "cursor": first["next"]})) == {4: P.refused("cursor_stale")}
    judged(s)


def test_requests_have_schemas_and_a_def_problem_names_its_field():
    s = bench()
    out = ask(s, s.p, (1, {"op": "prov", "type": W, "def": []}), (2, {"op": "prov"}), (3, {"op": "prov", "type": W, "x": 1}),
              (4, {"op": "describe", "limit": 300}), (5, {"op": "prov", "type": W, "def": {"table": {}}}),
              (6, {"op": "prov", "type": "std.model"}), (7, {"op": "prov", "type": W}))
    assert [out[k] for k in range(1, 7)] == [P.refused(r) for r in ("bad_request", "bad_request", "bad_request", "bad_request",
                                                                   "bad_def: table", "not_allowed")]
    assert "ok" in out[7], "def is optional"
    out = ask(s, s.p, (8, withdraw(5)), (9, {"op": "retry", "version": 1}), (10, {"op": "detach", "id": 0}), (11, {"op": "policy"}))
    assert out == {k: P.refused("not_permitted") for k in (8, 9, 10, 11)}
    out = ask(s, s.a, (12, {"op": "retry", "version": 5}), (13, {"op": "detach", "id": 3}), (14, {"op": "detach"}))
    assert out == {12: P.refused("bad_request"), 13: P.refused("no_such_provider"), 14: P.refused("bad_request")}
    judged(s)


def test_a_type_with_a_policy_on_a_worker_without_its_descriptor_commits_nothing(monkeypatch):
    """P14: judged by committed policies; a Worker without the descriptor raises ``NotHere``, another makes one child."""
    s = bench()
    s.run()
    commits = len(s.journal)
    s.u.send(s.p, P.Call(1, {"op": "prov", "type": W}))
    s.u.send(s.p, P.Call(2, {"op": "prov", "type": "std.sandbox"}))
    monkeypatch.setattr(provider_module, "info_of", lambda t: None)
    with pytest.raises(NotHere):
        s.activate("prov")
    assert len(s.journal) == commits and replies(s.u) == {}
    monkeypatch.undo()
    s.run()
    out = replies(s.u)
    assert "ok" in out[1] and out[2] == P.refused("not_allowed") and len(s.named(W)) == 1 and s.state("prov").made == 1
    judged(s)


def test_a_child_that_takes_a_management_end_gets_its_creators_end():
    """The Provider sets ``manage`` of a Configurator (as of a Model or an MCP executor) to ``self``, whose other end it
    keeps (model.md §2-3: ending it is its creator's business): ``g`` stays a calling end, and a ``Stop`` through it is
    read and ends nothing."""
    pol = {**POLICIES, "std.configurator": {"init": {}, "overrides": {}}}
    s = System(PROGRAMS)
    s.keep = True
    a, u = s.channel(), s.channel()
    s.add("prov", ConfiguredProvider, ProviderState(policies=pol, admin=a[1]), [a[1], u[1]])
    s.u, s.p = s.outside("u", [a[0], u[0]]), u[0]
    g = P.ep(ask(s, s.p, (1, {"op": "prov", "type": "std.configurator"}))[1]["ok"]["ep"])
    (conf,) = s.named("std.configurator")
    manage = s.state(conf).manage
    assert manage is not None and manage != g.dual and manage.dual in s.executors["prov"].endpoints
    s.u.send(g, P.Stop())
    assert ask(s, g, (2, {"op": "namespace"})) == {2: P.ok({"namespace": ""})}
    assert s.named("std.configurator") == [conf] and s.state(conf).strays == 1
    judged(s)


def test_a_refusal_below_is_answered_partly_applied_and_retry_completes_it():
    """P9, P12: never ``refused`` once applied; the refusing provider is named by path, also two levels down, and asked
    nothing more until ``retry``; ``retry`` resends in order and a complete answer follows."""
    def build():
        s = bench(subs=2)
        s.u.send(s.a, P.Call(1, withdraw(5)))
        s.step = 0
        return s

    def drive(s):
        s.run()
        if s.step == 0:
            got = [asked(s, 0), asked(s, 1)]
            if all(len(c) == 1 for c in got):
                s.step = 1
                answer(s, 0, got[0][0], P.refused("bad_request"))
                answer(s, 1, got[1][0], P.ok({"version": 5, "withdrawn": [W], "complete": False,
                                              "not_applied": [{"path": [0], "version": 4, "reason": "bad_request"}]}))
                s.run()
        s.out |= replies(s.u)
        if s.step == 1 and 1 in s.out:
            s.step = 2
            assert asked(s, 0) == [] and asked(s, 1) == [], "nothing more until retry"
            s.u.send(s.a, P.Call(2, {"op": "retry", "version": 5}))
            s.run()
        if s.step == 2:
            got = [asked(s, 0), asked(s, 1)]
            if all(len(c) == 1 for c in got):
                s.step = 3
                assert got[0][0].req == withdraw(5) and got[1][0].req == {"op": "retry", "version": 5}
                answer(s, 0, got[0][0], P.ok({"version": 5, "withdrawn": [W]}))
                answer(s, 1, got[1][0], P.ok({"version": 5, "withdrawn": [W], "complete": True}))
                s.run()
        s.out |= replies(s.u)

    def holds(s):
        assert s.out[1] == P.ok({"version": 5, "withdrawn": [W], "complete": False, "not_applied": [
            {"path": [0], "version": 4, "reason": "bad_request"}, {"path": [1, 0], "version": 4, "reason": "bad_request"}]})
        assert s.out[2] == P.ok({"version": 5, "withdrawn": [W], "complete": True})
        x = s.state("prov")
        assert all(b.version == 5 and b.refused is None and b.partial is None for b in x.below.values()) and x.changes == []
        judged(s, PLAYED)
    crash_everywhere(build, drive, holds)


def test_a_change_too_far_ahead_of_a_provider_below_is_lagging_below():
    s = bench(subs=1, version=36, changes=[Change(v, "allow", [W]) for v in range(5, 37)])
    x = s.state("prov")
    x.below = {e: Below(0, 4, refused={"version": 5, "reason": "bad_request"}) for e in x.below}
    s.executors["prov"].data = codec.typed(ConfiguredProvider.type, x.to_value())
    out = ask(s, s.a, (1, withdraw(37)))
    assert out == {1: {"refused": {"why": "lagging_below", "ids": [0]}}} and s.state("prov").policy_version == 36
    assert len(s.state("prov").changes) == 32
    judged(s, PLAYED)


def test_a_silent_provider_below_is_detached_and_then_cut_off():
    """P13: ``detach`` answers the waiting change (``detaching``, never complete), sends ``Stop`` once, and once the end
    comes back the provider is forgotten and ``policy.complete`` reaches the version. (A provider below ends only once
    it has answered what it read: Formal SEL3 never lets a caller drop an outstanding call.)"""
    def build():
        s = bench(subs=1, version=5)
        s.u.send(s.a, P.Call(1, withdraw(6)))
        s.step = 0
        return s

    def drive(s):
        while True:
            s.run()
            s.out |= replies(s.u)
            if s.step == 0 and s.incoming[s.down[0]]:      # the change is there, and stays unread: it is silent
                s.u.send(s.a, P.Call(2, {"op": "detach", "id": 0}))
            elif s.step == 1 and 2 in s.out:
                assert len(s.sub[0].read(P.Stop, s.down[0])) == 1
                s.u.send(s.a, P.Call(3, {"op": "policy"}))
                s.u.send(s.a, P.Call(4, {"op": "detach", "id": 0}))
            elif s.step == 2 and {3, 4} <= set(s.out):
                (c,) = asked(s, 0)                          # on Stop it answers what it was asked, then ends:
                answer(s, 0, c, P.refused("ending"))
                s.sub[0].give(s.down[0], via=s.down[0])     # its end comes back
            elif s.step == 3:
                s.u.send(s.a, P.Call(5, {"op": "policy"}))
            else:
                return
            s.step += 1

    def holds(s):
        assert s.out[1] == P.ok({"version": 6, "withdrawn": [W], "complete": False,
                                 "not_applied": [{"path": [0], "version": 5, "reason": "detaching"}]})
        assert s.out[2] == P.ok({"detached": 0}) and s.out[4] == P.refused("no_such_provider")
        assert s.out[3]["ok"]["subs"] == [{"id": 0, "version": 5, "detaching": True}] and s.out[3]["ok"]["complete"] == 5
        assert s.out[5] == P.ok({"version": 6, "withdrawn": [W], "complete": 6, "subs": []})
        assert s.state("prov").below == {} and s.state("prov").changes == []
        judged(s, PLAYED)
    crash_everywhere(build, drive, holds)


def test_changes_passing_have_their_own_bound_and_hold_no_other_request():
    """P11: 32 changes wait on a silent provider below; a 33rd waits unread, but ``prov``, ``describe`` and ``policy``
    are answered; ``detach`` then answers them all and takes the 33rd."""
    s = bench(subs=1)
    s.u.send(s.a, P.Call(0, withdraw(5)))
    for k in range(1, 32):
        s.u.send(s.a, P.Call(k, withdraw(4)))         # an older version: answered with the tree, so it waits too
    s.run()
    assert replies(s.u) == {} and len(s.state("prov").passing) == 32
    s.u.send(s.a, P.Call(32, withdraw(5)))
    out = ask(s, s.p, (40, {"op": "prov", "type": "std.provider"}), (41, {"op": "describe"}))
    assert "ok" in out[40] and "ok" in out[41] and 32 not in out
    assert "ok" in ask(s, s.a, (42, {"op": "policy"}))[42] and s.incoming[s.a.dual]
    out = ask(s, s.a, (43, {"op": "detach", "id": 0}))
    assert out[43] == P.ok({"detached": 0}) and all(P.outcome(out[k]) == "ok" and out[k]["ok"]["complete"] is False for k in range(33))
    judged(s, PLAYED)


def test_changes_are_trimmed_to_what_a_provider_below_lacks():
    """P8: with every provider below acknowledging, nothing is kept; one behind keeps only what it lacks; detaching it
    drops them."""
    s = bench(subs=2, version=0)
    for v in range(1, 5):
        s.u.send(s.a, P.Call(v, withdraw(v, "withdraw" if v % 2 else "allow")))
        s.run()
        for c in asked(s, 0):
            answer(s, 0, c, P.ok({"version": c.req["version"]}))
        s.run()
        for c in asked(s, 0):
            answer(s, 0, c, P.ok({"version": c.req["version"]}))
        s.run()
    assert [c.version for c in s.state("prov").changes] == [1, 2, 3, 4]      # sub1 has not answered version 1
    (c,) = asked(s, 1)
    answer(s, 1, c, P.ok({"version": 2}))
    s.run()
    assert [c.version for c in s.state("prov").changes] == [3, 4]
    ask(s, s.a, (9, {"op": "detach", "id": 1}))
    assert s.state("prov").changes == []
    judged(s, PLAYED)


def test_the_ways_a_provider_ends():
    """P4: ``Stop`` through ``admin`` ends a root provider; through a use end it is read and the channel closes; the parent
    end given back ends one; an ``env`` is read (P10)."""
    s = bench()
    s.u.send(s.p, P.Stop())
    s.u.send(s.p, P.Env(P.ref(s.p)))
    s.run()
    assert not s.state("prov").stopping and s.state("prov").strays == 2
    s.u.give(s.p, via=s.p)
    s.run()
    assert s.p.dual not in s.executors["prov"].endpoints
    s.u.send(s.a, P.Stop())
    s.run()
    assert s.named("std.provider") == []
    judged(s)

    s = System(PROGRAMS)
    s.keep = True
    par = s.channel()
    s.add("prov", ConfiguredProvider, ProviderState(policies=POLICIES, parent=par[1]), [par[1]])
    s.u = s.outside("u", [par[0]])
    s.u.give(par[0], via=par[0])
    s.run()
    assert s.named("std.provider") == []
    judged(s)


def test_a_sub_provider_ends_when_its_admin_end_comes_back():
    """D3: the provider above gone, no change can reach it: its admin end given back counts as ``Stop``."""
    s = bench()
    out = ask(s, s.p, (1, {"op": "prov", "type": "std.provider"}))
    (sub,) = [n for n in s.named("std.provider") if n != "prov"]
    assert "ok" in out[1] and s.state("prov").below
    s.u.send(s.a, P.Stop())
    s.run()
    assert s.named("std.provider") == [], "the root gives every end back, so the one below ends too"
    judged(s)


def test_a_stop_with_a_refusing_provider_below_ends_it():
    s = bench(subs=1)
    s.u.send(s.a, P.Call(1, withdraw(5)))
    s.run()
    (c,) = asked(s, 0)
    answer(s, 0, c, P.refused("bad_request"))
    s.run()
    assert replies(s.u)[1]["ok"]["complete"] is False
    s.u.send(s.a, P.Stop())
    s.run()
    assert s.named("std.provider") == []
    judged(s, PLAYED)
