"""The contract checkers find violations (they are not vacuous): each is fed a history with one
injected fault."""

import copy
from pathlib import Path

import pytest
from entelia.wire import Endpoint, Init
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
    assert any(v.startswith("[tool/entry-removed]") for v in checks.tool_records([b, a]))


def test_tool_records_enforce_the_release_rule_exactly():
    """SEL4 T0′: an entry goes only below its end's ``low``, ``low`` rises only by a ``release``
    of that bound read through the end (gone from the channel), never falls, and no entry is
    created below it."""
    from entelia_std import protocol as P
    from entelia.wire import Payload
    via = ref(1, "-")
    e = lambda k: {"via": via, "key": k, "req": {"op": "read"}, "st": "done", "out": {"ok": {}}, "x": None}  # noqa: E731
    rel = lambda b: [{"msg": m["msg"], "count": m["count"]} for m in P.Release(b).payload().to_json()]  # noqa: E731
    buffered = {"alloc:1:0:1": {"+": {"owner": "c", "h": []}, "-": {"owner": "w", "h": rel(2)}}}
    empty = {"alloc:1:0:1": chan("c", "w")}
    a = snap({"w": ("std.workspace", {"record": [e(0), e(1), e(2)]})}, buffered)
    b = snap({"w": ("std.workspace", {"record": [e(2)], "low": [[via, 2]]})}, empty)
    assert checks.tool_records([a, b]) == []  # the release read, the entries below it gone
    unread = snap({"w": ("std.workspace", {"record": [e(2)], "low": [[via, 2]]})}, buffered)
    assert any("without reading release(2)" in v for v in checks.tool_records([a, unread]))
    no_release = snap({"w": ("std.workspace", {"record": [e(0), e(1), e(2)]})}, empty)
    assert any(v.startswith("[tool/entry-removed]") for v in checks.tool_records([no_release, snap({"w": ("std.workspace", {"record": [e(2)]})}, empty)]))
    above = snap({"w": ("std.workspace", {"record": [e(0)], "low": [[via, 2]]})}, empty)
    assert any(v.startswith("[tool/entry-removed]") for v in checks.tool_records([a, above]))  # entry 2 is not below 2
    fell = snap({"w": ("std.workspace", {"record": [e(2)], "low": [[via, 1]]})}, empty)
    assert any("decreased" in v for v in checks.tool_records([b, fell]))
    new_below = snap({"w": ("std.workspace", {"record": [e(2), e(1)], "low": [[via, 2]]})}, empty)
    assert any("created below" in v for v in checks.tool_records([b, new_below]))
    assert Payload  # imported for the wire form above


WORK, CONTROL, BOBS = "a" * 32, "c" * 32, "b" * 32  # lane ids (request-identity.md §2)


def lane(owner: str = "alice", at: int = 0, kind: str = "work", low: int | None = None, by: str | None = None,
         open_: bool = True) -> dict:
    return {"owner": owner, "kind": kind, "from": at, "low": at if low is None else low, "to": at + 1024, "by": by,
            "open": open_, "over": False}


def user(requests: dict | None = None, lanes: dict | None = None) -> dict:
    """A revision-5 ``U`` (request-identity.md §2): alice's work lane [0, 1024) and control lane
    [1024, 2048), bob's work lane [2048, 3072), unless ``lanes`` says otherwise; ``requests`` keyed
    by the decimal ``seq``."""
    lanes = {WORK: lane(), CONTROL: lane(at=1024, kind="control"), BOBS: lane("bob", 2048)} if lanes is None else lanes
    return {"principal": "alice", "alias": "session.a", "requests": requests or {}, "r": None, "scoped": {}, "children": {},
            "target": {"type": "std.agent"}, "delegations": [], "calls": [], "lanes": lanes,
            "next_seq": max([x["to"] for x in lanes.values()], default=0), "bytes": 0}


def found(tag: str, problems: list[str]) -> bool:
    """The ``ingress`` rule ``tag`` (request-identity.md §7) was reported, not merely something."""
    return any(p.startswith(f"[ingress/{tag}]") for p in problems)


ALLOW = {"alice": ["session:task", "session:delegate", "session:release", "session:reserve", "session:lane_close", "use:sandbox"],
         "bob": ["session:task", "session:respond"]}


def allow(p, a):
    return a in ALLOW.get(p, [])


def test_ingress():
    """§7 rules 10 (``existing``: I2, I4, authorization by the earlier state), 8 and 9, on the
    states alone (no input evidence)."""
    r = {"digest": "d", "status": "done", "out": {"ok": {}}, "by": "alice", "op": "task"}
    a = snap({"u": ("std.session", user({"0": r}))})

    def check(*xs):
        return checks.ingress([a, *[snap({"u": ("std.session", x)}) for x in xs]], allow)

    assert check(user({"0": r})) == []
    assert any("went back" in v for v in check(user({"0": {**r, "status": "accepted"}})) if v.startswith("[ingress/existing]"))
    assert found("existing", check(user({"0": {**r, "digest": "e"}})))
    assert found("results", check(user({"0": {**r, "out": {"ok": {"other": 1}}}})))
    assert found("entry-removed", check(user()))
    # a request of another user without a delegation (in bob's own lane), and one without Allow
    bob = {**r, "by": "bob", "status": "accepted", "out": None}
    assert any("neither the principal" in v for v in check(user({"0": r, "2048": bob})))
    assert any("without Allow" in v for v in check(user({"0": r, "1024": {**r, "op": "respond"}})))
    # a delegation that no admitted request of the principal made; then one that did
    sneaky = {**user({"0": r}), "delegations": [["bob", ["task"]]]}
    assert any("without the principal's request" in v for v in check(sneaky) if v.startswith("[ingress/existing]"))
    made = {**user({"0": r, "1": {**r, "op": "delegate"}}), "delegations": [["bob", ["task"]]]}
    assert check(made) == []
    # the delegation authorizes nothing in the commit that adds it (I0: the earlier state's)
    assert any("neither the principal" in v for v in check({**made, "requests": {**made["requests"], "2048": bob}}))
    assert check(made, {**made, "requests": {**made["requests"], "2048": bob}}) == []


def test_dispatch_grounding():
    acc = {"digest": "d", "status": "accepted", "out": None, "by": "alice", "op": "task", "text": "hi"}
    u0 = {**user({"0": acc}), "r": ref(1, "+")}
    call = {"key": 0, "req": {"op": "task", "text": "hi"}, "via": ref(2, "+"), "request": 0}  # the call names its seq
    states = {"u": ("std.session", u0), "r": ("std.registry", {"D": []}),
              "a": ("std.agent", {"env": {"endpoint": ref(3, "+")}})}
    channels = {"alloc:1:0:1": chan("u", "r"), "alloc:2:0:1": chan("u", "a"), "alloc:3:0:1": chan("a", "r")}
    disp = {**u0, "requests": {"0": {**acc, "status": "dispatched"}}, "calls": [call]}
    good = snap({**states, "u": ("std.session", disp)}, channels)
    assert checks.ingress([snap(states, channels), good], allow) == []
    wrong = {**disp, "calls": [{**call, "req": {"op": "task", "text": "other"}}]}
    assert any(v.startswith("[ingress/existing]") and "carrying the accepted" in v for v in
               checks.ingress([snap(states, channels), snap({**states, "u": ("std.session", wrong)}, channels)], allow))
    elsewhere = {**channels, "alloc:3:0:1": chan("a", "x")}
    assert any("not to a std.agent of this session" in v for v in
               checks.ingress([snap(states, elsewhere), snap({**states, "u": ("std.session", disp)}, elsewhere)], allow))


def test_a_file_request_is_one_call_through_the_sessions_workspace():
    """``file``: exactly the admitted Workspace call, through the session's scoped workspace end."""
    req = {"op": "read", "path": "/users/alice/a.txt"}
    acc = {"digest": "d", "status": "accepted", "out": None, "by": "alice", "op": "file", "file": req}
    ws, other = ref(5, "+"), ref(6, "+")
    u0 = {**user({"0": acc}), "session": "a", "scoped": {"auth": other, "workspace": ws},
          "descs": {"workspace": {"kind": "workspace"}, "auth": {"kind": "auth"}}}
    ALLOW["alice"].append("session:file")
    try:
        def check(call):
            disp = {**u0, "requests": {"0": {**acc, "status": "dispatched"}}, "calls": [call]}
            return checks.ingress([snap({"u": ("std.session", u0)}), snap({"u": ("std.session", disp)})], allow)
        sent = {**req, "origin": "a"}  # with the session the ledger is told (external-effects.md X3)
        good = {"key": 0, "req": sent, "via": ws, "request": 0}
        assert check(good) == []
        assert any("accepted file request" in v for v in check({**good, "req": {**req, "path": "/users/bob/a.txt"}}))
        assert any("accepted file request" in v for v in check({**good, "via": other}))
        assert any("accepted file request" in v for v in check({**good, "req": {**sent, "origin": "b"}}))
    finally:
        ALLOW["alice"].remove("session:file")


def test_table_and_confinement():
    sp = {"grants": {"model": ref(5, "+"), "sandbox": ref(6, "+"), "workspace": ref(7, "+")},
          "services": [{"name": "model", "kind": "shared", "grant": "model"},
                       {"name": "sandbox", "kind": "provisioned", "grant": "sandbox", "call": {}},
                       {"name": "workspace", "kind": "scoped", "grant": "workspace", "call": {}}],
          "descriptions": {"model": {"kind": "model"}},
          "sessions": {"a": {"status": "created", "principal": "alice", "allowed": ["model", "sandbox", "workspace"]},
                       "b": {"status": "created", "principal": "bob", "allowed": []}}}
    u1 = {**user(), "session": "a", "r": ref(1, "+"), "scoped": {"workspace": ref(11, "+")},
          "env": {"endpoint": ref(1, "+")}}
    u2 = {**user(), "principal": "bob", "session": "b", "alias": "session.b", "r": ref(2, "+"),
          "env": {"endpoint": ref(2, "+")}}
    r1 = {"D": [["model", ref(10, "+"), "dup"], ["sandbox", ref(9, "+"), "dup"]], "desc": {"model": {"kind": "model"}},
          "admins": [ref(1, "-")]}
    states = {"sp": ("std.sessions", sp), "u1": ("std.session", u1), "r1": ("std.registry", r1),
              "u2": ("std.session", u2), "r2": ("std.registry", {"D": [], "admins": [ref(2, "-")]}),
              "m": ("std.model", {}), "sb": ("std.sandbox", {}),
              "w": ("std.workspace", {"scopes": [[ref(4, "-"), "/users/bob", "rw"]]})}
    channels = {"alloc:1:0:1": chan("u1", "r1"), "alloc:2:0:1": chan("u2", "r2"), "alloc:3:0:1": chan("r1", "u2"),
                "alloc:4:0:1": chan("r1", "w"), "alloc:5:0:1": chan("sp", "m"), "alloc:6:0:1": chan("sp", "p"),
                "alloc:7:0:1": chan("sp", "w"), "alloc:9:0:1": chan("r1", "sb"), "alloc:10:0:1": chan("r1", "m"),
                "alloc:11:0:1": chan("u1", "w"), "alloc:12:0:1": chan("p", "sb")}  # p made sb
    every = lambda p, a: True  # noqa: E731

    def at_r1(states, channels=channels, allow=every):
        return [v for v in checks.table_granted([snap(states, channels)], allow) if "r1" in v or "u1" in v]

    s = snap(states, channels)
    assert checks.sessions(s) == {"u1": "alice", "r1": "alice", "sb": "alice", "u2": "bob", "r2": "bob"}
    assert at_r1(states) == []
    # strict: the table is the decision the Provider recorded; the decision is the policy's
    assert any("not the policy's" in v for v in at_r1(states, allow=lambda p, a: a != "use:sandbox"))

    def decided(names, sessions=None):
        a = {"status": "created", "principal": "alice", "allowed": names} if names is not None \
            else {"status": "created", "principal": "alice"}
        return {**states, "sp": ("std.sessions", {**sp, "sessions": {**sp["sessions"], "a": a, **(sessions or {})}})}
    assert any("are not the allowed" in v for v in at_r1(decided(["model", "workspace"])))
    assert any("scoped ends" in v for v in at_r1(decided(["model", "sandbox"])))
    assert any("recorded no decision" in v for v in at_r1(decided(None)))
    # U a member of R: its environment is its own end toward R
    assert any("not a member of its registry" in v for v in at_r1({**states, "u1": ("std.session", {**u1, "env": None})}))
    # a failed construction records the ends it leaves with the Provider
    failed = decided(["model", "sandbox", "workspace"], {"c": {"status": "failed", "principal": "carol", "allowed": []}})
    assert any("without the record of its ends" in v for v in checks.table_granted([snap(failed, channels)], every))
    failed["sp"][1]["sessions"]["c"]["left"] = ["sandbox"]
    assert not any("without the record" in v for v in checks.table_granted([snap(failed, channels)], every))
    assert any("does not lead to the granted service" in v
               for v in at_r1(states, {**channels, "alloc:10:0:1": chan("r1", "sb")}))  # provenance
    assert any("descriptions" in v for v in at_r1({**states, "r1": ("std.registry", {**r1, "desc": {}})}))
    assert any("AdminInitial" in v for v in at_r1({**states, "r1": ("std.registry", {**r1, "admins": []})}))
    # provenance: a provisioned entry leads to a child of the granted provider
    assert any("child of the granted provider" in v
               for v in at_r1(states, {k: c for k, c in channels.items() if k != "alloc:12:0:1"}))
    # a scoped end leads to the service its grant names
    assert any("does not lead to the granted service" in v and "u1" in v
               for v in at_r1(states, {**channels, "alloc:11:0:1": chan("u1", "m")}))
    # the Session Provider keeps nothing toward the session
    assert any("keeps an end toward session" in v for v in at_r1(states, {**channels, "alloc:13:0:1": chan("sp", "r1")}))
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


def test_registered_members():
    """SEL5.4 for U: a read member notice is in R's member record."""
    u = {**user(), "env": {"endpoint": ref(1, "+")}, "member": "sent"}
    channels = {"alloc:1:0:1": chan("u", "r")}
    recorded = {"u": ("std.session", u), "r": ("std.registry", {"members": [ref(1, "-")]})}
    assert checks.registered_members([snap(recorded, channels)]) == []
    missing = {**recorded, "r": ("std.registry", {"members": []})}
    assert any("not recorded" in v for v in checks.registered_members([snap(missing, channels)]))
    unread = {"alloc:1:0:1": {"+": {"owner": "u", "h": [{"msg": "", "count": 1}]}, "-": {"owner": "r", "h": []}}}
    assert checks.registered_members([snap(missing, unread)]) == []  # not read yet: nothing to record


def test_dispatch_target_by_its_descriptor():
    """A dispatched executor is checked by its type's declared initialization parameters."""
    a = {"env": {"endpoint": ref(1, "+")}, "tools": {"workspace": ref(2, "+")}, "system": "m"}
    channels = {"alloc:1:0:1": chan("a", "r"), "alloc:2:0:1": chan("a", "w")}
    s = snap({"a": ("std.agent", a)}, channels)
    target = {"type": "std.agent", "init": {"system": "m"}}
    assert checks._declared_init(s, 1, "a", target) == []
    assert any("not the target's" in v for v in checks._declared_init(s, 1, "a", {**target, "init": {"system": "x"}}))
    assert any("is not std.agent's" in v for v in checks._declared_init(s, 1, "a", {**target, "init": {"ctr": 3}}))
    stolen = {**channels, "alloc:2:0:1": chan("w", "a")}
    assert any("not its own end" in v for v in checks._declared_init(snap({"a": ("std.agent", a)}, stolen), 1, "a", target))


def test_declared_contracts():
    """Contract-driven: what each program itself says of its states (``check``), read from its code."""
    from entelia import codec
    from entelia_core.configurator import ConfiguratorState, Control, Phase, Step
    from entelia_std.keyed import Pending

    def at(st: str, **fields) -> checks.Snapshot:
        x = ConfiguratorState(step=Control.SEND_STEPS, phase=Phase.RUNNING, steps={"a": Step(st)}, **fields)
        return checks.Snapshot({"executors": {"x": {"data": codec.typed("std.configurator", x.to_value()).to_json()}}, "channels": {}})
    waiting, done = at("waiting"), at("done")
    assert checks.declared_contracts([waiting, done]) == []
    assert any("its check refuses" in v for v in checks.declared_contracts([done, waiting]))  # a step goes back
    sent = at("sent", calls={0: Pending(Endpoint(Init(4), "+"), {"op": "list"}, "step", "a")})
    assert checks.declared_contracts([waiting, sent, done]) == []
    assert checks.declared_contracts([waiting, at("sent")]) != []  # sent, and no call outstanding
    broken = checks.Snapshot({"executors": {"x": {"data": codec.typed("std.configurator", {"format": 4}).to_json()}}, "channels": {}})
    assert any("does not decode" in v for v in checks.declared_contracts([broken]))


def test_capability_flow():
    """SEL-21's premises over steps: K-ends stay in H; spawns by H join H; dups across K join K."""
    s = snap({}, {"init:0": chan("u", "r"), "init:1": chan("r", "o")})
    start = lambda s: ({"init:0"}, {"u", "r"})  # noqa: E731
    child = {"chan": {"alloc": [1, 1, 1]}, "sign": "+"}
    spawn = {"op": "spawn", "actor": "u", "child": "a", "init": [], "chan": child["chan"], "sign": "+"}
    after = snap({}, {"init:0": chan("u", "r"), "init:1": chan("r", "o"), "alloc:1:1:1": chan("u", "a")})
    give = {"op": "xfer", "ep": {"chan": {"alloc": [1, 1, 1]}, "sign": "+"}, "via": {"chan": {"init": 1}, "sign": "+"},
            "target": "o"}
    assert checks.capability_flow([s, after], [{"steps": [spawn]}], start) == []
    gave = snap({}, {"init:0": chan("u", "r"), "init:1": chan("r", "o"), "alloc:1:1:1": chan("o", "a")})
    found = checks.capability_flow([s, after, gave], [{"steps": [spawn]}, {"steps": [give]}], start)
    assert any("transferred to o, outside H" in v for v in found), found
    assert any("conclusion" in v for v in found)  # and the conclusion fails with it
    bad_start = lambda s: ({"init:1"}, {"u", "r"})  # noqa: E731 — o holds an end of a K-channel
    assert any("premise" in v for v in checks.capability_flow([s], [], bad_start))


def test_tool_records_follow_the_configured_class():
    mcp = {"via": ref(1, "-"), "key": 0, "req": {"op": "invoke"}, "st": "done", "out": {"ok": {}}, "x": 1}
    a = snap({"m": ("std.mcp", {"record": [], "effect": "nonrepeatable"})})
    b = snap({"m": ("std.mcp", {"record": [mcp], "effect": "nonrepeatable"})})
    assert any("not as an intent" in v for v in checks.tool_records([a, b]))
    d = snap({"m": ("std.mcp", {"record": [mcp], "effect": "deduplicated"})})
    assert not any("not as an intent" in v for v in checks.tool_records([snap({"m": ("std.mcp", {"record": [], "effect": "deduplicated"})}), d]))
    assert any("effect class changed" in v for v in checks.tool_records([a, d]))


def test_each_session_is_its_own_capability_flow_segment():
    """Two sessions of one principal: the later one is checked from its own creation, with its own
    K and H, and a protected end it gives away is found."""
    u = lambda r: ("std.session", {**user(), "r": ref(r, "+")})  # noqa: E731
    reg = ("std.registry", {"D": []})
    first = {"u1": u(1), "r1": reg}
    both = {**first, "u2": u(2), "r2": reg}
    c1 = {"alloc:1:0:1": chan("u1", "r1"), "alloc:9:0:1": chan("u1", "o")}
    c2 = {**c1, "alloc:2:0:1": chan("u2", "r2"), "alloc:5:0:1": chan("u2", "r2")}
    gave = {**c2, "alloc:5:0:1": chan("o", "r2")}
    h = [snap(first, c1), snap(both, c2), snap(both, gave)]
    give = {"op": "xfer", "ep": {"chan": {"alloc": [5, 0, 1]}, "sign": "+"}, "via": ref(9, "+"), "target": "o"}
    records = [{"steps": []}, {"steps": [give]}]
    found = checks.session_flows(h, records)
    assert any(v.startswith("session u2 of alice") and "transferred to o, outside H" in v for v in found), found
    assert not any(v.startswith("session u1") for v in found), found


def test_settings_reach_an_agent_only_as_the_target_allows_and_as_recorded():
    target = {"type": "std.agent", "init": {"home": "/users/alice/.entelia"}, "overrides": {"limits": {"type": "object"}},
              "session_fields": ["home", "descs", "once", "stream"]}
    agent = {"home": "/users/alice/.entelia/conversations/k", "limits": {"turn_tool_calls": 0}, "tools": {}}
    s = snap({"a": ("std.agent", agent)})
    assert checks._declared_init(s, 0, "a", target, {"limits": {"turn_tool_calls": 0}}) == []
    # a conversation's own home is the session's to give only when the definition names it
    unnamed = {k: v for k, v in target.items() if k != "session_fields"}
    assert any("home" in v for v in checks._declared_init(s, 0, "a", unnamed, {"limits": {"turn_tool_calls": 0}}))
    assert any("setting 'limits'" in v for v in checks._declared_init(s, 0, "a", target, {"limits": {"turn_tool_calls": 5}}))
    assert any("setting 'home'" in v for v in checks._declared_init(s, 0, "a", target, {"home": "/users/alice/.entelia/conversations/k"}))
    assert any("initialization parameter 'limits'" in v or "setting" in v
               for v in checks._declared_init(s, 0, "a", {**target, "init": {**target["init"], "limits": {}}}))


def test_ingress_release():
    """§7 rules 3 and 8 (I0, revision 5): an entry goes only when ``done`` in the earlier state and
    below its lane's ``low``, raised in the same commit by an admissible ``release`` taken (rule 3);
    ``low`` never falls (rule 2); nothing is recorded below it (rule 7)."""
    r = {"digest": "d", "status": "done", "out": {"ok": {}}, "by": "alice", "op": "task"}
    entries = {"0": r, "1": r, "2": {**r, "status": "accepted", "out": None}}
    base = user(entries)
    a = snap({"u": ("std.session", base)})

    def at(low, requests):
        return {**base, "requests": requests, "lanes": {**base["lanes"], WORK: lane(low=low, by="alice")}}

    def check(x, below=None):
        rel = [{"op": "release", "lane": WORK, "below": below, "by": "alice"}] if below is not None else []
        return checks.ingress([a, snap({"u": ("std.session", x)})], allow, taken=lambda i: rel)

    released = at(2, {"2": entries["2"]})
    assert check(released, below=2) == []
    assert found("release", check(released))  # the state alone records an acknowledgement: no input
    assert found("entry-removed", check({**base, "requests": {"2": entries["2"]}}))  # no release
    assert found("entry-removed", check(at(3, {}), below=3))  # 2 was not settled
    assert found("release", check(at(3, {}), below=3))  # so the release was not admissible
    assert found("lane", checks.ingress([snap({"u": ("std.session", released)}),
                                         snap({"u": ("std.session", at(1, {"2": entries["2"]}))})], allow))
    again = {**released, "requests": {**released["requests"], "0": r}}
    assert found("placement", checks.ingress([snap({"u": ("std.session", released)}), snap({"u": ("std.session", again)})], allow))


def test_evidence_covers_only_the_sessions_whose_every_input_has_a_known_fate():
    """request-identity.md §7 in a deployment: evidence is complete for a U or not used for it. An
    input whose status no longer answers (U ended and its alias was unbound) leaves that U to the
    state checks; the inputs of a U that answers are grouped by the commit that took them."""
    submitted = [{"alias": "session.a", "id": 2, "by": "alice", "body": {"op": "reserve", "assertion": "x"}},
                 {"alias": "session.a", "id": 1, "by": "alice", "body": {"op": "task"}},
                 {"alias": "session.b", "id": 3, "by": "bob", "body": {"op": "task"}},
                 {"alias": "session.c", "id": 4, "by": "carol", "body": {"op": "task"}}]
    fate = {1: {"status": "committed", "record": 5}, 2: {"status": "committed", "record": 5},
            3: {"status": "rolled_back", "record": 6}, 4: {}}
    taken = checks.evidence(submitted, lambda item: fate[item["id"]])
    assert taken.aliases == {"session.a", "session.b"}
    assert [x["op"] for x in taken(5)] == ["task", "reserve"]  # input-id order; the assertion dropped
    assert all("assertion" not in x for x in taken(5)) and taken(6) == []


# ---- external effects (external-effects.md §4 "checker"): each mutation found, by its tag ------------------


def effects_world() -> tuple[dict, list, dict]:
    """A ledger dump, a history and the commits' outcomes that agree: one nonrepeatable call that
    ended uncertain and was resolved by the principal, one done, one of an abandoned history."""
    from entelia_conformance import effects as ledger_checks
    end = ref(5, "+")

    def row(key, argv, st, intents, **more):
        req = {"op": "run", "argv": argv, "factor": {"$number": "0.50"}}
        i = {"v": 1, "ns": "n", "tool": "t", "end": end, "key": key, "op": "run", "target": {"runtime": "r"}}
        cid = ledger_checks.digest({**i, "req": req})
        return {"call_id": cid, "identity": i, "req": {"digest": ledger_checks.digest(req)}, "class": "nonrepeatable",
                "state": "finished", "intents": intents, "attempts": [{"at": 1}], "limits": {}, "resolution": None,
                "provenance": None, **more}, {"via": end, "key": key, "req": req, "st": st, "call_id": cid}
    unsure, e1 = row(1, ["rm"], "uncertain", [[7, 1]])
    fine, e2 = row(2, ["ls"], "done", [[7, 2]])
    gone, _ = row(3, ["cp"], "done", [[6, 1]], provenance={"intent": "rolled_back"})
    unsure["resolution"] = {"resolution_id": "x", "call_id": unsure["call_id"], "disposition": "not_happened", "by": "alice",
                            "basis": "inspected"}
    asked = {"digest": "d", "status": "done", "out": {"ok": {}}, "by": "alice", "op": "resolve",
             "resolve": {"call_id": unsure["call_id"], "disposition": "not_happened"}}
    agent = {"resolutions": [{"call_id": unsure["call_id"], "st": "acked", "resolution": dict(unsure["resolution"])}]}
    h = [snap({"t": ("std.sandbox", {"record": [e1, e2]}), "a": ("std.agent", agent), "u": ("std.session", user({"1024": asked}))})]
    return {"rows": {r["call_id"]: r for r in (unsure, fine, gone)}, "pruned": False}, h, \
        {(7, 1): "applied", (7, 2): "applied", (6, 1): "rolled_back"}


def effects_found(dump, h, outcomes, executed=()) -> set[str]:
    from entelia_conformance import effects as ledger_checks
    may = lambda u, a: u == "alice" and a == "session:resolve" or allow(u, a)  # noqa: E731
    return {v.split("]")[0][len("[effects/"):] for v in ledger_checks.ledger(
        dump, h, may, executed, lambda x, n: outcomes.get((x, n), "not_applied"))}


def test_the_effect_rules_hold_on_a_sound_ledger():
    dump, h, outcomes = effects_world()
    assert effects_found(dump, h, outcomes, list(dump["rows"])) == set()


def test_the_ledgers_calls_are_compared_by_value():
    """The checker's own reading of equal numbers: each is the call of ``0.50``, and no other is."""
    for text, same in (("0.5", True), ("5e-1", True), ("500E-3", True), ("0.05e+1", True), ("0.51", False), ("-0.5", False), ("5", False)):
        dump, h, outcomes = effects_world()
        h[0].of("std.sandbox")["t"]["record"][1]["req"]["factor"] = {"$number": text}
        assert effects_found(dump, h, outcomes) == (set() if same else {"unreserved"}), text
    from entelia_conformance.effects import by_value
    from entelia_std import decimals
    for text in ("0", "-0", "0.0e7", "1.0", "10e-1", "-1.50e1", "18446744073709551615.0", "18446744073709551616", "-18446744073709551616.0",
                 "1e20", "1e19", "2e19", "1e400", "-0.000120", "123456789012345678901234567890.5"):
        assert by_value({"a": [{"$number": text}]}) == decimals.normal({"a": [{"$number": text}]}), text
    assert by_value({"$$number": "0.50"}) == {"$$number": "0.50"}


def effects_mutations() -> list:
    def rows(d):
        return list(d["rows"].values())

    def no_reservation(d, h, o):
        del d["rows"][rows(d)[1]["call_id"]]

    def executed_unreserved(d, h, o):
        return ["not-a-call"]

    def reserved_never_attempted(d, h, o):
        rows(d)[1]["attempts"] = []

    def second_attempt(d, h, o):
        rows(d)[1]["attempts"].append({"at": 2})

    def second_execution(d, h, o):
        return [rows(d)[1]["call_id"]] * 2

    def late_resend(d, h, o):
        rows(d)[1].update({"class": "deduplicated", "limits": {"dedup_ttl_ms": 5}, "attempts": [{"at": 1}, {"at": 9}]})

    def not_the_agents(d, h, o):
        rows(d)[0]["resolution"]["disposition"] = "happened"

    def nobody_asked(d, h, o):
        h[0].of("std.session")["u"]["requests"].clear()

    def asked_by_a_stranger(d, h, o):
        h[0].of("std.session")["u"]["requests"]["1024"]["by"] = "bob"

    def decided_by_the_ledger(d, h, o):
        h[0].of("std.agent")["a"]["resolutions"].clear()

    def without_evidence(d, h, o):
        for x in (rows(d)[0], h[0].of("std.agent")["a"]["resolutions"][0]):
            x["resolution"]["basis"] = "client_timeout"

    def abandoned_from_a_missing_record(d, h, o):  # released long ago, its intent in the history
        rows(d)[1]["provenance"] = {"intent": "rolled_back"}
        h[0].of("std.sandbox")["t"]["record"].pop()

    def abandoned_beyond_retention(d, h, o):
        o[6, 1] = "beyond_retention"

    def another_request(d, h, o):
        h[0].of("std.sandbox")["t"]["record"][1]["call_id"] = rows(d)[0]["call_id"]

    def identified_by_how_it_is_written(d, h, o):  # 0.50 and 5e-1 would be two calls
        from entelia_conformance.effects import as_written
        r, e = rows(d)[1], h[0].of("std.sandbox")["t"]["record"][1]
        del d["rows"][r["call_id"]]
        e["call_id"] = r["call_id"] = as_written({**r["identity"], "req": e["req"]})
        r["req"]["digest"] = as_written(e["req"])
        d["rows"][r["call_id"]] = r
    return [(f, tag) for tag, fs in {
        "unreserved": (no_reservation, executed_unreserved, reserved_never_attempted),
        "repeated": (second_attempt, second_execution, late_resend),
        "unauthorized-resolution": (not_the_agents, nobody_asked, asked_by_a_stranger, decided_by_the_ledger, without_evidence),
        "unfounded-abandoned": (abandoned_from_a_missing_record, abandoned_beyond_retention),
        "identity": (another_request, identified_by_how_it_is_written)}.items() for f in fs]


@pytest.mark.parametrize("mutate, tag", effects_mutations(), ids=lambda x: getattr(x, "__name__", x))
def test_each_mutation_of_the_ledger_is_found_by_its_rule(mutate, tag):
    dump, h, outcomes = effects_world()
    executed = mutate(dump, h, outcomes) or ()
    assert effects_found(dump, h, outcomes, executed) == {tag}


def test_a_cut_answer_states_the_whole_output_and_only_a_long_one_may_be_cut():
    from entelia_conformance.agent import output
    long, short = "w" * checks.ANSWER, "w" * 100
    cut = lambda t, n, **x: {"text": t[:n], "truncated": {"chars": len(t), "kept": n, **x}}  # noqa: E731
    assert output(cut(long, 50), [long]) == long and output({"text": short}, [short]) == short
    assert output(cut(short, 50), [short]) is None and output(cut(long, 50, kept=49), [long]) is None
    assert output({**cut(long, 50), "text": "x" * 50}, [long]) is None


def test_the_agent_rests_with_no_hint():
    """agent.md change 2: the Agent's deadlines are woken by its own Waits; no ``RetryLater`` is left in it."""
    source = (Path(__file__).parent.parent / "packages" / "agent" / "src" / "entelia_agent" / "agent.py").read_text()
    assert "RetryLater" not in source and "wake_ms" not in source
