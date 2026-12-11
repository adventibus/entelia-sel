"""The contract checkers find violations (they are not vacuous): each is fed a history with one
injected fault."""

import copy

from entelia_conformance import checks


def snap(states: dict, channels: dict | None = None) -> checks.Snapshot:
    s = checks.Snapshot({"executors": {}, "channels": channels or {}})
    s.states = copy.deepcopy(states)
    return s


def ref(x, sign):
    return {"chan": {"alloc": [x, 0, 1]}, "sign": sign}


def chan(plus, minus):
    return {"+": {"owner": plus, "h": []}, "-": {"owner": minus, "h": []}}


DONE = {"via": ref(1, "-"), "key": 0, "req": {"op": "run", "argv": ["x"]}, "st": "done", "out": {"ok": {}}, "x": 1}


def test_tool_records():
    a = snap({"s": ("std.sandbox", {"record": []})})
    b = snap({"s": ("std.sandbox", {"record": [DONE]})})  # entered as done: H_NR's precondition broken
    assert any("not as an intent" in v for v in checks.tool_records([a, b]))
    c = snap({"s": ("std.sandbox", {"record": [{**DONE, "out": {"ok": {"other": 1}}}]})})
    assert any("changed" in v for v in checks.tool_records([b, c]))
    assert any("removed" in v for v in checks.tool_records([b, a]))


def user(**requests):
    return {"principal": "alice", "alias": "session.a", "requests": requests, "r": None, "scoped": {}, "children": {}, "target": {"type": "std.agent"},
            "delegations": [], "calls": []}


ALLOW = {"alice": ["session:task", "session:delegate", "use:sandbox"], "bob": ["session:task", "session:respond"]}


def allow(p, a):
    return a in ALLOW.get(p, [])


def test_ingress():
    r = {"digest": "d", "status": "done", "out": {"ok": {}}, "by": "alice", "op": "task"}
    a = snap({"u": ("std.session", user(k=r))})

    def check(*xs):
        return checks.ingress([a, *[snap({"u": ("std.session", x)}) for x in xs]], allow)

    assert any("went back" in v for v in check(user(k={**r, "status": "accepted"})))
    assert any("changed" in v for v in check(user(k={**r, "digest": "e"})))
    assert any("removed" in v for v in check(user()))
    # a request of another principal without a delegation, and one without Allow
    assert any("neither the principal" in v for v in check(user(k=r, b={**r, "by": "bob"})))
    assert any("without Allow" in v for v in check(user(k=r, c={**r, "op": "respond"})))
    # a delegation that no admitted request of the principal made; then one that did
    sneaky = {**user(k=r), "delegations": [["bob", ["task"]]]}
    assert any("without the principal's request" in v for v in check(sneaky))
    made = {**user(k=r, g={**r, "op": "delegate"}), "delegations": [["bob", ["task"]]]}
    assert check(made) == []
    assert any("neither the principal" in v for v in check({**made, "requests": {**made["requests"], "b": {**r, "by": "bob"}}}))
    assert check(made, {**made, "requests": {**made["requests"], "b": {**r, "by": "bob"}}}) == []


def test_dispatch_grounding():
    acc = {"digest": "d", "status": "accepted", "out": None, "by": "alice", "op": "task", "text": "hi"}
    u0 = {**user(k=acc), "r": ref(1, "+")}
    call = {"key": 0, "req": {"op": "task", "text": "hi"}, "via": ref(2, "+"), "request": "k"}
    states = {"u": ("std.session", u0), "r": ("std.registry", {"D": []}),
              "a": ("std.agent", {"env": {"endpoint": ref(3, "+")}})}
    channels = {"alloc:1:0:1": chan("u", "r"), "alloc:2:0:1": chan("u", "a"), "alloc:3:0:1": chan("a", "r")}
    disp = {**u0, "requests": {"k": {**acc, "status": "dispatched"}}, "calls": [call]}
    good = snap({**states, "u": ("std.session", disp)}, channels)
    assert checks.ingress([snap(states, channels), good], allow) == []
    wrong = {**disp, "calls": [{**call, "req": {"op": "task", "text": "other"}}]}
    assert any("carrying the accepted" in v for v in
               checks.ingress([snap(states, channels), snap({**states, "u": ("std.session", wrong)}, channels)], allow))
    elsewhere = {**channels, "alloc:3:0:1": chan("a", "x")}
    assert any("not to a std.agent of this session" in v for v in
               checks.ingress([snap(states, elsewhere), snap({**states, "u": ("std.session", disp)}, elsewhere)], allow))


def test_table_and_confinement():
    sp = {"grants": {"model": ref(5, "+"), "sandbox": ref(6, "+"), "workspace": ref(7, "+")},
          "services": [{"name": "model", "kind": "shared", "grant": "model"},
                       {"name": "sandbox", "kind": "provisioned", "grant": "sandbox", "call": {}},
                       {"name": "workspace", "kind": "scoped", "grant": "workspace", "call": {}}],
          "descriptions": {"model": {"kind": "model"}},
          "sessions": {"a": {"status": "created", "principal": "alice"}, "b": {"status": "created", "principal": "bob"}}}
    u1 = {**user(), "r": ref(1, "+"), "scoped": {"workspace": ref(11, "+")}}
    u2 = {**user(), "principal": "bob", "alias": "session.b", "r": ref(2, "+")}
    r1 = {"D": [["model", ref(10, "+"), "dup"], ["sandbox", ref(9, "+"), "dup"]], "desc": {"model": {"kind": "model"}},
          "admins": [ref(1, "-")]}
    states = {"sp": ("std.sessions", sp), "u1": ("std.session", u1), "r1": ("std.registry", r1),
              "u2": ("std.session", u2), "r2": ("std.registry", {"D": [], "admins": [ref(2, "-")]}),
              "m": ("std.model", {}), "sb": ("std.sandbox", {}),
              "w": ("std.workspace", {"scopes": [[ref(4, "-"), "/users/bob", "rw"]]})}
    channels = {"alloc:1:0:1": chan("u1", "r1"), "alloc:2:0:1": chan("u2", "r2"), "alloc:3:0:1": chan("r1", "u2"),
                "alloc:4:0:1": chan("r1", "w"), "alloc:5:0:1": chan("sp", "m"), "alloc:6:0:1": chan("sp", "p"),
                "alloc:7:0:1": chan("sp", "w"), "alloc:9:0:1": chan("r1", "sb"), "alloc:10:0:1": chan("r1", "m"),
                "alloc:11:0:1": chan("u1", "w")}
    every = lambda p, a: True  # noqa: E731

    def at_r1(states, channels=channels, allow=every):
        return [v for v in checks.table_granted([snap(states, channels)], allow) if "r1" in v or "u1" in v]

    s = snap(states, channels)
    assert checks.sessions(s) == {"u1": "alice", "r1": "alice", "sb": "alice", "u2": "bob", "r2": "bob"}
    assert at_r1(states) == []
    assert any("are not the allowed" in v for v in at_r1(states, allow=lambda p, a: a != "use:sandbox"))
    assert any("scoped ends" in v for v in at_r1(states, allow=lambda p, a: a != "use:workspace"))
    assert any("does not lead to the granted service" in v
               for v in at_r1(states, {**channels, "alloc:10:0:1": chan("r1", "sb")}))  # provenance
    assert any("descriptions" in v for v in at_r1({**states, "r1": ("std.registry", {**r1, "desc": {}})}))
    assert any("AdminInitial" in v for v in at_r1({**states, "r1": ("std.registry", {**r1, "admins": []})}))
    found = checks.confinement([s])
    assert any("joins sessions of alice and bob" in v for v in found)
    assert any("/users/bob reachable from alice" in v for v in found)


def test_member_records():
    e = ref(7, "-")  # the registry's end; the member's environment end is its dual
    states = {"r": ("std.registry", {"members": [e]}), "a": ("std.agent", {"env": {"endpoint": ref(7, "+")}})}
    channels = {"alloc:7:0:1": chan("a", "r")}
    assert checks.member_records([snap(states, channels)]) == []
    states["a"] = ("std.agent", {"env": {"pending": ref(8, "-")}})  # not its parent: a stale record
    assert any("is not a member" in v for v in checks.member_records([snap(states, channels)]))


def test_acyclic():
    states = {"a": ("std.registry", {"env": {"endpoint": ref(1, "+")}}),
              "b": ("std.registry", {"env": {"endpoint": ref(2, "+")}})}
    channels = {"alloc:1:0:1": chan("a", "b"), "alloc:2:0:1": chan("b", "c")}
    assert checks.acyclic([snap(states, channels)]) == []
    channels["alloc:2:0:1"] = chan("b", "a")
    assert any("cycle" in v for v in checks.acyclic([snap(states, channels)]))
