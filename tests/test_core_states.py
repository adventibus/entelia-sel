"""The control states of the four Core executors, one responsibility each (README §8a; admin.md A.5, B.5;
provider.md II.5; registry.md II.5): each outside request is started only by the state that owns it (the programs'
``check``), a selector starts none, what a handler records is acted on by a state function, and each state's commits
recover with the Worker lost after any of them. In one process, with the contract checkers."""

from __future__ import annotations

import json

from entelia import codec
from entelia.raw import Endpoint
from entelia.wire import Write
from entelia.testing.system import System, crash_everywhere
from entelia_core.admin import AdminState, AdminUser
from entelia_core.admin import Phase as AdminPhase
from entelia_core.configurator import Configurator, ConfiguratorState, Control, Phase, Step
from entelia_core.provider import Below, ConfiguredProvider, ProviderState
from entelia_core.provider import Phase as ProviderPhase
from entelia_core.registry import Phase as RegistryPhase
from entelia_core.registry import Entry, Registry, RegistryState
from entelia_std import protocol as P
from entelia_std.keyed import Answer, Job, Pending
from inprocess import judged, replies
from test_configurator_reference import bench as conf_bench
from test_configurator_reference import entry
from test_configurator_reference import run as conf_run
from test_provider_reference import answer, asked, withdraw
from test_provider_reference import bench as prov_bench

E = [Endpoint.from_json({"chan": {"init": i}, "sign": "+"}) for i in range(4)]


def pending(purpose: str, about: str) -> dict:
    return {0: Pending(E[0], {"op": "x"}, purpose, about)}


# ---- who may start a request: the programs' own check --------------------------------------------------------------


def test_a_configurator_step_call_is_started_only_by_send_steps_and_a_resolver_only_by_ask_resolvers():
    c = Configurator()
    steps = {"a": Step("sent")}
    for control, purpose, ok in [(Control.SEND_STEPS, "step", True), (Control.SELECT, "step", False),
                                 (Control.CHANGE, "step", False), (Control.ASK_RESOLVERS, "resolver", True),
                                 (Control.SELECT, "resolver", False), (Control.ANSWER_RUN, "resolver", False)]:
        before = ConfiguratorState(step=control, steps={"a": Step("waiting" if purpose == "step" else "sent")},
                                   **({} if purpose == "step" else {"calls": pending("step", "a")}))
        after_calls = pending(purpose, "a") if purpose == "step" else {**pending("step", "a"), 1: Pending(E[0], {"op": "y"}, "resolver", "a")}
        after = ConfiguratorState(step=control, steps=steps, calls=after_calls)
        assert c.check(before, after) is ok, (control, purpose)


def test_the_selector_and_the_ending_states_keep_their_invariants():
    c = Configurator()
    assert not c.check(ConfiguratorState(), ConfiguratorState(step=Control.ENDING)), "ENDING only once stopping"
    assert c.check(ConfiguratorState(), ConfiguratorState(step=Control.ENDING, stopping=True))
    assert not c.check(ConfiguratorState(), ConfiguratorState(step=Control.IDLE, phase=Phase.RUNNING))


def test_a_provider_call_below_is_started_only_by_pass_on():
    p = ConfiguredProvider()
    for phase, ok in [(ProviderPhase.PASS_ON, True), (ProviderPhase.SERVE, False), (ProviderPhase.ANSWER, False),
                      (ProviderPhase.DETACH, False)]:
        assert p.check(ProviderState(phase=phase), ProviderState(phase=phase, calls=pending("policy", ""))) is ok, phase
    assert not p.check(ProviderState(), ProviderState(phase=ProviderPhase.ENDING)), "ENDING only once stopping"


def test_a_registry_forward_is_started_only_by_serve_and_an_offer_only_by_offer():
    r = Registry()
    job = Job(E[1], 0, {"op": "resolve", "name": "x", "budget": 1})
    for phase, ok in [(RegistryPhase.SERVE, True), (RegistryPhase.MOVE, False), (RegistryPhase.OFFER, False)]:
        after = RegistryState(phase=phase, calls=pending("forward", ""), forwards={0: job})
        assert r.check(RegistryState(phase=phase), after) is ok, phase


def test_an_admin_call_is_started_only_by_serve_and_ending_is_never_undone():
    a = AdminUser()
    for phase, ok in [(AdminPhase.SERVE, True), (AdminPhase.ENDING, False)]:
        assert a.check(AdminState(phase=phase), AdminState(phase=phase, calls=pending("order", "k"))) is ok, phase
    assert not a.check(AdminState(ending=True), AdminState())


# ---- Configurator --------------------------------------------------------------------------------------------------


TWO = [{"id": "a", "to": "root", "req": {"op": "lookup", "name": "x"}},
       {"id": "b", "to": "root", "req": {"op": "lookup", "name": "y"}, "after": ["a"]}]


def test_a_change_read_during_a_run_is_decided_by_change_between_two_send_steps():
    """B.10 [new, C13]: a change read while step ``a`` is out is answered at once by CHANGE; ``a`` is still out, and
    its reply makes ``b`` go out next; ``status`` shows Part I's ``running`` meanwhile."""
    def build():
        s = conf_bench()
        s.u.give(s.ep, via=s.a)
        s.u.send(s.a, P.Call(1, {"op": "run", "plan": TWO, "ep": P.ref(s.ep), "lock": {"p": entry("1")}}))
        s.step, s.out = 0, {}
        return s

    def drive(s):
        while True:
            s.run()
            s.out |= replies(s.u)
            if s.step == 0:
                (s.first,) = s.root.read(P.Call)
                s.u.send(s.a, P.Call(2, {"op": "withdraw", "package": "p"}))
                s.u.send(s.b, P.Call(3, {"op": "status"}))
            elif s.step == 1:
                assert 2 in s.out and s.state("conf").steps["a"].st == "sent", "decided while a is out"
                s.root.send(s.far, P.Reply(s.first.key, s.first.req, P.ok({"ep": None})))
            elif s.step == 2:
                (second,) = s.root.read(P.Call)
                assert second.req == TWO[1]["req"]
                s.root.send(s.far, P.Reply(second.key, second.req, P.ok({"ep": None})))
            else:
                return
            s.step += 1

    def holds(s):
        assert s.out[2] == P.ok({"withdrawn": "p", "policy": 1}) and s.out[3]["ok"]["phase"] == "running"
        assert s.out[1]["ok"]["phase"] == "done"
        x = s.state("conf")
        assert x.step is Control.SELECT and x.queued == [] and [c["op"] for c in x.changes] == ["run", "withdraw"]
        judged(s, ("root",))
    crash_everywhere(build, drive, holds)


def test_a_change_repeated_while_queued_waits_and_gets_the_recorded_answer():
    s = conf_bench()
    s.u.give(s.ep, via=s.a)
    s.u.send(s.a, P.Call(1, {"op": "run", "plan": TWO[:1], "ep": P.ref(s.ep), "lock": {"p": entry("1")}}))
    s.run()
    req = {"op": "withdraw", "package": "p"}
    s.u.send(s.a, P.Call(2, req))
    s.u.send(s.a, P.Call(2, req))
    s.run()
    outs = [m.out for m in s.u.read(P.Reply) if m.key == 2]
    x = s.state("conf")
    assert outs == [P.ok({"withdrawn": "p", "policy": 1})] * 2 and [c["op"] for c in x.changes] == ["run", "withdraw"]
    assert x.generation == 1 and len(x.record) == 1
    judged(s, ("root",))


def test_a_stop_during_a_run_fails_the_waiting_step_answers_and_ends():
    """B.8 ``stopped during a run``: FAIL_STEP fails ``b`` with ``ending``, the sent ``a`` is awaited, ANSWER_RUN, then
    ENDING gives every end back; with the Worker lost after every commit."""
    def build():
        s = conf_bench()
        s.u.give(s.ep, via=s.a)
        s.u.send(s.a, P.Call(1, {"op": "run", "plan": TWO, "ep": P.ref(s.ep)}))
        s.step, s.out = 0, {}
        return s

    def drive(s):
        while True:
            s.run()
            s.out |= replies(s.u)
            if s.step == 0:
                (s.first,) = s.root.read(P.Call)
                s.u.send(s.a, P.Stop())
            elif s.step == 1:
                x = s.state("conf")
                assert x.failed == "b" and x.steps["a"].st == "sent" and 1 not in s.out
                s.root.send(s.far, P.Reply(s.first.key, s.first.req, P.ok({"ep": None})))
            else:
                return
            s.step += 1

    def holds(s):
        out = s.out[1]["ok"]
        assert out["phase"] == "failed" and out["failed"] == "b" and out["steps"] == {"a": "done", "b": "failed"}
        assert s.root.read(P.Call) == [], "b was never sent"
        assert s.named("std.configurator") == [] and s.ep in s.u.endpoints
        judged(s, ("root",))
    crash_everywhere(build, drive, holds)


def test_upkeep_alone_never_changes_stopping_or_step(monkeypatch):
    """admin.md B.9 change 1: ``manage``'s other end given back is read by the guards of ``idle`` and ``select``; the
    bookkeeping decides nothing. Here during a run, its steps out, and with nothing under way."""
    shared, changed = Configurator.upkeep, []

    def watched(self, ctx):
        before = (ctx.state.stopping, {i: v.st for i, v in ctx.state.steps.items()})
        shared(self, ctx)
        if (ctx.state.stopping, {i: v.st for i, v in ctx.state.steps.items()}) != before:
            changed.append(before)
    monkeypatch.setattr(Configurator, "upkeep", watched)
    for running in (True, False):
        s = conf_bench()
        if running:
            conf_run(s)
            s.run()
            assert s.root.read(P.Call), "a step out"
        s.boss.give(s.m, via=s.m)
        s.run()
        assert s.state("conf").stopping if running else s.named("std.configurator") == []
        assert changed == []
        judged(s, ("root",) if running else ())


# ---- Provider ------------------------------------------------------------------------------------------------------


def test_pass_on_sends_every_provider_below_its_change_together_and_answer_follows():
    """PASS_ON sends both providers below their change in one commit; ANSWER answers once both answered; the Worker
    lost after any commit sends no change twice."""
    def build():
        s = prov_bench(subs=2)
        s.u.send(s.a, P.Call(1, withdraw(5)))
        s.step, s.out, s.calls = 0, {}, []
        return s

    def drive(s):
        while True:
            s.run()
            s.out |= replies(s.u)
            if s.step == 0:
                s.calls = [asked(s, 0), asked(s, 1)]
                assert [len(c) for c in s.calls] == [1, 1] and 1 not in s.out
                for i, (c,) in enumerate(s.calls):
                    answer(s, i, c, P.ok({"version": 5}))
            else:
                return
            s.step += 1

    def holds(s):
        assert s.out[1] == P.ok({"version": 5, "withdrawn": withdraw(5)["types"], "complete": True})
        assert asked(s, 0) == [] and asked(s, 1) == []
        x = s.state("prov")
        assert x.phase is ProviderPhase.SERVE and x.changes == [] and x.passing == []
        judged(s, ("sub0", "sub1"))
    crash_everywhere(build, drive, holds)


# ---- Registry ------------------------------------------------------------------------------------------------------


def test_a_request_read_outside_serve_waits_unread_and_serve_answers_it_in_its_commit():
    """registry.md II.5: what a handler would put in ``now`` while another state runs is left unread until SERVE, which
    serves it in the commit that reads it (Formal SEL5.2: ``now`` is empty in every committed state)."""
    s = System([Registry])
    s.keep = True
    a, b, e = s.channel(), s.channel(), s.channel()
    s.add("reg", Registry, RegistryState(admins={a[1]}), [a[1], b[1]])
    s.u, s.svc = s.outside("u", [a[0], b[0], e[1]]), s.outside("svc", [e[0]])
    s.u.give(e[1], via=a[0])
    s.u.send(a[0], P.Call(1, {"op": "register", "name": "x", "ep": P.ref(e[1])}))
    s.run()
    reg = s.executors["reg"]
    state = s.state("reg")
    state.phase = RegistryPhase.CONSENT     # as if a consent were due: the request waits for SERVE
    reg.data = codec.typed(Registry.type, state.to_value())
    s.u.send(b[0], P.Call(2, {"op": "lookup", "name": "x"}))
    s.run()
    out = replies(s.u)
    assert out[1] == P.ok() and "ok" in out[2] and s.state("reg").phase is RegistryPhase.SERVE
    judged(s)


def test_a_registry_forward_is_answered_only_by_pass_on_or_move_and_nothing_read_is_left_unserved():
    r = Registry()
    job = Job(E[1], 0, {"op": "resolve", "name": "x", "budget": 1})
    for phase, ok in [(RegistryPhase.PASS_ON, True), (RegistryPhase.MOVE, True), (RegistryPhase.SERVE, False),
                      (RegistryPhase.MEMBERS, False), (RegistryPhase.RETURN, False)]:
        before = RegistryState(phase=phase, calls=pending("forward", ""), forwards={0: job})
        assert r.check(before, RegistryState(phase=phase)) is ok, phase
    read = Answer(job, P.ok())
    assert r.check(RegistryState(), RegistryState(now=[job])) and not r.check(RegistryState(), RegistryState(upstream=[read]))
    passing = RegistryState(phase=RegistryPhase.PASS_ON)
    assert r.check(passing, RegistryState(phase=RegistryPhase.PASS_ON, upstream=[read])) and not r.check(passing, RegistryState(now=[job]))


def test_serve_starts_no_offer_consent_move_or_members_answer():
    """registry.md change 2: with a ``members`` read and a ``migrateOut`` waiting, the SERVE activation writes nothing
    and enters the state ``next_phase`` names; MEMBERS and OFFER answer them."""
    s = System([Registry])
    s.keep = True
    a, w = s.channel(), s.channel()
    s.add("reg", Registry, RegistryState(admins={a[1]}), [a[1], w[1]])
    s.u = s.outside("u", [a[0], w[0]])
    s.u.send(w[0], P.Member())
    s.run()
    reg, state = s.executors["reg"], s.state("reg")
    state.later = [Job(a[1], 1, {"op": "members"}), Job(a[1], 2, {"op": "migrateOut", "ep": P.ref(w[1]), "to": "peer"})]
    reg.data = codec.typed(Registry.type, state.to_value())
    n = len(s.journal)
    s.activate("reg")
    assert not [st for _, _, steps in s.journal[n:] for st in steps if isinstance(st, Write)], "SERVE sent nothing"
    assert s.state("reg").phase is RegistryPhase.MEMBERS
    s.run()
    assert replies(s.u) == {1: P.ok({"members": [P.ref(w[1])]}), 2: P.refused("bad_migration")}
    assert s.state("reg").phase is RegistryPhase.SERVE and s.state("reg").later == []


def test_upkeep_gives_back_no_end(monkeypatch):
    """registry.md change 4: an unregistered end goes back by RETURN, never by ``upkeep``."""
    shared, inside = Registry.upkeep, []

    def watched(self, ctx):
        transfer = ctx.transfer
        ctx.transfer = lambda e, via: inside.append(e)          # noqa: E731
        try:
            shared(self, ctx)
        finally:
            ctx.transfer = transfer
    monkeypatch.setattr(Registry, "upkeep", watched)
    s = System([Registry])
    s.keep = True
    a, e = s.channel(), s.channel()
    s.add("reg", Registry, RegistryState(admins={a[1]}, table={"x": Entry(e[0])}), [a[1], e[0]])
    s.u, s.svc = s.outside("u", [a[0]]), s.outside("svc", [e[1]])
    s.u.send(a[0], P.Call(1, {"op": "unregister", "name": "x"}))
    s.run()
    assert replies(s.u) == {1: P.ok()} and inside == []
    assert e[0] in s.svc.endpoints and s.state("reg").retired == set(), "given back by RETURN"
    judged(s)


# ---- Admin User ----------------------------------------------------------------------------------------------------


def test_admin_end_keeps_serving_what_was_taken_then_ending_gives_back():
    s = System([AdminUser])
    s.keep = True
    r = s.channel()
    s.add("admin", AdminUser, AdminState(ends={"root": r[0]}), [r[0]])
    s.root = s.outside("root", [r[1]])
    s.input("admin", json.dumps({"op": "call", "key": "a", "to": "root", "req": {"op": "list"}}).encode())
    s.input("admin", json.dumps({"op": "end", "key": "e"}).encode())
    s.run()
    x = s.state("admin")
    assert x.ending and x.phase is AdminPhase.SERVE and [c.about for c in x.calls.values()] == ["a"]
    (c,) = s.root.read(P.Call)
    s.root.send(r[1], P.Reply(c.key, c.req, P.ok({"entries": []})))
    s.run()
    assert s.named("std.admin") == [] and r[1].dual in s.root.endpoints
