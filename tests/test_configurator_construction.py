"""The Configurator in one process: admission reserves, steps without a dependency are out together and
answered in any order, a failure sends nothing more and waits for what was sent, every end goes back with the
answer, and a crash after every commit changes none of it."""

from __future__ import annotations

import pytest
from entelia.errors import ProgramError
from entelia.testing.system import System, crash_everywhere
from entelia_core.configurator import Configurator, ConfiguratorState, Control, Phase, Step
from entelia_core.registry import Registry, RegistryState
from entelia_std import protocol as P
from inprocess import judged, replies

PLAN = [{"id": "a", "to": "root", "req": {"op": "lookup", "name": "x"}},
        {"id": "b", "to": "root", "req": {"op": "lookup", "name": "y"}},
        {"id": "c", "to": "root", "req": {"op": "lookup", "name": "z"}, "after": ["a", "b"]}]


def system(plan=PLAN, root: type | None = None) -> System:
    """The configurator, the administrator (``s.u``, through ``s.a``; another end ``s.b``), and Root: the test
    (``s.root``), or a registry of which ``s.ep`` is an admin end."""
    s = System([Configurator, Registry])
    s.keep = True
    a, b, r = s.channel(), s.channel(), s.channel()
    s.add("conf", Configurator, ConfiguratorState(), [a[1], b[1]])
    s.u = s.outside("u", [a[0], b[0], r[0]])
    s.a, s.b, s.ep, s.far, s.out = a[0], b[0], r[0], r[1], {}
    if root is None:
        s.root = s.outside("root", [r[1]])
    else:
        s.add("root", root, RegistryState(admins={r[1]}, approved=["std.registry"]), [r[1]])
    s.run_ = {"op": "run", "plan": plan, "ep": P.ref(s.ep), "namespace": "ns"}
    return s


def start(s) -> None:
    s.u.give(s.ep, via=s.a)
    s.u.send(s.a, P.Call(1, s.run_))


def asked(s) -> dict[str, P.Call]:
    """What the test, as Root, is asked."""
    return {m.req["name"]: m for m in s.root.read(P.Call)}


def answer(s, call, out) -> None:
    s.root.send(s.far, P.Reply(call.key, call.req, out))


def test_a_second_run_is_refused_not_overwritten():
    s = system()
    start(s)
    s.run()
    s.u.send(s.b, P.Call(2, s.run_))
    s.run()
    assert replies(s.u) == {2: P.refused("already_run")} and s.state("conf").run.key == 1
    assert s.state("conf").phase is Phase.RUNNING
    judged(s)


@pytest.mark.parametrize("first,then", ["ab", "ba"])
def test_replies_in_any_order_then_the_dependent_step(first, then):
    s = system()
    start(s)
    s.run()
    sent = dict(zip("ab", (m for _, m in sorted(asked(s).items())), strict=True))
    answer(s, sent[first], P.ok())
    s.run()
    assert {i: v.st for i, v in s.state("conf").steps.items()} == {first: "done", then: "sent", "c": "waiting"}
    answer(s, sent[then], P.ok())
    s.run()
    answer(s, asked(s)["z"], P.ok())
    s.run()
    x, out = s.state("conf"), replies(s.u)[1]["ok"]
    assert x.phase is Phase.DONE and x.ends == {} and x.run is None
    assert out == {"phase": "done", "failed": None, "steps": dict.fromkeys("abc", "done"), "left": {}, "ep": P.ref(s.ep)}
    assert s.ep in s.u.endpoints
    judged(s)


def test_a_failure_sends_nothing_more_and_waits_for_what_was_sent():
    s = system()
    start(s)
    s.run()
    sent = asked(s)
    answer(s, sent["x"], P.refused("nope"))
    s.run()
    assert s.state("conf").phase is Phase.FAILING and s.state("conf").failed == "a" and replies(s.u) == {}
    answer(s, sent["y"], P.ok())
    s.run()
    out = replies(s.u)[1]["ok"]
    assert asked(s) == {} and s.state("conf").phase is Phase.FAILED
    assert out["phase"] == "failed" and out["failed"] == "a" and out["steps"] == {"a": "failed", "b": "done", "c": "waiting"}
    judged(s)


def test_a_step_that_can_never_go_fails_the_run_as_blocked():
    s = system([{"id": "a", "to": "missing", "req": {"op": "list"}}])
    start(s)
    s.run()
    assert replies(s.u)[1]["ok"]["steps"] == {"a": "failed"} and s.state("conf").steps["a"].out == P.refused("blocked")


def test_a_reply_that_echoes_another_request_is_no_answer():
    s = system()
    start(s)
    s.run()
    call = asked(s)["x"]
    s.root.send(s.far, P.Reply(call.key, {"op": "lookup", "name": "other"}, P.ok()))
    s.run()
    assert s.state("conf").steps["a"].st == "sent" and s.state("conf").strays == 1


def test_what_it_refuses():
    s = system()
    for k, req in enumerate([{"op": "frobnicate"}, {"op": "run", "plan": []}, {"op": "run", "plan": PLAN}, {"op": "uninstall", "package": "x"}]):
        s.u.send(s.a, P.Call(k, req))
    s.u.send(s.a, b"\x00junk")
    s.run()
    assert [v["refused"] for _, v in sorted(replies(s.u).items())] == ["unknown_op", "bad_plan", "no_admin_end", "not_configured"]
    assert s.state("conf").strays == 1 and s.state("conf").phase is Phase.IDLE


def test_a_whole_plan_on_a_registry_with_a_crash_after_every_commit():
    """Ends received, used, given and returned: each step takes effect once, and the administrator has its end back."""
    plan = [{"id": "s1", "to": "root", "req": {"op": "create", "name": "r", "type": "std.registry", "init": {}}},
            {"id": "s2", "to": "root", "req": {"op": "lookup", "name": "r"}, "after": ["s1"]},
            {"id": "s3", "to": "s2", "req": {"op": "list"}, "after": ["s2"]},
            {"id": "s4", "to": "root", "req": {"op": "register", "name": "alias"}, "give": "s2", "after": ["s3"]},
            {"id": "s5", "to": "root", "req": {"op": "lookup", "name": "r"}, "after": ["s1"]},
            {"id": "s6", "deliver": True, "to": "s5", "registry": "root", "after": ["s5"]}]

    def build():
        s = system(plan, Registry)
        start(s)
        s.asked = False
        return s

    def drive(s):
        s.run()
        s.out |= replies(s.u)
        if not s.asked:
            s.asked = True
            for k, op in enumerate(("status", "namespace"), 2):
                s.u.send(s.b, P.Call(k, {"op": op}))
        s.run()
        s.out |= replies(s.u)

    def holds(s):
        out = s.out[1]["ok"]
        assert out["phase"] == "done" and set(out["steps"].values()) == {"done"} and set(out["left"]) == {"s5"}
        assert {P.ep(out["ep"]), P.ep(out["left"]["s5"])} <= s.u.endpoints and s.state("conf").ends == {}
        assert s.out[2]["ok"]["phase"] == "done" and s.out[3] == P.ok({"namespace": "ns"})
        assert len(s.named("std.registry")) == 2 and sorted(s.state("root").table) == ["alias", "r"]
        judged(s)
    assert crash_everywhere(build, drive, holds) > 20


def test_a_step_moves_forward_only():
    conf = Configurator()
    at = lambda st: ConfiguratorState(step=Control.SELECT, phase=Phase.RUNNING, steps={"a": Step(st)})  # noqa: E731
    assert conf.check(at("waiting"), at("done")) and not conf.check(at("done"), at("failed"))
    assert not conf.check(at("waiting"), at("sent")), "sent with no call outstanding"
    with pytest.raises(ProgramError):
        Configurator.initial(at("waiting"))
