"""The Registry, Admin and Provider as constructions (production.md A1–A2), on the program alone
(``translate``, no server): intake refusals, one entry per call, replies in any order, the keyed
record (repeat, conflict), and the checks that are not yet declared invariants."""

from __future__ import annotations

import json

from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_core.admin import AdminState, AdminUser, answered_once
from entelia_core.provider import ConfiguredProvider, ProviderState
from entelia_core.registry import Registry, RegistryState, forwarded_are_outstanding
from entelia_std import protocol as P

ADMIN, A, B, UP = (Endpoint(Init(i), "+") for i in range(4))
NAMES = {"admin": ADMIN, "a": A, "b": B, "up": UP}


def step(program, s, **chans: Payload):
    view = View(program.typed_state(s), {e: chans.get(n, Payload([])) for n, e in NAMES.items()})
    return translate(program, view, x=7, n=1, trace=True)


def settle(program, s, check=lambda s: True, **chans: Payload):
    """Commits until nothing more happens, checking ``check`` after each; returns the last state
    and every commit."""
    commits = []
    while True:
        c = step(program, s, **chans)
        chans = {}
        if c.kind != "step":
            return s, commits
        commits.append(c)
        s = c.states[-1]
        assert check(s), s


def written(commits, to: Endpoint | None = None, cls=P.Reply) -> list:
    out = []
    for c in commits:
        for st in c.steps:
            if type(st).__name__ == "Write" and (to is None or st.ep == to):
                for m, _ in st.value.items():
                    v = cls.from_bytes(m)
                    if type(v) is cls:
                        out.append(v)
    return out


def calls(*items: tuple[int, dict]) -> Payload:
    return Payload([m for k, req in items for m, n in P.Call(k, req).payload().items() for _ in range(n)])


# ---- Registry ----------------------------------------------------------------------------------------

def registry() -> RegistryState:
    return RegistryState(admins=[ADMIN], env=P.endpoint_env(UP.to_json()))


def test_registry_intake_refusals_and_malformed():
    s, commits = settle(Registry(), registry(), forwarded_are_outstanding,
                        a=Payload([m for m, _ in calls((1, {"op": "frobnicate"}), (2, {"op": "unregister", "name": "x"}),
                                                      (3, {"op": "resolve", "name": "x", "budget": -1})).items()]
                                  + [b"\x00junk"]))
    assert [m.out for m in written(commits, A)] == [P.refused("unknown_op"), P.refused("not_admin"),
                                                   P.refused("bad_request")]
    assert s.strays == 1 and s.work == [] and s.record == []


def test_forwards_answered_in_any_order():
    reg = Registry()
    s, commits = settle(reg, registry(), forwarded_are_outstanding,
                        a=calls((1, {"op": "resolve", "name": "x", "budget": 2})),
                        b=calls((1, {"op": "resolve", "name": "y", "budget": 2})))
    up = written(commits, UP, P.Call)
    assert sorted(m.req["name"] for m in up) == ["x", "y"] and {j["status"] for j in s.work} == {"forwarded"}
    second = next(m for m in up if m.req["name"] == "y")
    s, commits = settle(reg, s, forwarded_are_outstanding, up=P.Reply(second.key, second.req, P.refused("not_found")).payload())
    assert [m.out for m in written(commits, B)] == [P.refused("not_found")] and not written(commits, A)
    assert [j["req"]["name"] for j in s.work] == ["x"]


def test_one_entry_per_call_while_it_is_in_progress():
    reg = Registry()
    req = {"op": "resolve", "name": "x", "budget": 1}
    s, commits = settle(reg, registry(), forwarded_are_outstanding, a=calls((5, req), (5, req)))
    assert len(s.work) == 1 and len(written(commits, UP, P.Call)) == 1  # the second stays unread


def test_recorded_changes_repeat_and_conflict():
    reg = Registry()
    s, first = settle(reg, registry(), admin=calls((1, {"op": "unregister", "name": "x"})))
    s, again = settle(reg, s, admin=calls((1, {"op": "unregister", "name": "x"})))
    s, other = settle(reg, s, admin=calls((1, {"op": "unregister", "name": "y"})))
    assert [m.out for m in written(first + again + other, ADMIN)] == [P.refused("not_found"), P.refused("not_found"),
                                                                     P.refused("conflict")]
    assert len(s.record) == 1
    assert [r for c in again for r in c.rules if r in ("repeat", "change")] == ["repeat"]


def test_registry_declared_graph():
    d = Registry.describe()
    edges = {tuple(e) for e in d["keyed"]["work"]["edges"]}
    assert ("'accepted'", "'forwarded'") in edges and ("'offered'", "'consented'") in edges
    assert ("'accepted'", "'given'") not in edges  # a forward is answered only through its reply


# ---- Admin -------------------------------------------------------------------------------------------

def admin_step(s: AdminState, *bodies: dict):
    adm = AdminUser()
    view = View(adm.typed_state(s), {e: Payload([]) for e in NAMES.values()})
    return translate(adm, view, x=7, n=1, inputs=[(i, json.dumps(b).encode()) for i, b in enumerate(bodies)],
                     trace=True)


def test_admin_keeps_a_pending_key_and_refuses_unknown_ends():
    sent = {"status": "sent", "to": "r", "req": {"op": "lookup"}, "give": None}
    c = admin_step(AdminState(pending={"k": dict(sent)}), {"op": "deliver", "key": "k", "to": "x", "registry": "y"})
    assert c.states[-1].pending == {"k": sent}  # not overwritten (before: a deliver could)
    c = admin_step(AdminState(), {"op": "call", "key": "j", "to": "nowhere", "req": {"op": "lookup"}})
    s = c.states[-1]
    while (n := admin_step(s)).kind == "step":
        s = n.states[-1]
    assert s.pending == {} and s.results == {"j": P.refused("no_such_end")} and answered_once(s)


def test_provider_refuses_a_type_without_policy():
    prov = ConfiguredProvider()
    s, commits = settle(prov, ProviderState(), a=calls((1, {"op": "prov", "type": "std.model", "def": {}})))
    assert [m.out for m in written(commits, A)] == [P.refused("not_allowed")] and s.work == [] and s.record == []
