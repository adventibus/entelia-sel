"""The Registry against registry.md Part II (format 4): request schemas, paged listings with a table version, the
approved types judged from committed state (D2), unregistered ends given back, member notices only from callers, and
notices from the wrong end read with no effect. In one process, with the contract checkers on every history."""

from __future__ import annotations

import pytest
from entelia.testing.system import System, crash_everywhere
from entelia_core import registry as registry_module
from entelia_core.registry import Entry, Phase, Registry, RegistryState
from entelia_std import protocol as P
from entelia_std.keyed import ServiceState
from entelia_std.runtime import NotHere
from inprocess import judged, replies
from test_core_construction import Echo, _Any

MEMBER = ("is not a member: u has",)
# Formal SEL8 D1 (the ``registry/list`` checker) requires one listing to show every match; a page cut by ``limit``
# (registry.md §4.3, README §7) shows only some, by design. Only that complaint is set aside, and only where a page
# was cut: the conflict between the paged contract and D1 is reported, not resolved here.
CUT_PAGE = ("matches the filter and is not listed",)


def bench(entries: int = 1, approved=("std.registry",), **fields) -> System:
    """Root with ``entries`` names for one Echo service; the test holds an admin end ``s.a`` and a use end ``s.b``."""
    s = System([Registry, Echo])
    s.keep = True
    a, b, e = s.channel(), s.channel(), s.channel()
    table = {f"n{i:04}": Entry(e[0], {"i": i % 3}) for i in range(entries)}
    s.add("root", Registry, RegistryState(table=table, admins={a[1]}, approved=list(approved), **fields), [a[1], b[1], e[0]])
    s.add("echo", Echo, ServiceState(), [e[1]])
    s.u, s.a, s.b, s.e, s.out = s.outside("u", [a[0], b[0]]), a[0], b[0], e, {}
    return s


def ask(s, end, *reqs) -> dict:
    for k, req in reqs:
        s.u.send(end, P.Call(k, req))
    s.run()
    return replies(s.u)


def test_each_malformed_request_is_bad_request_and_changes_nothing():
    s = bench()
    before = s.state("root")
    out = ask(s, s.a, (1, {"op": "lookup"}), (2, {"op": "lookup", "name": "n0000", "extra": 1}), (3, {"op": "register", "name": 5}),
              (4, {"op": "create", "name": "x", "type": "std.registry"}), (5, {"op": "list", "limit": 0}),
              (6, {"op": "approve", "types": ["x" * 129], "at": 1}), (7, {"op": "approve", "types": [], "at": 0}),
              (8, {"op": "list", "cursor": 3}), (9, {"op": "migrateOut", "to": "x"}))
    assert out == {k: P.refused("bad_request") for k in range(1, 10)}
    after = s.state("root")
    assert (after.table, after.version, after.approved, after.record) == (before.table, before.version, before.approved, [])
    assert ask(s, s.b, (10, {"op": "approve", "types": [], "at": 1})) == {10: P.refused("not_permitted")}
    judged(s)


def test_a_thousand_entries_are_listed_completely_across_pages():
    s = bench(1000)
    names, cursor, k = [], None, 0
    while True:
        k += 1
        req = {"op": "list", "limit": 128, **({"cursor": cursor} if cursor else {})}
        page = ask(s, s.b, (k, req))[k]["ok"]
        assert "truncated" not in page and len(page["entries"]) <= 128
        names += [n for n, _ in page["entries"]]
        cursor = page.get("next")
        if cursor is None:
            break
    assert names == sorted(s.state("root").table) and len(names) == 1000 and k == 8
    filtered = ask(s, s.b, (100, {"op": "list", "filter": {"i": 1}}))[100]["ok"]
    assert len(filtered["entries"]) == 256 and filtered["next"] == "0:n0766"      # the default limit
    rest = ask(s, s.b, (101, {"op": "list", "filter": {"i": 1}, "cursor": filtered["next"]}))[101]["ok"]
    assert len(rest["entries"]) == 77 and "next" not in rest
    judged(s, CUT_PAGE)


def test_a_change_between_pages_makes_the_next_page_stale():
    s = bench(5)
    first = ask(s, s.b, (1, {"op": "list", "limit": 2}))[1]["ok"]
    assert [n for n, _ in first["entries"]] == ["n0000", "n0001"] and first["next"] == "0:n0001"
    assert ask(s, s.a, (2, {"op": "unregister", "name": "n0004"})) == {2: P.ok()}
    assert ask(s, s.b, (3, {"op": "list", "cursor": first["next"]})) == {3: P.refused("cursor_stale")}
    again = ask(s, s.b, (4, {"op": "list"}))[4]["ok"]
    assert len(again["entries"]) == 4 and "next" not in again and s.state("root").version == 1
    judged(s, CUT_PAGE)


def test_approve_replaces_the_list_only_at_a_higher_version_and_a_repeat_gets_its_answer():
    def build():
        s = bench(approved=["std.registry"], approved_at=3)
        s.at, s.got = 0, []
        return s

    script = [(1, {"op": "approve", "types": ["a.b"], "at": 2}), (2, {"op": "approve", "types": ["a.b"], "at": 3}),
              (3, {"op": "approve", "types": ["z", "a.b", "z"], "at": 4}), (3, {"op": "approve", "types": ["z", "a.b", "z"], "at": 4}),
              (3, {"op": "approve", "types": ["q"], "at": 9}), (4, {"op": "create", "name": "r", "type": "std.registry", "init": {}})]

    def drive(s):
        for i, (k, req) in enumerate(script):
            if s.at == i:
                s.at += 1
                s.u.send(s.a, P.Call(k, req))
            s.run()
            s.got += [m.out for m in s.u.read(P.Reply)]

    def holds(s):
        assert s.got == [P.ok({"at": 3}), P.ok({"at": 3}), P.ok({"at": 4}), P.ok({"at": 4}), P.refused("conflict"),
                         P.refused("not_approved")]
        x = s.state("root")
        assert x.approved == ["a.b", "z"] and x.approved_at == 4 and s.named("std.registry") == ["root"]
        judged(s, ("caller/key-reused",))
    crash_everywhere(build, drive, holds)


def test_create_is_judged_by_the_approved_list_alike_on_every_worker(monkeypatch):
    """R13: outside ``approved``, ``not_approved`` whatever the Worker has installed."""
    for here in (True, False):
        s = bench(approved=["std.registry"])
        monkeypatch.setattr(registry_module, "known", lambda t, here=here: here)
        out = ask(s, s.a, (1, {"op": "create", "name": "m", "type": "std.model", "init": {}}))
        assert out == {1: P.refused("not_approved")} and "m" not in s.state("root").table
        judged(s)


def test_an_approved_type_on_a_worker_without_its_descriptor_commits_nothing(monkeypatch):
    """R13: the Worker without the descriptor raises ``NotHere`` before C1; one with it makes the child, once."""
    s = bench()
    s.run()
    commits = len(s.journal)
    s.u.send(s.a, P.Call(1, {"op": "create", "name": "r", "type": "std.registry", "init": {}}))
    s.u.send(s.b, P.Call(2, {"op": "lookup", "name": "n0000"}))
    monkeypatch.setattr(registry_module, "known", lambda t: False)
    with pytest.raises(NotHere):
        s.activate("root")
    assert len(s.journal) == commits and replies(s.u) == {} and len(s.incoming[s.a.dual]) == 1
    monkeypatch.undo()
    s.run()
    out = replies(s.u)
    assert out[1] == P.ok() and "ok" in out[2] and len(s.named("std.registry")) == 2
    judged(s)


def test_an_unregistered_end_goes_back_to_its_service_and_lent_ends_keep_working():
    """R7."""
    s = bench()
    lent = P.ep(ask(s, s.b, (1, {"op": "lookup", "name": "n0000"}))[1]["ok"]["ep"])
    assert ask(s, s.a, (2, {"op": "unregister", "name": "n0000"})) == {2: P.ok()}
    x = s.state("root")
    assert x.retired == set() and x.table == {} and s.e[0] not in s.executors["root"].endpoints
    s.u.send(lent, P.Call(3, {"op": "say", "text": "still"}))
    s.run()
    assert replies(s.u) == {3: P.ok({"said": "still"})}
    judged(s)


def test_an_end_two_names_hold_stays_until_the_last_name_goes():
    s = bench(2)
    assert ask(s, s.a, (1, {"op": "unregister", "name": "n0000"})) == {1: P.ok()}
    assert s.e[0] in s.executors["root"].endpoints and s.state("root").retired == set()
    assert ask(s, s.a, (2, {"op": "unregister", "name": "n0001"})) == {2: P.ok()}
    assert s.e[0] not in s.executors["root"].endpoints
    judged(s)


def test_member_notices_count_only_from_callers():
    """R12: a ``member`` from an entry's end, the registry above or a migration end, and a ``leave`` from a non-member,
    are counted strays and change no record."""
    s = System([Registry, Echo])
    s.keep = True
    a, e, up, mig, w = (s.channel() for _ in range(5))
    s.add("root", Registry, RegistryState(table={"svc": Entry(e[0])}, admins={a[1]}, environment=up[0], migration={mig[0]}),
          [a[1], e[0], up[0], mig[0], w[1]])
    s.svc, s.above, s.peer = s.outside("svc", [e[1]]), s.outside("above", [up[1]]), s.outside("peer", [mig[1]])
    s.u = s.outside("u", [a[0], w[0]])
    s.svc.send(e[1], P.Member())
    s.above.send(up[1], P.Member())
    s.peer.send(mig[1], P.Member())
    s.u.send(w[0], P.Leave())
    s.run()
    x = s.state("root")
    assert x.members == set() and x.strays == 4
    s.u.send(w[0], P.Member())
    s.run()
    s.u.send(w[0], P.Member())         # already a member
    s.run()
    assert s.state("root").members == {w[1]} and s.state("root").strays == 5
    judged(s, (*MEMBER, "a member notice through", "svc", "above", "peer"))


def test_notices_from_the_wrong_end_are_read_and_the_channel_can_close():
    """R4, R9, R10: a ``Stop`` through a use end, a stray ``offer`` and an ``env`` are consumed; then the caller's end
    given back closes its channel."""
    s = bench()
    s.u.send(s.b, P.Stop())
    s.u.send(s.b, P.Offer("mu", P.ref(s.b)))
    s.u.send(s.b, P.Env(P.ref(s.b)))
    s.run()
    x = s.state("root")
    assert not x.stopping and x.strays == 3 and not s.incoming[s.b.dual]
    s.u.give(s.b, via=s.b)
    s.run()
    assert s.b not in s.executors["root"].endpoints and s.b.dual not in s.executors["root"].endpoints
    judged(s)


def test_lookups_changes_and_pages_with_a_crash_after_every_commit():
    def build():
        s = bench(3)
        s.u.send(s.b, P.Call(1, {"op": "lookup", "name": "n0001"}))
        s.u.send(s.a, P.Call(2, {"op": "unregister", "name": "n0002"}))
        s.u.send(s.b, P.Call(3, {"op": "list", "limit": 1}))
        s.u.send(s.a, P.Call(4, {"op": "approve", "types": ["std.registry", "t.x"], "at": 1}))
        return s

    def drive(s):
        s.run()
        s.out |= replies(s.u)

    def holds(s):
        assert "ok" in s.out[1] and s.out[2] == P.ok() and s.out[4] == P.ok({"at": 1})
        page = s.out[3]["ok"]
        assert len(page["entries"]) == 1 and "next" in page
        x = s.state("root")
        assert sorted(x.table) == ["n0000", "n0001"] and x.approved == ["std.registry", "t.x"]
        assert x.now == [] and x.upstream == []
        judged(s, CUT_PAGE)
    assert crash_everywhere(build, drive, holds) >= 3


# ---- registry.md II.9 changes 1-3: PASS_ON, MEMBERS, ends that came with an answer nobody can take ---------------

ABOVE = ("above",)          # the registry above, played by the test


def forwarding(**fields) -> System:
    """``reg``, whose registry above the test plays (``s.above`` through ``s.up``; it holds ``s.svc``, an end to an
    Echo, to pass down), with a use end ``s.b`` and an admin end ``s.a`` held by the test (``u``)."""
    s = System([Registry, Echo])
    s.keep = True
    a, b, up, e = (s.channel() for _ in range(4))
    s.add("reg", Registry, RegistryState(environment=up[0], admins={a[1]}, approved=["std.registry"], **fields), [a[1], b[1], up[0]])
    s.add("echo", Echo, ServiceState(), [e[1]])
    s.u, s.above = s.outside("u", [a[0], b[0]]), s.outside("above", [up[1], e[0]])
    s.a, s.b, s.up, s.svc, s.out, s.step = a[0], b[0], up[1], e[0], {}, 0
    return s


def pass_down(s, call) -> None:
    """The registry above answers a forward with its end to the Echo."""
    s.above.give(s.svc, via=s.up)
    s.above.send(s.up, P.Reply(call.key, call.req, P.ok({"ep": P.ref(s.svc)})))


RESOLVE = {"op": "resolve", "name": "x", "budget": 2}


def test_a_forwarded_answer_is_passed_on_by_pass_on_in_its_commit():
    """change 1: SERVE leaves a forwarded answer unread; PASS_ON passes it on in the commit that reads it, and a
    request read in that activation waits unread for SERVE. Then with the Worker lost after every commit."""
    s = forwarding()
    s.u.send(s.b, P.Call(1, RESOLVE))
    s.run()
    (c,) = s.above.read(P.Call)
    pass_down(s, c)
    s.activate("reg")
    assert s.state("reg").phase is Phase.PASS_ON and replies(s.u) == {} and s.incoming[s.up.dual], "SERVE does not read it"
    s.u.send(s.b, P.Call(2, {"op": "lookup", "name": "x"}))
    s.activate("reg")
    out = replies(s.u)
    x = s.state("reg")
    assert "ok" in out[1] and 2 not in out and s.incoming[s.b.dual], "passed on; the request waits for SERVE"
    assert x.phase is Phase.SERVE and x.forwards == {} and x.upstream == [] and x.now == []
    s.run()
    assert replies(s.u) == {2: P.refused("not_found")}
    judged(s, ABOVE)

    def build():
        s = forwarding()
        s.u.send(s.b, P.Call(1, RESOLVE))
        return s

    def drive(s):
        while True:
            s.run()
            s.out |= replies(s.u)
            if s.step == 0:
                (c,) = s.above.read(P.Call)
                pass_down(s, c)
                s.u.send(s.b, P.Call(2, {"op": "lookup", "name": "x"}))
            elif s.step == 1:
                s.u.send(P.ep(P.ok_end(s.out[1])), P.Call(3, {"op": "say", "text": "down"}))
            else:
                return
            s.step += 1

    def holds(s):
        assert "ok" in s.out[1] and s.out[2] == P.refused("not_found") and s.out[3] == P.ok({"said": "down"})
        assert s.above.read(P.Call) == [], "one forward"
        x = s.state("reg")
        assert x.phase is Phase.SERVE and x.forwards == x.calls == {} and x.upstream == x.now == []
        judged(s, ABOVE)
    crash_everywhere(build, drive, holds)


def test_members_is_answered_from_the_committed_record_by_its_own_state():
    """change 1: SERVE answers no ``members`` read; MEMBERS does, listing a member whose notice came with it."""
    s = bench()
    w = s.channel()
    s.executors["root"].endpoints.add(w[1])
    s.u.endpoints.add(w[0])
    s.u.send(w[0], P.Member())
    s.u.send(s.a, P.Call(1, {"op": "members"}))
    s.activate("root")
    assert replies(s.u) == {} and s.state("root").phase is Phase.MEMBERS
    s.activate("root")
    assert replies(s.u) == {1: P.ok({"members": [P.ref(w[1])]})} and s.state("root").phase is Phase.SERVE
    judged(s, (*MEMBER, "a member notice through"))

    def build():
        s = bench()
        w = s.channel()
        s.executors["root"].endpoints.add(w[1])
        s.u.endpoints.add(w[0])
        s.w = w
        s.u.send(w[0], P.Member())
        s.u.send(s.a, P.Call(1, {"op": "members"}))
        return s

    def drive(s):
        s.run()
        s.out |= replies(s.u)

    def holds(s):
        assert s.out == {1: P.ok({"members": [P.ref(s.w[1])]})} and s.state("root").later == []
        judged(s, (*MEMBER, "a member notice through"))
    crash_everywhere(build, drive, holds)


def test_a_forward_answered_after_its_requester_moved_gives_the_end_back():
    """change 3: the member that asked moved to another registry (its forward answered ``migrated``); the late answer
    from above matches no call, is counted, and the end it brings goes back to its service."""
    s = System([Registry, Echo])
    s.keep = True
    a, w, up, e = (s.channel() for _ in range(4))
    s.add("reg", _Any, RegistryState(environment=up[0], admins={a[1]}, members={w[1]}, approved=["std.registry"]),
          [a[1], w[1], up[0]])
    s.add("echo", Echo, ServiceState(), [e[1]])
    s.u, s.above = s.outside("u", [a[0], w[0]]), s.outside("above", [up[1], e[0]])
    s.up, s.svc = up[1], e[0]
    create = {"op": "create", "name": "other", "type": "std.registry", "init": {"migration": ["$self"]}, "mig": True}
    assert ask(s, a[0], (1, create)) == {1: P.ok()}
    s.u.send(w[0], P.Call(2, RESOLVE))
    s.run()
    (c,) = s.above.read(P.Call)
    out = ask(s, a[0], (3, {"op": "migrateOut", "ep": P.ref(w[1]), "to": "other"}))
    assert out == {2: P.refused("migrated"), 3: P.ok()}
    strays = s.state("reg").strays
    pass_down(s, c)
    s.run()
    x = s.state("reg")
    assert x.returning == [] and x.strays == strays + 1 and x.calls == {}
    assert e[0] not in s.executors["reg"].endpoints and e[0] not in s.above.endpoints, "back to its service"
    judged(s, (*MEMBER, *ABOVE))


def test_a_forward_answered_after_its_requester_left_gives_the_end_back():
    """change 3: the requester gave its end back while its question was out; the answer from above has nobody to go
    to, and the end it brings goes back to its service, with the requester's channel closed."""
    s = forwarding()
    s.u.send(s.b, P.Call(1, RESOLVE))
    s.run()
    (c,) = s.above.read(P.Call)
    s.u.give(s.b, via=s.b)
    s.run()
    assert s.state("reg").forwards, "still asked: the channel stays"
    pass_down(s, c)
    s.run()
    x = s.state("reg")
    assert x.forwards == x.calls == {} and x.returning == []
    assert s.svc not in s.executors["reg"].endpoints and s.svc not in s.above.endpoints, "back to its service"
    assert s.b not in s.executors["reg"].endpoints and s.b.dual not in s.executors["reg"].endpoints
    judged(s, ABOVE)
