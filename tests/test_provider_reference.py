"""The Provider against provider.md Part II (format 4): ``describe``, request schemas and ``bad_def``, the type judged
by committed policies (D2), partial application through the tree with ``complete`` / ``not_applied``,
``lagging_below``, ``retry`` and ``detach`` (D3), the own bound of changes passing, ``changes`` trimmed, and the ways it
ends. Providers below are played by the test where their answers must be chosen; in one process, with the contract
checkers on every history."""

from __future__ import annotations

import pytest
from entelia import codec
from entelia.testing.system import crash_everywhere
from entelia_core import provider as provider_module
from entelia_core.configurator import Configurator
from entelia_core.provider import BELOW_WAIT_MS, Below, Change, ConfiguredProvider, ProviderState
from entelia_core.registry import Registry
from entelia.wire import Write
from entelia_std import protocol as P
from entelia_std import timing
from entelia_std.keyed import ServiceState
from entelia_std.runtime import NotHere
from inprocess import Timed, judged, replies
from test_core_construction import POLICIES, REF, Echo

PROGRAMS = [ConfiguredProvider, Registry, Configurator, Echo]
W = "std.registry"


def bench(subs: int = 0, version: int = 4, **fields) -> Timed:
    """A provider ``prov`` with an admin end ``s.a`` and a use end ``s.p``; ``subs`` providers below it, played by the
    test (``s.sub[i]``, through ``s.down[i]``), each at ``version``."""
    s = Timed(PROGRAMS)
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
    assert "ok" in out[1] and out[2] == P.refused("not_allowed") and len(s.named(W)) == 1
    judged(s)


def test_a_child_that_takes_a_management_end_gets_its_creators_end():
    """The Provider sets ``manage`` of a Configurator (as of a Model or an MCP executor) to ``self``, whose other end it
    keeps (model.md §2-3: ending it is its creator's business): ``g`` stays a calling end, and a ``Stop`` through it is
    read and ends nothing."""
    pol = {**POLICIES, "std.configurator": {"init": {}, "overrides": {}}}
    s = Timed(PROGRAMS)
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

    s = Timed(PROGRAMS)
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


# ---- provider.md II.9 change 1, 3: what the Provider keeps of a child, and the management end ---------------------


def kept(s) -> set:
    """The ends the provider holds beyond its creation ends (``s.a``, ``s.p``, the grant, the providers below)."""
    return s.executors["prov"].endpoints - set(s.mine)


def made(policies: dict) -> Timed:
    s = bench(policies=policies)
    s.mine = set(s.executors["prov"].endpoints)
    return s


def test_a_child_not_naming_self_gets_its_spawn_end_and_the_provider_keeps_none():
    """change 1: the template names no ``self`` and the type takes no management end: the spawn end goes to the child."""
    s = made({W: {"init": {"environment": REF("handover")}, "overrides": {}}})
    g = P.ep(ask(s, s.p, (1, {"op": "prov", "type": W}))[1]["ok"]["ep"])
    (child,) = s.named(W)
    assert kept(s) == set() and s.state(child).environment == g.dual
    assert not any(e.chan == g.chan for e in s.executors["prov"].endpoints)
    judged(s)


MANAGED = {"std.configurator": {"init": {}, "overrides": {}, "manage": True}}


def test_a_policy_granting_manage_gives_the_caller_m_and_keeps_nothing():
    """change 3: with ``manage: true`` the child's management end goes to the caller with ``g``; the provider keeps
    nothing of the child; giving ``m`` back ends it."""
    s = made(MANAGED)
    out = ask(s, s.p, (1, {"op": "prov", "type": "std.configurator"}))[1]["ok"]
    g, m = P.ep(out["ep"]), P.ep(out["manage"])
    (conf,) = s.named("std.configurator")
    assert s.state(conf).manage == m.dual and m in s.u.endpoints and g in s.u.endpoints and kept(s) == set()
    s.u.give(m, via=m)
    s.run()
    assert s.named("std.configurator") == []
    judged(s)


def test_a_plain_prov_never_gets_m():
    """change 3: without the grant the provider keeps the management end; a caller cannot ask for it in ``def``."""
    s = made({"std.configurator": {"init": {}, "overrides": {}}})
    out = ask(s, s.p, (1, {"op": "prov", "type": "std.configurator"}), (2, {"op": "prov", "type": "std.configurator", "def": {"manage": None}}))
    assert set(out[1]["ok"]) == {"ep"} and out[2] == P.refused("bad_def: manage")
    (conf,) = s.named("std.configurator")
    assert kept(s) == {s.state(conf).manage.dual}
    assert ask(s, s.a, (3, {"op": "describe"}))[3]["ok"]["timed"] == {"below_wait_ms": 600_000}
    judged(s)


def test_a_caller_lent_g_cannot_stop_a_managed_child():
    """change 3: ``g`` stays a calling end: whoever it is lent to sends ``Stop`` through it and nothing ends; the
    caller holding ``m`` does end it."""
    s = made(MANAGED)
    out = ask(s, s.p, (1, {"op": "prov", "type": "std.configurator"}))[1]["ok"]
    g, m = P.ep(out["ep"]), P.ep(out["manage"])
    other = s.outside("other", [])
    s.u.endpoints.discard(g)                # lent on to whoever (the test moves it)
    other.endpoints.add(g)
    other.send(g, P.Stop())
    s.run()
    (conf,) = s.named("std.configurator")
    assert s.state(conf).strays == 1 and not s.state(conf).stopping
    s.u.send(m, P.Stop())
    s.run()
    assert s.named("std.configurator") == []
    judged(s, ("other",))


# ---- provider.md II.9 change 5: only the executor made now is filled; a `$template` is the next Provider's --------------


NESTED = {"std.provider": {"init": {"parent": REF("handover"), "policies": {"$template": {
    W: {"init": {"environment": REF("handover"), "admins": [REF("self")]}, "overrides": {}}}}}, "overrides": {}}}


def test_a_nested_template_is_not_resolved_and_a_top_level_ref_is():
    """change 5: the child Provider's ``parent`` (a top-level token) is filled with the dual of ``g``; the template
    marked ``$template`` reaches it unmarked and exactly as written, its ``self`` and ``handover`` unresolved and not
    this Provider's to keep; the child fills them for its own child, with its own ends."""
    s = made(NESTED)
    g = P.ep(ask(s, s.p, (1, {"op": "prov", "type": "std.provider"}))[1]["ok"]["ep"])
    (sub,) = [n for n in s.named("std.provider") if n != "prov"]
    child = s.state(sub)
    assert child.parent == g.dual
    assert child.policies == {W: {"init": {"environment": REF("handover"), "admins": [REF("self")]}, "overrides": {}}}
    assert kept(s) == set(s.state("prov").below), "only the admin channel below: no spawn end kept for the nested self"
    g2 = P.ep(ask(s, g, (2, {"op": "prov", "type": W}))[2]["ok"]["ep"])
    (reg,) = s.named(W)
    assert s.state(reg).environment == g2.dual and {a.dual for a in s.state(reg).admins} <= s.executors[sub].endpoints
    judged(s)


def test_a_template_marker_beside_other_keys_is_a_malformed_policy():
    """change 5: ``{"$template": …}`` is a marker only alone in its map; a caller can never send one."""
    bad = {"std.provider": {"init": {"policies": {"$template": {}, "x": 1}}, "overrides": {}}}
    s = made(bad)
    assert ask(s, s.p, (1, {"op": "prov", "type": "std.provider"})) == {1: P.refused("bad_policy")}
    judged(s)


# ---- provider.md II.9 change 2: a silent Provider below (Pattern B) ----------------------------------------------------


WAIT_MS = 10_000


@pytest.fixture
def clock(monkeypatch):
    """The Workers' clock (``timing.clock``), moved by the test."""
    at = {"now": 1_000_000}
    monkeypatch.setattr(timing, "clock", lambda: at["now"])
    return at


def silent_bench(clock, **fields) -> Timed:
    s = bench(subs=1, below_wait_ms=WAIT_MS, **fields)
    s.u.send(s.a, P.Call(1, withdraw(5)))
    s.step, s.clock = 0, clock
    return s


def test_a_silent_provider_below_is_reported_not_applied_and_not_detached(clock):
    """change 2: the change below unanswered after ``below_wait_ms``: the answer names it ``"silent"``, ``policy`` shows
    it, and it is sent no ``Stop``; ``WAKE`` keeps one Wait for its due, which alone wakes the provider. With the
    Worker lost after every commit (before and after WAKE's)."""
    def build():
        clock["now"] = 1_000_000
        return silent_bench(clock)

    def drive(s):
        while True:
            s.run()
            s.out |= replies(s.u)
            if s.step == 0:
                (s.call,) = asked(s, 0)
                x = s.state("prov")
                [w] = x.waits
                assert w.until_ms == 1_000_000 + WAIT_MS == x.below[s.down[0].dual].due_ms and 1 not in s.out
                assert len(s.named("std.wait")) == 1
                clock["now"] = w.until_ms        # nothing arrives: the Wait's time comes
            elif s.step == 1:
                s.u.send(s.a, P.Call(2, {"op": "policy"}))
            else:
                return
            s.step += 1

    def holds(s):
        assert s.out[1] == P.ok({"version": 5, "withdrawn": [W], "complete": False,
                                 "not_applied": [{"path": [0], "version": 4, "reason": "silent"}]})
        assert s.out[2]["ok"]["subs"] == [{"id": 0, "version": 4, "silent": True}]
        assert s.sub[0].read(P.Stop, s.down[0]) == [] and s.state("prov").below[s.down[0].dual].detaching is None
        assert s.state("prov").waits == [] and s.named("std.wait") == [] and len(s.sent(P.Woke)) == 1
        judged(s, PLAYED)
    crash_everywhere(build, drive, holds)


def test_on_silence_detach_detaches_a_silent_provider_below(clock):
    s = silent_bench(clock, on_silence="detach")
    s.run()
    (c,) = asked(s, 0)
    clock["now"] += WAIT_MS
    s.run()
    out = replies(s.u)
    assert out[1] == P.ok({"version": 5, "withdrawn": [W], "complete": False,
                           "not_applied": [{"path": [0], "version": 4, "reason": "detaching"}]})
    assert len(s.sub[0].read(P.Stop, s.down[0])) == 1 and s.state("prov").below[s.down[0].dual].detaching == "sent"
    answer(s, 0, c, P.refused("ending"))         # it answers what it read, then ends: cut off
    s.sub[0].give(s.down[0], via=s.down[0])
    s.run()
    assert s.state("prov").below == {}
    judged(s, PLAYED)


def test_a_late_answer_clears_silent_and_records_the_version(clock):
    s = silent_bench(clock)
    s.run()
    (c,) = asked(s, 0)
    clock["now"] += WAIT_MS
    s.run()
    assert replies(s.u)[1]["ok"]["complete"] is False
    answer(s, 0, c, P.ok({"version": 5}))
    s.run()
    page = ask(s, s.a, (2, {"op": "policy"}))[2]["ok"]
    assert page["subs"] == [{"id": 0, "version": 5}] and page["complete"] == 5
    assert ask(s, s.a, (3, withdraw(5))) == {3: P.ok({"version": 5, "withdrawn": [W], "complete": True})}
    judged(s, PLAYED)


def test_a_woke_after_the_answer_changes_nothing(clock):
    s = silent_bench(clock)
    s.run()
    (c,) = asked(s, 0)
    answer(s, 0, c, P.ok({"version": 5}))
    s.run()
    assert replies(s.u) == {1: P.ok({"version": 5, "withdrawn": [W], "complete": True})}
    [w] = s.state("prov").waits
    n = len(s.journal)
    clock["now"] = w.until_ms
    s.run()
    x = s.state("prov")
    assert len(s.sent(P.Woke)) == 1 and x.waits == [] and s.named("std.wait") == []
    assert replies(s.u) == {} and asked(s, 0) == [] and s.sub[0].read(P.Stop, s.down[0]) == []
    assert x.below[s.down[0].dual].version == 5 and not any(isinstance(st, Write) and st.ep in {d.dual for d in s.down}
                                                       for _, _, steps in s.journal[n:] for st in steps)
    judged(s, PLAYED)


def test_below_wait_null_never_reports_silent(clock):
    s = bench(subs=1, below_wait_ms=None)
    s.u.send(s.a, P.Call(1, withdraw(5)))
    s.run()
    (c,) = asked(s, 0)
    clock["now"] += 10 * BELOW_WAIT_MS
    s.run()
    assert replies(s.u) == {} and s.named("std.wait") == [] and s.state("prov").waits == []
    assert ask(s, s.a, (2, {"op": "policy"}))[2]["ok"]["subs"] == [{"id": 0, "version": 4}]
    answer(s, 0, c, P.ok({"version": 5}))
    s.run()
    assert replies(s.u) == {1: P.ok({"version": 5, "withdrawn": [W], "complete": True})}
    judged(s, PLAYED)


def test_at_most_two_waits_tracked_for_many_calls_below(clock):
    """rule B5: changes passed to many providers below at many times keep at most ``max_waits`` Waits; each call's
    silence is still found from its own ``due_ms``."""
    s = bench(subs=6, below_wait_ms=WAIT_MS)
    seen = 0
    for v in range(5, 11):
        s.u.send(s.a, P.Call(v, withdraw(v)))
        s.run()
        for i in range(6):
            for c in asked(s, i):
                if i != v % 6:
                    answer(s, i, c, P.ok({"version": c.req["version"]}))
        s.run()
        seen = max(seen, len(s.state("prov").waits))
        assert len(s.state("prov").waits) <= 2 and len(s.named("std.wait")) <= 2
        clock["now"] += WAIT_MS // 3
    clock["now"] += WAIT_MS
    s.run()
    assert seen >= 1 and all(P.outcome(o) == "ok" for o in replies(s.u).values())
    judged(s, (*PLAYED, "sub2", "sub3", "sub4", "sub5"))


def test_a_stopping_provider_gives_back_its_waits_and_ends(clock):
    s = silent_bench(clock)
    s.run()
    (c,) = asked(s, 0)
    answer(s, 0, c, P.ok({"version": 5}))
    s.run()
    assert len(s.state("prov").waits) == 1 and len(s.named("std.wait")) == 1
    s.u.send(s.a, P.Stop())
    s.run()
    assert s.named("std.provider") == [] and s.named("std.wait") == [] and s.sent(P.Woke) == []
    judged(s, PLAYED)


def test_a_stopping_provider_waits_for_a_silent_provider_below_only_until_its_due(clock):
    """follow-up 9: ``Stop`` while a call below is out and unanswered. The stopping Provider keeps the Wait for that
    call's ``due_ms`` (it never hangs on a silent Provider below): at the due the Wait wakes it, the change is answered
    with the silent one ``not_applied``, nothing is detached (``on_silence`` is ``report``), and it ends."""
    s = silent_bench(clock)
    s.run()
    (c,) = asked(s, 0)
    s.u.send(s.a, P.Stop())
    s.run()
    x = s.state("prov")
    assert x.stopping and [w.until_ms for w in x.waits] == [1_000_000 + WAIT_MS] and len(s.named("std.wait")) == 1
    clock["now"] = 1_000_000 + WAIT_MS           # the Provider below never answers
    s.run()
    out = replies(s.u)
    assert out[1]["ok"]["complete"] is False and [e["reason"] for e in out[1]["ok"]["not_applied"]] == ["silent"], out
    assert s.sub[0].read(P.Stop, s.down[0]) == []                      # reported, never detached
    assert s.named("std.provider") == [] and s.named("std.wait") == []
    judged(s, PLAYED)
