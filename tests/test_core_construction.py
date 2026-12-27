"""The Registry, the Admin User and the Provider in one process: every order of arrival, a crash after every
commit, and the contract checkers on the whole history (``inprocess``)."""

from __future__ import annotations

import itertools
import json

import pytest
from entelia.standard import StandardExecutor, state
from entelia.testing.system import System, crash_everywhere
from entelia_core.admin import AdminState, AdminUser
from entelia_core.provider import ConfiguredProvider, ProviderState
from entelia_core.registry import Entry, Phase, Registry, RegistryState
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Answer, Job, Service, ServiceState
from inprocess import Timed, judged, replies

MEMBER = ("is not a member: u has",)  # the member is the test itself


class Echo(Service[ServiceState], StandardExecutor[ServiceState]):
    """A service behind a registry's entry or a provider's grant."""

    type = "t.echo"
    OPS = frozenset({"say"})

    def asked(self, ctx, job):
        self.answer_later(ctx, job, P.ok({"said": job.req["text"]}))

    @state
    def serve(self, ctx):
        self.tend(ctx)


PROGRAMS = [Registry, AdminUser, ConfiguredProvider, Echo]


def system() -> System:
    s = System(PROGRAMS)
    s.keep = True
    return s


# ---- the Registry ------------------------------------------------------------------------------------


def two_levels() -> System:
    """``child``, whose environment is ``root``, which names ``echo``. The test is ``u``: an admin of ``root``
    (``s.a``) and a user of ``child`` (``s.b``)."""
    s = system()
    a, b, up, e = (s.channel() for _ in range(4))
    s.add("root", Registry, RegistryState(table={"echo": Entry(e[0], {"kind": "echo"})}, admins={a[1]}, approved=["std.registry"]),
          [a[1], up[1], e[0]])
    s.add("child", Registry, RegistryState(environment=up[0]), [b[1], up[0]])
    s.add("echo", Echo, ServiceState(), [e[1]])
    s.u, s.a, s.b, s.out = s.outside("u", [a[0], b[0]]), a[0], b[0], {}
    return s


def test_what_a_registry_answers_with_a_crash_after_every_commit():
    resolve = lambda name, budget: {"op": "resolve", "name": name, "budget": budget}  # noqa: E731
    asked = [("b", resolve("echo", 1)), ("b", resolve("echo", 3)), ("b", resolve("echo", 0)), ("b", {"op": "lookup", "name": "echo"}),
             ("b", {"op": "grantAdmin"}), ("a", {"op": "grantAdmin"}),
             ("a", {"op": "create", "name": "below", "type": "std.registry", "init": {"environment": "$grant:echo"}}),
             ("a", {"op": "list"}), ("b", {"op": "nonsense"}), ("b", resolve("nothing", 5)), ("b", resolve("echo", -1)),
             ("a", {"op": "list", "filter": {"kind": "echo"}})]

    def build():
        s = two_levels()
        for k, (end, req) in enumerate(asked):
            s.u.send(getattr(s, end), P.Call(k, req))
        s.u.send(s.b, b"\x00junk")
        return s

    def drive(s):
        s.run()
        s.out |= replies(s.u)
        if 0 in s.out and "said" not in s.out:
            s.out["said"] = None
            s.u.send(P.ep(P.ok_end(s.out[0])), P.Call(100, {"op": "say", "text": "hello"}))
            s.run()
            s.out |= replies(s.u)

    def holds(s):
        o = s.out
        assert all("ok" in o[k] for k in (0, 1, 5, 6, 7)) and o[100] == P.ok({"said": "hello"})
        assert o[2] == o[3] == o[9] == P.refused("not_found") and o[4] == P.refused("not_permitted")
        assert o[8] == P.refused("unknown_op") and o[10] == P.refused("bad_request")
        assert o[11] == P.ok({"entries": [["echo", {"kind": "echo"}]]})
        assert s.state("child").strays == 1 and s.state("child").record == []
        assert len(s.named("std.registry")) == 3 and len(s.state("root").admins) == 2
        judged(s)
    assert crash_everywhere(build, drive, holds) > 10


def test_everything_read_together_is_forwarded_and_passed_on_in_its_commit():
    """SEL5.2 and SEL5.3 (the rule ``in-commit`` judges every state): as many forwards as were read, and as many
    answers passed on, in one commit each."""
    s = two_levels()
    for k in range(6):
        s.u.send(s.b, P.Call(k, {"op": "resolve", "name": "echo" if k % 2 else "x", "budget": 2}))
    s.activate("child")
    assert [m.req["budget"] for m in s.sent(P.Call) if m.req["op"] == "resolve"] == [1] * 6
    assert sum(bool(steps) for _, _, steps in s.journal) == 1
    s.run()
    out = replies(s.u)
    assert [P.outcome(out[k]) for k in range(6)] == ["refused", "ok"] * 3
    judged(s)


def test_the_same_call_again_waits_while_the_first_is_asked_upstream():
    s = two_levels()
    req = {"op": "resolve", "name": "echo", "budget": 1}
    for _ in range(2):
        s.u.send(s.b, P.Call(5, req))
    s.activate("child")
    assert len(s.state("child").forwards) == 1
    s.run()
    assert [P.outcome(m.out) for m in s.u.read(P.Reply)] == ["ok", "ok"]  # a lookup keeps no record: served again
    judged(s)


def test_a_change_repeated_has_no_second_effect():
    s = two_levels()
    made = {"op": "create", "name": "r", "type": "std.registry", "init": {}}
    for req in (made, made, {**made, "name": "other"}, {"op": "unregister", "name": "x"}):
        s.u.send(s.a, P.Call(1 if req["op"] == "create" else 2, req))
        s.run()
        s.out.setdefault("all", []).extend(m.out for m in s.u.read(P.Reply))
    assert s.out["all"] == [P.ok(), P.ok(), P.refused("conflict"), P.refused("not_found")]
    assert len(s.named("std.registry")) == 3 and len(s.state("root").record) == 2
    s.u.send(s.a, P.Release(3))
    s.run()
    assert s.state("root").record == []
    judged(s, ("caller/key-reused",))


def test_a_name_registered_while_it_was_asked_upstream_is_answered_from_the_table():
    """``ResolveResult``: ``not_found`` only for a name with no entry in the view."""
    s = two_levels()
    s.u.send(s.b, P.Call(1, {"op": "resolve", "name": "x", "budget": 2}))
    s.activate("child")
    (end,) = [e for e in s.executors["child"].endpoints if e.dual == s.b]
    state = s.state("child")
    state.table = {"x": Entry(end)}  # registered meanwhile (leading back to the test)
    s.executors["child"].data = Registry.initial.__func__(_Any, state)
    s.run()
    assert "ok" in replies(s.u)[1]


class _Any(Registry):
    """A registry in the middle of its work, as a test sets it."""

    def check(self, before, after):
        return True


_Any.State = RegistryState


def registry(requests, order, start):
    """The requests and a ``Stop``, all there at once. ``order`` permutes the keys (and so the order in which the
    SDK offers the calls), ``start`` rotates where it begins: together, every order."""
    s = system()
    a, m, w = s.channel(), s.channel(), s.channel()
    s.add("reg", _Any, RegistryState(table={"echo": Entry(m[0])}, admins={a[1]}, members={w[1]}, approved=["std.registry"]),
          [a[1], m[0], w[1]])
    s.add("echo", Echo, ServiceState(), [m[1]])
    s.u, s.a, s.w, s.out = s.outside("u", [a[0], w[0]]), a[0], w[0], {}
    s._right = start
    for key, r in zip(order, requests, strict=True):
        s.u.send(s.a, P.Call(key, r))
    s.u.send(s.a, P.Stop())
    return s


REQUESTS = [{"op": "grantAdmin"}, {"op": "create", "name": "r2", "type": "std.registry", "init": {}}, {"op": "members"}]


@pytest.mark.parametrize("order", list(itertools.permutations(range(3))), ids=str)
@pytest.mark.parametrize("start", range(4))
def test_a_request_beside_stop_is_served_in_its_commit_in_every_order(order, start):
    def drive(s):
        s.run()
        s.out |= replies(s.u)

    def holds(s):
        grant, create, members = (s.out[k] for k in order)
        assert "ok" in grant and create == P.ok() and members == P.ok({"members": [P.ref(s.w.dual)]})
        x = s.state("reg")
        assert x.stopping and x.phase is Phase.SERVE and x.members == {s.w.dual}, "it ends only once its member has left"
        assert P.ep(P.ok_end(grant)).dual in x.admins and "r2" in x.table
        judged(s, MEMBER)
    crash_everywhere(lambda: registry(REQUESTS, order, start), drive, holds)


def test_stop_waits_for_members_and_forwards_then_everything_goes_back():
    def build():
        s = system()
        up, a, w = s.channel(), s.channel(), s.channel()
        s.add("reg", _Any, RegistryState(environment=up[0], admins={a[1]}, members={w[1]}), [up[0], a[1], w[1]])
        s.u, s.above = s.outside("u", [a[0], w[0]]), s.outside("above", [up[1]])
        s.a, s.w, s.up, s.out, s.left = a[0], w[0], up[1], {}, False
        s.u.send(s.w, P.Call(0, {"op": "resolve", "name": "x", "budget": 2}))
        s.u.send(s.a, P.Stop())
        return s

    def drive(s):
        s.run()
        for m in s.above.read(P.Call):
            assert m.req == {"op": "resolve", "name": "x", "budget": 1}
            s.above.send(s.up, P.Reply(m.key, m.req, P.refused("not_found")))
        s.run()
        s.out |= replies(s.u)
        if 0 in s.out and not s.left:
            assert s.named("std.registry") == ["reg"]
            s.left = True
            s.u.send(s.w, P.Leave())
        s.run()

    def holds(s):
        assert s.out == {0: P.refused("not_found")} and s.named("std.registry") == []
        assert {s.a, s.a.dual, s.w, s.w.dual} <= s.u.endpoints and {s.up, s.up.dual} <= s.above.endpoints
        judged(s, MEMBER)
    crash_everywhere(build, drive, holds)


def test_a_member_moves_between_registries():
    def build():
        s = system()
        a, w = s.channel(), s.channel()
        s.add("reg", _Any, RegistryState(admins={a[1]}, members={w[1]}, approved=["std.registry"]), [a[1], w[1]])
        s.u, s.a, s.w, s.out, s.step = s.outside("u", [a[0], w[0]]), a[0], w[0], {}, 0
        return s

    def drive(s):
        for k, r in enumerate([{"op": "create", "name": "other", "type": "std.registry", "init": {"migration": ["$self"]}, "mig": True},
                               {"op": "migrateOut", "ep": P.ref(s.w.dual), "to": "other"}, {"op": "members"},
                               {"op": "migrateOut", "ep": P.ref(s.a.dual), "to": "other"}]):
            if s.step == k:
                s.step += 1
                s.u.send(s.a, P.Call(k, r))
            s.run()
            s.out |= replies(s.u)

    def holds(s):
        assert s.out == {0: P.ok(), 1: P.ok(), 2: P.ok({"members": []}), 3: P.refused("bad_migration")}, s.out
        (other,) = [n for n in s.named("std.registry") if n != "reg"]
        assert s.state(other).members == {s.w.dual} and s.w.dual in s.executors[other].endpoints
        assert s.state("reg").offers == [] and s.state(other).consents == []
        judged(s, MEMBER)
    crash_everywhere(build, drive, holds)


def test_create_moves_no_member_and_only_an_admin_stops_a_registry():
    """SEL5.5: only a migration transfers a member's end."""
    s = system()
    a, w = s.channel(), s.channel()
    s.add("reg", _Any, RegistryState(table={"m": Entry(w[1])}, admins={a[1]}, members={w[1]}, approved=["std.registry"]), [a[1], w[1]])
    s.u = s.outside("u", [a[0], w[0]])
    s.u.send(a[0], P.Call(1, {"op": "create", "name": "n", "type": "std.registry", "init": {"environment": "$grant:m"}, "move": ["m"]}))
    s.u.send(w[0], P.Stop())
    s.run()
    assert replies(s.u) == {1: P.refused("bad_grant")}
    assert not s.state("reg").stopping and s.state("reg").strays == 1 and not s.incoming[w[1]], "read, and it means nothing (R4)"
    judged(s, MEMBER)


def test_members_answers_the_record_of_its_view():
    """SEL5.2 ``MembersResult``: a notice read in the commit is listed by a later one."""
    s = two_levels()
    w = s.channel()
    s.executors["root"].endpoints.add(w[1])
    s.u.endpoints.add(w[0])
    s.u.send(w[0], P.Member())
    s.u.send(s.a, P.Call(1, {"op": "members"}))
    s.run()
    assert replies(s.u) == {1: P.ok({"members": [P.ref(w[1])]})}
    judged(s, (*MEMBER, "a member notice through"))


def test_a_request_without_room_for_its_answer_waits_unread(monkeypatch):
    s = two_levels()
    s.run()
    full = Registry.full
    monkeypatch.setattr(Registry, "full", lambda self, s, req: True)
    s.u.send(s.b, P.Call(1, {"op": "resolve", "name": "echo", "budget": 1}))
    s.run()
    assert replies(s.u) == {} and s.incoming[s.b.dual]
    monkeypatch.setattr(Registry, "full", full)
    s.run()
    s.executors["child"].declared = None  # another Worker, with the room
    s.run()
    assert "ok" in replies(s.u)[1]


# ---- the Admin User ------------------------------------------------------------------------------------


def operator() -> System:
    s = system()
    root, child = s.channel(), s.channel()
    s.add("admin", AdminUser, AdminState(ends={"root": root[0]}), [root[0]])
    s.add("root", Registry, RegistryState(admins={root[1]}), [root[1]])
    s.waiting = s.outside("waiting", [child[1]])  # something that waits for its environment
    s.given = child
    return s


def order(s, **body) -> None:
    s.input("admin", json.dumps(body).encode())


def test_the_operator_calls_gives_and_delivers_with_a_crash_after_every_commit():
    call = lambda key, to, req, **more: {"op": "call", "key": key, "to": to, "req": req, **more}  # noqa: E731
    steps = [[call("a", "root", {"op": "grantAdmin"}), call("n", "nowhere", {"op": "list"}), call("b", "root", {"op": "grantAdmin"})],
             [call("g", "root", {"op": "register", "name": "me"}, give="a"), call("a", "root", {"op": "list"}),
              call("bl", "b", {"op": "list"}), {"op": "give_back", "key": "gb", "name": "b"}],
             [call("l", "root", {"op": "list"}), {"op": "deliver", "key": "d", "to": "root", "registry": "root"},
              call("self", "root", {"op": "list"}, give="root")], ]

    def build():
        s = operator()
        s.at = 0
        s.input("admin", b"not json")
        return s

    def drive(s):
        while True:
            s.run()
            if s.at == len(steps):
                return
            s.at += 1
            for body in steps[s.at - 1]:
                order(s, **body)

    def holds(s):
        x = s.state("admin")
        assert set(x.results) == {"a", "n", "g", "l", "d", "self", "b", "bl", "gb"} and x.orders == [] and x.calls == {}
        assert x.results["gb"] == P.ok() and "ok" in x.results["bl"] and "b" not in x.ends and x.returning == []
        assert s.executors["admin"].endpoints == set(x.ends.values()), "the end given back by RETURN is not held"
        assert x.results["n"] == x.results["self"] == P.refused("no_such_end")
        assert x.results["g"] == P.ok() and "a" not in x.ends and "a" not in s.state("root").table
        assert x.results["l"] == P.ok({"entries": [["me", None]]}) and "d" in x.results["d"]["ok"]
        assert not s.inputs["admin"]
        judged(s)
    crash_everywhere(build, drive, holds)


def test_a_key_is_used_once():
    s = operator()
    for name in ("x", "y"):
        order(s, op="call", key="k", to="root", req={"op": "unregister", "name": name})
    s.run()
    assert [m.req["name"] for m in s.sent(P.Call)] == ["x"] and s.state("admin").results == {"k": P.refused("not_found")}


# ---- the Provider --------------------------------------------------------------------------------------

REF = lambda name: {"$ref": name}  # noqa: E731
POLICIES = {
    "std.registry": {"init": {"environment": REF("handover"), "admins": [REF("self")], "table": {"echo": {"end": REF("grant:echo"), "desc": None}}},
                     "overrides": {}},
    "std.provider": {"init": {"policies": {"std.registry": {"init": {}, "overrides": {}}}}, "overrides": {}},
    "std.admin": {"init": {"ends": {"x": REF("grant:absent")}}, "overrides": {}},
    "std.configurator": {"init": {"nothing": 1}, "overrides": {}},
}


def provider(**fields) -> System:
    s = Timed(PROGRAMS)     # a call to a Provider below gets a std.wait (provider.md change 2): it sleeps, unactivated
    s.keep = True
    a, u, e = s.channel(), s.channel(), s.channel()
    s.add("prov", ConfiguredProvider, ProviderState(grants={"echo": e[0]}, policies=POLICIES, admin=a[1], **fields), [a[1], u[1], e[0]])
    s.add("echo", Echo, ServiceState(), [e[1]])
    s.u, s.a, s.p, s.out = s.outside("u", [a[0], u[0]]), a[0], u[0], {}
    return s


def prov(type_, **definition) -> dict:
    return {"op": "prov", "type": type_, "def": definition}


def test_a_child_is_made_with_the_ends_its_template_names_once_with_a_crash_after_every_commit():
    def build():
        s = provider()
        for k, req in enumerate([prov("std.registry"), prov("std.model"), prov("std.registry", table={}), prov("std.admin"),
                                 prov("std.configurator")]):
            s.u.send(s.p, P.Call(k, req))
        s.again, s.repeated = False, {}
        return s

    def read(s):
        for k, out in replies(s.u).items():
            (s.repeated if k in s.out else s.out)[k] = out

    def drive(s):
        s.run()
        read(s)
        if len(s.out) == 5 and not s.again:
            s.again = True
            s.u.send(s.p, P.Call(0, prov("std.registry")))  # the same call: the recorded answer
            s.u.send(s.p, P.Call(3, prov("std.registry")))  # its key with another request
            g = P.ep(P.ok_end(s.out[0]))
            s.u.send(g, P.Call(9, {"op": "lookup", "name": "echo"}))
        s.run()
        read(s)

    def holds(s):
        assert [s.out[k] for k in (1, 2, 3, 4)] == [P.refused(w) for w in ("not_allowed", "bad_def: table", "not_granted", "bad_init")]
        assert s.repeated == {0: s.out[0], 3: P.refused("conflict")}
        (child,) = s.named("std.registry")
        x, g = s.state(child), P.ep(P.ok_end(s.out[0]))
        assert x.environment == g.dual and g in s.u.endpoints  # InitLinked: the handover's far end
        assert {x.environment, *x.admins, x.table["echo"].end} <= s.executors[child].endpoints
        assert "ok" in s.out[9]
        judged(s, ("caller/key-reused",))
    crash_everywhere(build, drive, holds)


def test_the_withdrawal_policy_moves_one_version_at_a_time():
    s = provider()
    w = {"op": "withdraw", "types": ["std.registry"], "version": 1}
    script = [(s.p, w, P.refused("not_permitted")), (s.a, {**w, "version": 2}, P.refused("version_gap")), (s.a, {**w, "version": 0}, P.refused("bad_request")),
              (s.a, w, P.ok({"version": 1, "withdrawn": ["std.registry"], "complete": True})),
              (s.a, w, P.ok({"version": 1, "withdrawn": ["std.registry"], "complete": True})),
              (s.p, prov("std.registry"), P.refused("withdrawn")),
              (s.a, {**w, "op": "allow", "version": 2}, P.ok({"version": 2, "withdrawn": [], "complete": True})),
              (s.a, w, P.ok({"version": 2, "withdrawn": [], "complete": True})),  # an older version: acknowledged as it stands
              (s.a, {"op": "policy"}, P.ok({"version": 2, "withdrawn": [], "complete": 2, "subs": []}))]
    for k, (end, req, want) in enumerate(script):
        s.u.send(end, P.Call(k, req))
        s.run()
        assert replies(s.u) == {k: want}
    assert s.state("prov").changes == []    # no provider below lacks one (P8)
    judged(s)


def test_a_change_is_acknowledged_once_every_provider_below_has_it_with_a_crash_after_every_commit():
    """The provider below inherits the policy, learns each change in order, and is waited for; one that has ended is not."""
    def build():
        s = provider(withdrawn=["std.sandbox"], policy_version=3)
        s.sent_k = 0
        return s

    def drive(s):
        for k, (end, req) in enumerate([(s.p, prov("std.provider")), (s.a, {"op": "withdraw", "types": ["std.registry"], "version": 4}),
                                        (s.a, {"op": "allow", "types": ["std.registry"], "version": 5}), (s.a, {"op": "policy"})]):
            if s.sent_k == k:
                s.sent_k += 1
                s.u.send(end, P.Call(k, req))
            s.run()
            s.out |= replies(s.u)

    def holds(s):
        (below,) = [n for n in s.named("std.provider") if n != "prov"]
        x = s.state(below)
        assert x.policy_version == 5 and x.withdrawn == ["std.sandbox"] and x.changes == [] and s.state("prov").changes == []
        assert s.out[1] == P.ok({"version": 4, "withdrawn": ["std.registry", "std.sandbox"], "complete": True})
        assert s.out[3] == P.ok({"version": 5, "withdrawn": ["std.sandbox"], "complete": 5, "subs": [{"id": 0, "version": 5}]})
        judged(s)
    crash_everywhere(build, drive, holds)


def test_a_change_waits_for_a_provider_below_that_has_not_answered():
    s = provider()
    s.u.send(s.p, P.Call(0, prov("std.provider")))
    s.run()
    (below,) = [n for n in s.named("std.provider") if n != "prov"]
    s.u.send(s.a, P.Call(1, {"op": "withdraw", "types": ["x"], "version": 1}))
    s.activate("prov")
    s.activate("prov")
    assert 1 not in replies(s.u) and s.state("prov").passing
    s.activate(below)
    s.run()
    assert replies(s.u) == {1: P.ok({"version": 1, "withdrawn": ["x"], "complete": True})}
    judged(s)


def test_a_sessions_own_provider_ends_when_its_session_says_so():
    def build():
        s = system()
        a, u, e = s.channel(), s.channel(), s.channel()
        s.add("prov", ConfiguredProvider, ProviderState(grants={"echo": e[0]}, policies=POLICIES, parent=a[1]), [a[1], u[1], e[0]])
        s.add("echo", Echo, ServiceState(), [e[1]])
        s.u, s.a, s.p, s.out = s.outside("u", [a[0], u[0]]), a[0], u[0], {}
        s.u.send(s.p, P.Call(0, prov("std.registry")))
        s.u.send(s.p, P.Stop())  # not its parent: read, and means nothing
        s.run()
        assert not s.state("prov").stopping
        s.u.send(s.a, P.Stop())
        return s

    def drive(s):
        s.run()
        s.out |= replies(s.u)

    def holds(s):
        assert "ok" in s.out[0] and s.named("std.provider") == [] and {s.a, s.a.dual, s.p, s.p.dual} <= s.u.endpoints
        judged(s)
    crash_everywhere(build, drive, holds)


def test_a_prov_withdrawn_between_its_reading_and_its_service_makes_nothing():
    s = provider()
    job = Job(s.p.dual, 1, prov("std.registry"))

    class Middle(ConfiguredProvider):
        def check(self, before, after):
            return True
    s.executors["prov"].data = Middle.initial(ProviderState(policies=POLICIES, admin=s.a.dual, provs=[job], withdrawn=["std.registry"], policy_version=1))
    s.run()
    assert replies(s.u) == {1: P.refused("withdrawn")} and s.named("std.registry") == []
    assert s.state("prov").record == [Answer(job, P.refused("withdrawn"))]


# ---- the library's give_back -------------------------------------------------------------------------

class Leaver(Service[ServiceState], StandardExecutor[ServiceState]):
    """Gives every end back as soon as it runs, then terminates with none left."""

    type = "t.leaver"

    @state
    def serve(self, ctx):
        if not ctx.view.endpoints:
            return ctx.terminate()
        self.give_back(ctx)


def test_give_back_closes_a_channel_whose_two_ends_it_holds_and_gives_the_rest_back():
    """keyed.give_back over a view where a channel's other end has come back (both ends held): such a channel is closed
    once, at its ``+`` end, never given over itself (its other end is no longer this executor's after the close); every
    other end goes to the owner of its other end. As Model, Workspace, MCP and Auth ENDING do."""
    s = System([Leaver])
    s.keep = True
    a, back = s.channel(), s.channel()
    s.add("it", Leaver, ServiceState(), [a[1], back[1]])
    u = s.outside("u", [a[0], back[0]])
    u.give(back[0], via=back[0])                # the caller's end comes back: both ends of ``back`` at ``it``
    s.run()
    assert "it" not in s.executors and a[1] in u.endpoints
