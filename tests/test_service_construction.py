"""The remaining constructions (production.md A2; programs.md §17), on the program alone: Model
(read: invoked in the reading commit, repeated from the record), MCP (the configured effect
class), Auth (ends bound by the service; credentials under the binding). The Agent: ``test_agent.py``."""

from __future__ import annotations

import pytest
from activation import NoEngine
from entelia import initialization
from entelia.initialization import InitError
from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_auth import Auth, AuthState
from entelia_mcp import Mcp, McpState
from entelia_model import Model, ModelState
from entelia_std import protocol as P

from test_core_construction import calls, written

A, B, ENV = (Endpoint(Init(i), "+") for i in range(3))
NAMES = {"a": A, "b": B, "env": ENV}


def issued(s) -> list:
    """The service's own ends of the bindings it issued (``issue_end``): it holds them, as nobody
    in these tests gives the far end back (a binding of a closed end is forgotten, Forgets)."""
    out = []
    for f in ("bound", "scopes"):
        for b in (s.get(f) if isinstance(s, dict) else getattr(s, f, None)) or []:
            out.append(P.ep(b[0]) if isinstance(b[0], dict) else b[0])
    return out


def settle(program, s, x=7, **chans: Payload):
    commits = []
    while True:
        view = View(program.typed_state(s), {**{e: Payload([]) for e in issued(s)},
                                             **{e: chans.get(n, Payload([])) for n, e in NAMES.items()}})
        c = translate(program, view, x=x, n=1, trace=True)
        chans = {}
        if c.kind != "step":
            return s, commits
        commits.append(c)
        s = c.states[-1]


INFER = {"op": "infer", "messages": [{"role": "user", "text": "hi"}]}


# ---- Model ------------------------------------------------------------------------------------------

def test_model_invokes_in_the_reading_commit_and_repeats_from_the_record(monkeypatch):
    seen = []
    monkeypatch.setattr(Model, "invoke", lambda self, s, job: seen.append(job["key"]) or P.ok({"stop": "end"}))
    s, commits = settle(Model(), ModelState(), a=calls((1, INFER)))
    assert len(commits) == 1 and seen == [1]  # read, invoked, recorded and answered in one commit
    assert [e["st"] for e in s.record] == ["done"] and [m.out for m in written(commits, A)] == [P.ok({"stop": "end"})]
    s, commits = settle(Model(), s, a=calls((1, INFER)))  # the same call again: the record answers
    assert seen == [1] and [m.out for m in written(commits, A)] == [P.ok({"stop": "end"})]
    s, commits = settle(Model(), s, a=calls((1, {**INFER, "messages": []})))  # another request, same key
    assert seen == [1] and [m.out for m in written(commits, A)] == [P.refused("conflict")]


def test_model_refuses_a_bad_request_without_a_backend(monkeypatch):
    from entelia_model import targets
    monkeypatch.setattr(targets, "resolve", lambda *a: pytest.fail("no backend for a bad request"))
    s, commits = settle(Model(), ModelState(), a=calls((1, {"op": "infer"})))
    [out] = [m.out for m in written(commits, A)]
    assert P.outcome(out) == "refused"


# ---- MCP: the configured effect class ---------------------------------------------------------------------

CALL = {"op": "invoke", "operation": "word_stats", "input": {"text": "a b"}, "cred": "cred-x"}


def test_mcp_is_nonrepeatable_unless_configured(monkeypatch, effect_ledger):
    from entelia_std import runtime

    class Activation(NoEngine):
        executor, right, ended, lease_ms, lease_left_ms = "tool", 7, False, 3000, 3000

    monkeypatch.setattr(runtime, "current", lambda: Activation())
    monkeypatch.setattr(runtime, "config", lambda: {**effect_ledger, "mcp_servers": {"tools": {
        "command": ["true"], "dedup_ttl_ms": 60_000}}})  # reachable here
    seen = []
    monkeypatch.setattr(Mcp, "invoke", lambda self, s, job: seen.append(job["key"]) or P.ok({"content": ["2"]}))
    s, commits = settle(Mcp(), McpState(server="tools"), a=calls((1, CALL)))
    assert [len(written([c], A)) for c in commits] == [0, 1]  # the intent first, the invocation later
    assert [e["st"] for e in s.record] == ["done"] and s.record[0]["x"] == 7 and seen == [1]
    s, commits = settle(Mcp(), McpState(server="tools", effect="deduplicated"), a=calls((2, CALL)))
    assert len(commits) == 1 and [e["st"] for e in s.record] == ["done"]  # invoked in the reading commit


def test_an_unreachable_mcp_server_is_never_intended_nor_answered(monkeypatch):
    """No fallback (production.md C4): a server this Worker does not configure stops the
    computation before the intent: nothing recorded, nothing answered."""
    from entelia_mcp.backend import Unresolvable
    from entelia_std import runtime
    monkeypatch.setattr(runtime, "config", lambda: {})
    with pytest.raises(Exception) as e:
        settle(Mcp(), McpState(server="tools"), a=calls((1, CALL)))
    assert isinstance(e.value, Unresolvable) or "no MCP server" in str(e.value)


def test_mcp_descriptor_refuses_an_unknown_class():
    d = Mcp.descriptor()
    assert d["params"]["effect"]["enum"] == ["read", "idempotent", "deduplicated", "nonrepeatable"]
    initialization.build(d, {"server": "s", "effect": "deduplicated"})
    with pytest.raises(InitError):
        initialization.build(d, {"server": "s", "effect": "whatever"})


# ---- Auth -------------------------------------------------------------------------------------------------

def test_auth_binds_ends_only_through_admins_and_bound_ends(monkeypatch, effect_ledger):
    from entelia_auth import authz, credentials
    monkeypatch.setattr(authz, "allow", lambda p, a, cfg=None: (p, a) == ("alice", "credential:mcp"))
    monkeypatch.setattr(credentials, "issue", lambda resource, principal, cfg=None: f"cred-{principal}-{resource}")
    s0 = AuthState(admins=[A])
    s, commits = settle(Auth(), s0, a=calls((1, {"op": "session", "principal": "alice"})),
                        b=calls((1, {"op": "session", "principal": "mallory"})))
    outs = {m.key if st == A else ("b", m.key): m.out for st in (A, B) for m in written(commits, st)}
    assert P.outcome(outs[1]) == "ok" and outs[("b", 1)] == P.refused("not_allowed")
    [[end, principal]] = s.bound
    assert principal == "alice" and P.ep(end).dual == P.ep(P.ok_end(outs[1]))  # the caller gets the far end
    bound = P.ep(end)
    view = View(Auth().typed_state(s), {A: Payload([]), B: Payload([]), bound: calls((1, {"op": "acquireCredential",
                                                                                           "resource": "mcp"}))})
    c = translate(Auth(), view, x=7, n=1, trace=True)
    assert [m.out for m in written([c], bound)] == [P.ok({"cred": "cred-alice-mcp"})]
    s2, commits = settle(Auth(), s, a=calls((2, {"op": "acquireCredential", "resource": "mcp"})))
    assert [m.out for m in written(commits, A)] == [P.refused("unbound")]  # the admin end is not bound


def test_two_auth_executors_of_different_trust_domains_never_share_a_credential(tmp_path, effect_ledger):
    """Gate 34–35 (M2-E: per-executor trust domains, issuer-bound references). One Worker, two Auth
    executors: ``corp`` and ``lab``, each with its own issuer, policy and credential store, and a
    third domain ``lab-shared`` that keeps its grants in ``corp``'s very store. Each issues only
    under its own policy; a reference resolves only where its own issuer is trusted, store shared
    or not; an executor naming a domain the Worker does not have is never answered."""
    import json
    from entelia_std import credentials, runtime

    def domain(name, store, allowed):
        (tmp_path / f"{name}-secrets.json").write_text(json.dumps({"mcp": f"{name}-secret"}))
        return {"credential_issuer": f"https://{name}.example", "vault_dir": str(tmp_path / store),
                "resource_secrets_file": str(tmp_path / f"{name}-secrets.json"),
                "policy": {"allow": {p: ["credential:mcp"] for p in allowed}}}
    cfg = {"trust_domains": {"corp": domain("corp", "corp-vault", ["alice"]),
                             "lab": domain("lab", "lab-vault", ["alice", "bob"]),
                             "lab-shared": domain("lab", "corp-vault", ["alice", "bob"])}}
    runtime.configure({**cfg, **effect_ledger})
    try:
        def acquire(name, principal):
            s, _ = settle(Auth(), AuthState(admins=[A], domain=name), a=calls((1, {"op": "session", "principal": principal})))
            [[end, _p]] = s.bound
            c = translate(Auth(), View(Auth().typed_state(s), {A: Payload([]), B: Payload([]), P.ep(end): calls(
                (1, {"op": "acquireCredential", "resource": "mcp"}))}), x=7, n=1, trace=True)
            [out] = [m.out for m in written([c], P.ep(end))]
            return out
        assert acquire("lab", "bob")["ok"]["cred"].startswith("cred-")
        assert acquire("corp", "bob") == P.refused("denied")  # corp's policy, not lab's
        corp, lab, shared = (acquire(d, "alice")["ok"]["cred"] for d in ("corp", "lab", "lab-shared"))
        at = {d: cfg["trust_domains"][d] for d in cfg["trust_domains"]}
        assert credentials.resolve(corp, "mcp", at["corp"]) == "corp-secret"
        assert credentials.resolve(lab, "mcp", at["lab"]) == "lab-secret"
        assert credentials.resolve(corp, "mcp", at["lab"]) is None  # another store
        assert credentials.resolve(lab, "mcp", at["corp"]) is None
        assert (tmp_path / "corp-vault" / shared).exists()  # the same store as corp's ...
        assert credentials.resolve(shared, "mcp", at["corp"]) is None  # ... and another issuer: refused
        assert credentials.resolve(corp, "mcp", at["lab-shared"]) is None
        assert credentials.resolve(shared, "mcp", at["lab-shared"]) == "lab-secret"
        with pytest.raises(Exception) as e:  # no such domain here: nothing recorded, nothing answered
            settle(Auth(), AuthState(admins=[A], domain="elsewhere"), a=calls((1, {"op": "session", "principal": "alice"})))
            acquire("elsewhere", "alice")
        assert isinstance(e.value, credentials.UnknownDomain) or "elsewhere" in str(e.value)
    finally:
        runtime.configure({})


def test_an_mcp_server_takes_references_of_its_named_trust_domain_only(monkeypatch, tmp_path, effect_ledger):
    """The consuming side of gate 34: an MCP server's calls resolve references in the trust domain
    its connection names; one from another domain is ``bad_credential``, sent nowhere; a domain the
    Worker does not have makes the server unresolvable."""
    import json
    from entelia_mcp.backend import Unresolvable
    from entelia_std import credentials, runtime
    (tmp_path / "s.json").write_text(json.dumps({"mcp": "the-secret"}))
    corp = {"credential_issuer": "https://corp.example", "vault_dir": str(tmp_path / "v"),
            "resource_secrets_file": str(tmp_path / "s.json")}
    lab = {**corp, "credential_issuer": "https://lab.example"}
    sent = []

    class Client:
        def session(self, server, msgs, secret):
            sent.append(secret)
            return [{"result": {"content": [{"text": "done"}]}}]
    import entelia_mcp.client
    monkeypatch.setattr(entelia_mcp.client, "StdioClient", lambda cfg: Client())
    cfg = {**effect_ledger, "trust_domains": {"corp": corp, "lab": lab}, "mcp_servers": {"tools": {"trust_domain": "corp"}}}
    monkeypatch.setattr(runtime, "config", lambda: cfg)

    rights = iter(range(9100, 9200))  # each settle its own activation: the runtime keeps one start per right

    class Activation(NoEngine):
        executor, ended, lease_ms, lease_left_ms = "tool", False, 3000, 3000

        def __init__(self, right):
            self.right = right
    current = []
    monkeypatch.setattr(runtime, "current", lambda: current[-1])
    good, other = credentials.issue("mcp", "alice", corp), credentials.issue("mcp", "alice", lab)
    for key, cred, want in ((1, good, P.ok({"content": ["done"]})), (3, other, P.refused("bad_credential"))):
        current.append(Activation(next(rights)))
        s, commits = settle(Mcp(), McpState(server="tools"), a=calls((key, {**CALL, "cred": cred})))
        assert [m.out for m in written(commits, A)] == [want]
    assert sent == ["the-secret"]
    cfg["mcp_servers"]["tools"]["trust_domain"] = "elsewhere"
    with pytest.raises(Exception) as e:
        settle(Mcp(), McpState(server="tools"), a=calls((2, {**CALL, "cred": good})))
    assert isinstance(e.value, Unresolvable) or "trust domain" in str(e.value)


def test_a_derived_auth_end_is_restricted_to_at_most_its_parents_resources(monkeypatch, effect_ledger):
    """B5 (agent.md §5.7): ``derive`` with ``resources`` makes an end of the same principal that
    acquires credentials only for those resources, and never more than the deriving end's."""
    from entelia_auth import authz, credentials
    monkeypatch.setattr(authz, "allow", lambda p, a, cfg=None: p == "alice")
    monkeypatch.setattr(credentials, "issue", lambda resource, principal, cfg=None: f"cred-{principal}-{resource}")
    s, commits = settle(Auth(), AuthState(admins=[A]), a=calls((1, {"op": "session", "principal": "alice"})))
    top = P.ep(s.bound[0][0])

    n = iter(range(10, 100))

    def ask(s, end, key, req):  # each commit at its own position: the new ends' names differ
        view = View(Auth().typed_state(s), {A: Payload([]), B: Payload([]), end: calls((key, req))})
        c = translate(Auth(), view, x=next(n), n=1, trace=True)
        return c.states[-1], [m.out for m in written([c], end)]

    s, [out] = ask(s, top, 2, {"op": "derive", "resources": ["mcp", "web"]})
    child = next(P.ep(b[0]) for b in s.bound if P.ep(b[0]).dual == P.ep(P.ok_end(out)))
    assert s.bound[-1][1:] == ["alice", ["mcp", "web"]]
    s, outs = ask(s, child, 1, {"op": "acquireCredential", "resource": "mcp"})
    assert outs == [P.ok({"cred": "cred-alice-mcp"})]
    s, outs = ask(s, child, 2, {"op": "acquireCredential", "resource": "mail"})
    assert outs == [P.refused("denied")]
    s, [out] = ask(s, child, 3, {"op": "derive", "resources": ["web", "mail"]})  # never widened
    assert s.bound[-1][1:] == ["alice", ["web"]]
    s, outs = ask(s, child, 4, {"op": "derive", "resources": "mcp"})
    assert outs == [P.refused("bad_request")]
    s, outs = ask(s, top, 3, {"op": "acquireCredential", "resource": "mail"})
    assert outs == [P.ok({"cred": "cred-alice-mail"})]  # the parent's own end is unchanged


# ---- Tool record release (SEL4 T0′, docs/spec/proposals/tool-record-release.md) ---------------------

def release(b: int) -> Payload:
    return P.Release(b).payload()


def test_a_release_drops_the_entries_below_it_and_refuses_released_keys(monkeypatch, effect_ledger):
    """T0′: ``release(b)`` through an end raises its ``low`` to ``max(low, b)`` and drops that
    end's entries below it, not another end's; a released key is refused ``released`` and not
    recorded; ``low`` never decreases; at or above ``low`` the T0 laws hold (a repeated key gets
    its recorded answer)."""
    from entelia_auth import authz, credentials
    monkeypatch.setattr(authz, "allow", lambda p, a, cfg=None: True)
    monkeypatch.setattr(credentials, "issue", lambda resource, principal, cfg=None: f"cred-{resource}")
    s, _ = settle(Auth(), AuthState(admins=[A]), a=calls((0, {"op": "session", "principal": "alice"})))
    bound = P.ep(s.bound[0][0])
    n = iter(range(10, 200))

    def step(s, payload_for_bound=None, payload_for_a=None):
        view = View(Auth().typed_state(s), {A: payload_for_a or Payload([]), B: Payload([]),
                                            bound: payload_for_bound or Payload([])})
        commits = []
        while True:
            c = translate(Auth(), view, x=next(n), n=1, trace=True)
            if c.kind != "step":
                return s, commits
            commits.append(c)
            s = c.states[-1]
            view = View(Auth().typed_state(s), {A: Payload([]), B: Payload([]), bound: Payload([])})

    req = {"op": "acquireCredential", "resource": "r"}
    s, _ = step(s, calls(*[(k, req) for k in range(10)]))
    assert sorted(e["key"] for e in s.record if e["via"] == P.ref(bound)) == list(range(10))
    s, _ = step(s, release(8))
    assert sorted(e["key"] for e in s.record if e["via"] == P.ref(bound)) == [8, 9]
    assert any(e["via"] == P.ref(A) for e in s.record)  # the admin end's entry stays
    s, commits = step(s, calls((3, req), (9, req)))
    outs = {m.key: m.out for m in written(commits, bound)}
    assert outs == {3: P.refused("released"), 9: P.ok({"cred": "cred-r"})}
    assert sorted(e["key"] for e in s.record if e["via"] == P.ref(bound)) == [8, 9]  # 3 not recorded
    s, _ = step(s, release(4))  # never lowered
    assert s.low == [[P.ref(bound), 8]]


def test_a_release_waits_while_a_call_below_it_is_still_served(monkeypatch):
    """T0′ creates no entry below ``low``: a release covering a call still in ``work`` stays
    unread in that commit (the call is served and recorded first) and is read in the next one."""
    from entelia_auth import authz
    monkeypatch.setattr(authz, "allow", lambda p, a, cfg=None: True)
    s0 = AuthState(admins=[A], work=[{"via": P.ref(A), "key": 2, "req": {"op": "session", "principal": "alice"},
                                      "status": "accepted"}])
    view = View(Auth().typed_state(s0), {A: release(5), B: Payload([]), ENV: Payload([])})
    c = translate(Auth(), view, x=3, n=1, trace=True)
    s1 = c.states[-1]
    assert s1.low == [] and [e["key"] for e in s1.record] == [2]  # served, recorded, release not read
    view = View(Auth().typed_state(s1), {A: release(5), B: Payload([]), ENV: Payload([])})
    c = translate(Auth(), view, x=4, n=1, trace=True)
    assert c.states[-1].low == [[P.ref(A), 5]] and c.states[-1].record == []
