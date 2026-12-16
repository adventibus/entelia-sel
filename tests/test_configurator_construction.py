"""The Configurator as a construction (construction-review.md R3), on the program alone
(``translate``, no server): admission reserves, replies are read only as answers to their own calls
in any order, a failure stops new steps and drains the sent ones, and the declared graph is the
one taken (the SDK refuses any other edge)."""

from __future__ import annotations

from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_core.configurator import Configurator, ConfiguratorState
from entelia_std import protocol as P

ADMIN, OTHER, ROOT = Endpoint(Init(0), "+"), Endpoint(Init(1), "+"), Endpoint(Init(2), "+")
PLAN = [{"id": "a", "to": "root", "req": {"op": "lookup", "name": "x"}},
        {"id": "b", "to": "root", "req": {"op": "lookup", "name": "y"}},
        {"id": "c", "to": "root", "req": {"op": "lookup", "name": "z"}, "after": ["a", "b"]}]
RUN = {"op": "run", "plan": PLAN, "ep": P.ref(ROOT)}


def step(s: ConfiguratorState, **chans: Payload):
    p = Configurator()
    view = View(p.typed_state(s), {e: chans.get(n, Payload([])) for n, e in
                                   (("admin", ADMIN), ("other", OTHER), ("root", ROOT))})
    return translate(p, view, x=7, n=1, trace=True)


def written(commit, to: Endpoint | None = None) -> list:
    out = []
    for st in commit.steps:
        if type(st).__name__ == "Write" and (to is None or st.ep == to):
            for m, _ in st.value.items():
                for cls in (P.Reply, P.Call):
                    v = cls.from_bytes(m)
                    if type(v) is cls:
                        out.append(v)
                        break
    return out


def settle(s: ConfiguratorState, **chans: Payload):
    """Commits until nothing more happens; returns the last state and every commit."""
    commits = []
    while True:
        c = step(s, **chans)
        chans = {}
        if c.kind != "step":
            return s, commits
        commits.append(c)
        s = c.states[-1]


def reply_to(call: P.Call, out: dict) -> Payload:
    return P.Reply(call.key, call.req, out).payload()


def test_a_second_run_in_the_same_commit_is_refused_not_overwritten():
    c = step(ConfiguratorState(), admin=P.Call(1, RUN).payload(), other=P.Call(2, RUN).payload())
    s = c.states[-1]
    assert c.rules[:2] == ["start", "refuse_run"]
    assert s.phase == "running" and s.run["key"] in (1, 2)
    refusals = [m.out for m in written(c) if isinstance(m, P.Reply)]
    assert refusals == [P.refused("already_run")]


def test_replies_in_any_order_then_the_dependent_step():
    s, commits = settle(ConfiguratorState(), admin=P.Call(1, RUN).payload())
    sent = [m for c in commits for m in written(c, ROOT) if isinstance(m, P.Call)]
    assert [m.req["name"] for m in sent] == ["x", "y"] and s.phase == "running"
    a, b = sent
    s, _ = settle(s, root=reply_to(b, P.ok()))  # b answers first
    assert {i: v["st"] for i, v in s.steps.items()} == {"a": "sent", "b": "done", "c": "waiting"}
    s, commits = settle(s, root=reply_to(a, P.ok()))
    c_call = [m for c in commits for m in written(c, ROOT) if isinstance(m, P.Call)]
    assert [m.req["name"] for m in c_call] == ["z"]
    s, commits = settle(s, root=reply_to(c_call[0], P.ok()))
    assert s.phase == "done" and s.ends == {}
    [answer] = [m for c in commits for m in written(c, ADMIN)]
    assert answer.out["ok"]["phase"] == "done" and answer.out["ok"]["ep"] == P.ref(ROOT)


def test_a_failure_stops_new_steps_and_drains_the_sent_ones():
    s, commits = settle(ConfiguratorState(), admin=P.Call(1, RUN).payload())
    a, b = [m for c in commits for m in written(c, ROOT) if isinstance(m, P.Call)]
    s, commits = settle(s, root=reply_to(a, P.refused("nope")))
    assert s.phase == "failing" and s.failed == "a"
    assert not [m for c in commits for m in written(c, ADMIN)]  # not answered while b is outstanding
    s, commits = settle(s, root=reply_to(b, P.ok()))  # the sent step settles; c is never sent
    assert s.phase == "failed" and s.steps["c"]["st"] == "waiting"
    assert not [m for c in commits for m in written(c, ROOT) if isinstance(m, P.Call)]
    [answer] = [m for c in commits for m in written(c, ADMIN)]
    assert answer.out["ok"]["phase"] == "failed" and answer.out["ok"]["steps"] == {"a": "failed", "b": "done",
                                                                                    "c": "waiting"}


def test_a_reply_echoing_another_request_is_not_an_answer():
    s, commits = settle(ConfiguratorState(), admin=P.Call(1, RUN).payload())
    a, _ = [m for c in commits for m in written(c, ROOT) if isinstance(m, P.Call)]
    forged = P.Reply(a.key, {"op": "lookup", "name": "other"}, P.ok()).payload()
    s, _ = settle(s, root=forged)
    assert s.steps["a"]["st"] == "sent" and s.strays == 1


def test_unknown_operations_and_malformed_messages():
    c = step(ConfiguratorState(), admin=P.Call(1, {"op": "frobnicate"}).payload(), other=Payload([b"\x00junk"]))
    assert sorted(r for r in c.rules if r) == sorted(["Server.unknown_op", "Invalid.invalid", "Server.send_answers"])
    assert [m.out for m in written(c, ADMIN)] == [P.refused("unknown_op")] and c.states[-1].strays == 1


def test_the_declared_construction():
    d = Configurator.describe()
    assert d["control"] == {"field": "phase"}
    assert [f["fragment"] for f in d["fragments"]] == ["Server", "OWN", "Caller", "Invalid"]
    rules = {r["rule"]: r for r in d["rules"]}
    assert rules["start"]["source"] == ["'idle'"] and rules["start"]["target"] == ["'running'"]
    assert rules["finish_failed"]["source"] == ["'failing'"] and rules["finish_failed"]["target"] == ["'failed'"]
