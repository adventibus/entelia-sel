"""Auth against docs/spec/executors/auth.md: implementation tests of Part II (each handler row A1–A14, ``serve``,
``stopping``, recovery at each commit, the store of §II.6) and protocol tests of Part I, with a real file store
(``LocalVault``) and the effect ledger, in one process without a server."""

from __future__ import annotations

import json
import time

import entelia_auth
import pytest
from entelia.standard import RetryLater
from entelia.testing.system import Crash
from entelia_auth import ADMINS, MADE, Auth, AuthState, Bound, Grant
from entelia_auth.store import AuthStore, Fenced, Unknown
from entelia_std import credentials, effects, effects_admin, oauth, runtime, timing, tool
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from entelia_std.record import St
from inprocess import Bench, steps

SECRETS = {"mcp": "s3cret-mcp", "github": "s3cret-gh"}
POLICY = {"alice": ["credential:mcp", "credential:github:repo:read", "credential:notion"], "bob": ["credential:mcp"]}
FLOW = "https://as.example/authorize?state="
BASE = 1_000_000            # the Workers' clock (``timing.clock``) at the system's time 0
HELD: list[dict] = []       # runtime.backend keeps a store per configuration by its id: none may be reused for another


def world(tmp_path, name: str = "w", **more) -> dict:
    """A trust domain of its own: store, secrets, policy and effect ledger."""
    d = tmp_path / name
    d.mkdir()
    (d / "secrets.json").write_text(json.dumps(SECRETS))
    led = {"effect_ledger": str(d / "effects.sqlite"), "system_namespace": effects.new_namespace()}
    effects_admin.create(d / "effects.sqlite", led["system_namespace"])
    cfg = {**led, "vault_dir": str(d / "vault"), "resource_secrets_file": str(d / "secrets.json"),
           "credential_scopes": {"github": "repo:read"}, "oauth": {"notion": {"scope": "read"}}, "policy": {"allow": json.loads(json.dumps(POLICY))}, **more}
    HELD.append(cfg)
    runtime.configure(cfg)
    return cfg


@pytest.fixture
def cfg(tmp_path):
    yield world(tmp_path)
    runtime.configure({})


@pytest.fixture
def consent(monkeypatch):
    """The OAuth resource ``notion``: the principals with a token, and the flows begun (``begin`` keeps a pending
    authorization in the store, as oauth.py does)."""
    tokens, begun = {}, []

    def begin(cfg, resource, principal):
        state = f"s{len(begun)}"
        begun.append(state)
        credentials.store(cfg).kept_put("oauth-pending", oauth._name(state), {"principal": principal, "resource": resource, "at": time.time()})
        return FLOW + state
    monkeypatch.setattr(oauth, "begin", begin)
    monkeypatch.setattr(oauth, "token", lambda cfg, resource, principal: tokens.get(principal))
    return tokens, begun


@pytest.fixture
def clock(monkeypatch):
    """The Workers' clock: the system's time, from ``BASE``."""
    at = {"b": None}
    monkeypatch.setattr(timing, "clock", lambda: BASE + (at["b"].s.time if at["b"] is not None else 0))
    return at


@pytest.fixture(autouse=True)
def no_hints(monkeypatch):
    """No activation of Auth ends with a retry hint (auth.md §II.7: no state rests with one)."""
    real, hints = Auth._run, []

    def run(self, act):
        try:
            return real(self, act)
        except RetryLater as r:
            hints.append(r.after_ms)
            raise
    monkeypatch.setattr(Auth, "_run", run)
    yield
    assert hints == [], "Auth rested with a hint"


def auth(operator: bool = False, **kw) -> Bench:
    """An Auth with the admin end ``a`` and, with ``operator``, the operator end ``o`` (``init.operator``)."""
    return Bench(Auth, lambda own: AuthState(admins=[own.a], **({"operator": own.o} if operator else {}), **kw),
                 callers="abo" if operator else "ab")


def one(b: Bench, who, key, req) -> dict:
    return b.ask(who, (key, req))[key]


def session(b: Bench, principal: str = "alice", key: int = 1):
    return P.ep(P.ok_end(one(b, "a", key, {"op": "session", "principal": principal})))


def acquire(resource: str = "mcp", **more) -> dict:
    return {"op": "acquireCredential", "resource": resource, **more}


def ledger() -> Ledger:
    return effects.ledger()


def unsure_issue(b: Bench, end, key: int, monkeypatch, resource: str = "mcp") -> str:
    """An acquire whose grant was written and whose answer was lost: ``uncertain {call_id}``."""
    real = AuthStore.issue

    def lost(self, call_id, *a, **k):
        real(self, call_id, *a, **k)
        raise Unknown("the answer was lost")
    monkeypatch.setattr(AuthStore, "issue", lost)
    out = one(b, end, key, acquire(resource))
    monkeypatch.setattr(AuthStore, "issue", real)
    assert P.outcome(out) == "uncertain"
    return P.uncertain_call(out)


def unsure_refresh(b: Bench, end, key: int, cred: str, monkeypatch) -> str:
    """An OAuth refresh whose outside step began and never answered: the store says ``unknown`` of it."""
    def cut(cfg, resource, principal):
        raise RuntimeError("the token endpoint never answered")
    was = oauth.token
    monkeypatch.setattr(oauth, "token", cut)
    out = one(b, end, key, {"op": "refreshCredential", "cred": cred})
    monkeypatch.setattr(oauth, "token", was)
    assert P.outcome(out) == "uncertain"
    return P.uncertain_call(out)


# ---- handlers A1–A8: authority comes from the end, and is decided before anything is read into work ---------------


def test_a1_to_a8_each_operation_through_each_kind_of_end(cfg):
    b = auth()
    mine = session(b)
    assert b.state.bound == [Bound(mine.dual, "alice")]
    plain = {"session": "unbound", "derive": "unbound", "acquireCredential": "unbound", "grantAdmin": "unbound",
             "revoke": "unbound", "refreshCredential": "unbound", "resolveAuthorization": "unbound", "reconcile": "unbound"}
    for i, (op, why) in enumerate(plain.items(), 1):
        assert one(b, "b", i, {"op": op}) == P.refused(why), op
    for i, op in enumerate(["acquireCredential", "derive", "refreshCredential", "resolveAuthorization"], 20):
        assert one(b, "a", i, {"op": op}) == P.refused("not_permitted"), op
    for i, op in enumerate(["session", "grantAdmin"], 1):
        assert one(b, mine, i, {"op": op}) == P.refused("not_permitted"), op
    bad = [("a", {"op": "session", "principal": ""}), ("a", {"op": "session", "principal": 7}), ("a", {"op": "revoke"}),
           ("a", {"op": "revoke", "cred": "cred-0"}), ("a", {"op": "grantAdmin", "x": 1}),
           (mine, {"op": "derive", "resources": ["mcp"]}), (mine, {"op": "derive", "grants": [{"resource": "a"}, {"resource": "a"}]}),
           (mine, acquire(5)), (mine, acquire("mcp", scope="")), (mine, {"op": "revoke", "principal": "alice"}),
           (mine, {"op": "revoke", "cred": "c", "outside": "yes"}), ("b", {"op": "describe", "x": 1})]
    for i, (who, req) in enumerate(bad, 40):
        assert one(b, who, i, req) == P.refused("bad_request"), req
    assert b.state.work == [] and {k.job.req["op"] for k in b.state.record} == {"session"}     # refused by the handler
    assert "ok" in one(b, "b", 60, {"op": "describe"}) and "ok" in one(b, mine, 60, acquire(origin="s1"))


def test_a2_a_derived_end_is_never_wider_than_its_parent(cfg):
    b = auth()
    top = session(b)

    def derive(end, key, grants=None):
        out = one(b, end, key, {"op": "derive", **({"grants": grants} if grants is not None else {})})
        return P.ep(P.ok_end(out))
    child = derive(top, 1, [{"resource": "mcp"}, {"resource": "github", "scopes": ["repo:read", "repo:write"]}])
    assert one(b, child, 1, acquire("mcp"))["ok"]["scope"] == "use"
    assert one(b, child, 2, acquire("web")) == P.refused("not_allowed")
    less = derive(child, 3, [{"resource": "github", "scopes": ["repo:write", "admin"]}, {"resource": "web"}])
    assert next(x for x in b.state.bound if x.end == less.dual).grants == [Grant("github", ["repo:write"])]
    assert one(b, less, 1, acquire("github")) == P.refused("not_allowed")     # its only scope is not repo:read
    same = derive(child, 4)                                                    # absent: the caller's
    assert next(x for x in b.state.bound if x.end == same.dual).grants == next(x for x in b.state.bound if x.end == child.dual).grants
    empty = derive(less, 2, [{"resource": "mcp"}])
    assert next(x for x in b.state.bound if x.end == empty.dual).grants == []
    assert one(b, empty, 1, acquire("mcp")) == P.refused("not_allowed")
    assert one(b, top, 9, acquire("github"))["ok"]["scope"] == "repo:read"     # the parent's own is unchanged


def test_a2_at_most_64_ends_are_derived_through_one_end(cfg):
    b = auth()
    top = session(b)
    for k in range(MADE):
        assert "ok" in one(b, top, k, {"op": "derive"})
    assert one(b, top, MADE, {"op": "derive"}) == P.refused("too_many_ends")


def test_a3_grant_admin_and_the_hand_over(cfg):
    b = auth()
    new = P.ep(P.ok_end(one(b, "a", 1, {"op": "grantAdmin"})))
    assert new.dual in b.state.admins and len(b.state.admins) == 2
    alices = P.ep(P.ok_end(one(b, new, 1, {"op": "session", "principal": "alice"})))
    b.give_back("a")                                                           # the old admin hands over
    assert b.state.admins == [new.dual]                                        # closed, and no admin end any more
    assert "ok" in one(b, alices, 1, acquire())                                # bound ends are unaffected
    for k in range(2, ADMINS + 1):
        assert "ok" in one(b, new, k, {"op": "grantAdmin"})
    assert len(b.state.admins) == ADMINS and one(b, new, 99, {"op": "grantAdmin"}) == P.refused("too_many_ends")


# ---- serve: outside steps ----------------------------------------------------------------------------------------


def test_a4_a_reference_for_exactly_the_principal_resource_and_scope(cfg):
    b = auth()
    alice, bob = session(b), session(b, "bob", 2)
    got = one(b, alice, 1, acquire("github"))["ok"]
    assert set(got) == {"cred", "resource", "scope", "expires_at"} and (got["resource"], got["scope"]) == ("github", "repo:read")
    assert abs(got["expires_at"] - (time.time() + 3600) * 1000) < 60_000
    assert credentials.resolve(got["cred"], "github", cfg) == "s3cret-gh"
    assert credentials.resolve(got["cred"], "mcp", cfg) is None                # one resource only
    assert one(b, alice, 2, acquire("github", scope="repo:write")) == P.refused("not_allowed")     # the policy: repo:read only
    assert one(b, alice, 3, acquire("mcp", scope="admin")) == P.refused("scope_unsupported")       # one secret for every scope
    assert one(b, bob, 1, acquire("github")) == P.refused("not_allowed")
    assert one(b, alice, 4, acquire("nothing-here")) == P.refused("not_allowed")
    b2 = auth(credential_ttl_s=60)
    assert "ok" in one(b2, session(b2), 1, acquire())
    cfg["policy"]["allow"]["alice"].append("credential:elsewhere")
    assert one(b, alice, 5, acquire("elsewhere")) == P.refused("unknown_resource")
    assert one(b, alice, 1, acquire("github"))["ok"] == got                   # a repeat: the recorded answer


def test_a4_consent_is_pending_in_state_and_resolved_for_exactly_its_scope(cfg, consent):
    tokens, begun = consent
    b = auth()
    alice = session(b)
    first = one(b, alice, 1, acquire("notion"))["ok"]
    assert first == {"authorize": FLOW + "s0", "pending": oauth._name("s0")}
    [p] = b.state.pending
    assert (p.end, p.principal, p.resource, p.scope) == (alice.dual, "alice", "notion", "read")
    assert one(b, alice, 2, acquire("notion"))["ok"] == first and begun == ["s0"]     # the same pending, no new flow
    assert one(b, alice, 3, {"op": "resolveAuthorization", "pending": p.id}) == P.refused("authorization_pending")
    assert one(b, "b", 1, {"op": "resolveAuthorization", "pending": p.id}) == P.refused("unbound")
    other = P.ep(P.ok_end(one(b, alice, 4, {"op": "derive"})))
    assert one(b, other, 1, {"op": "resolveAuthorization", "pending": p.id}) == P.refused("unknown_pending")
    credentials.store(cfg).kept_delete("oauth-pending", p.id)                  # the callback completed it
    tokens["alice"] = "tok-a"
    got = one(b, alice, 5, {"op": "resolveAuthorization", "pending": p.id})["ok"]
    assert (got["resource"], got["scope"]) == ("notion", "read") and b.state.pending == []
    assert credentials.resolve(got["cred"], "notion", cfg) == "tok-a"


@pytest.mark.parametrize("case", ["mismatch", "expired", "gone"])
def test_a4_a_consent_that_cannot_give_exactly_the_scope_gives_nothing(case, cfg, consent):
    tokens, _ = consent
    b = auth()
    alice = session(b)
    pending = one(b, alice, 1, acquire("notion"))["ok"]["pending"]
    vault = credentials.store(cfg)
    if case == "expired":
        vault.kept_put("oauth-pending", pending, {"at": time.time() - oauth.PENDING_S - 1})
    else:
        vault.kept_delete("oauth-pending", pending)
    if case == "mismatch":                                                     # the user granted more than was asked
        tokens["alice"] = "tok-a"
        vault.kept_put("oauth-tokens", oauth._name("alice", "notion"), {"access_token": "tok-a", "scope": "read write"})
    why = {"mismatch": "scope_mismatch", "expired": "authorization_expired", "gone": "authorization_expired"}[case]
    assert one(b, alice, 2, {"op": "resolveAuthorization", "pending": pending}) == P.refused(why)
    assert b.state.pending == [] and not list(vault._vault().glob("cred-*"))


def test_a4_refresh_gives_the_same_principal_resource_and_scope_and_never_wider(cfg):
    b = auth()
    alice, bob = session(b), session(b, "bob", 2)
    old = one(b, alice, 1, acquire("github"))["ok"]
    new = one(b, alice, 2, {"op": "refreshCredential", "cred": old["cred"]})["ok"]
    assert new["cred"] != old["cred"] and (new["resource"], new["scope"]) == ("github", "repo:read")
    assert credentials.resolve(old["cred"], "github", cfg) == "s3cret-gh"      # the old one stays until it expires
    assert one(b, bob, 1, {"op": "refreshCredential", "cred": old["cred"]}) == P.refused("unknown_credential")
    narrow = P.ep(P.ok_end(one(b, alice, 3, {"op": "derive", "grants": [{"resource": "mcp"}]})))
    assert one(b, narrow, 1, {"op": "refreshCredential", "cred": old["cred"]}) == P.refused("not_allowed")
    cfg["policy"]["allow"]["alice"].remove("credential:github:repo:read")
    assert one(b, alice, 4, {"op": "refreshCredential", "cred": old["cred"]}) == P.refused("not_allowed")   # re-checked now
    assert one(b, alice, 5, {"op": "refreshCredential", "cred": "cred-" + "0" * 24}) == P.refused("unknown_credential")


def test_a4_a5_revoke_ends_references_and_never_outside_unless_asked(cfg):
    b = auth()
    alice, bob = session(b), session(b, "bob", 2)
    a1, a2 = (one(b, alice, k, acquire())["ok"]["cred"] for k in (1, 2))
    b1 = one(b, bob, 1, acquire())["ok"]["cred"]
    assert one(b, bob, 2, {"op": "revoke", "cred": a1}) == P.refused("unknown_credential")
    assert one(b, alice, 3, {"op": "revoke", "cred": a1, "outside": True}) == P.refused("outside_unsupported")
    assert credentials.resolve(a1, "mcp", cfg) == "s3cret-mcp"                 # nothing revoked by the refusal
    assert one(b, alice, 4, {"op": "revoke", "cred": a1}) == P.ok({"revoked": 1, "outside": 0})
    assert credentials.resolve(a1, "mcp", cfg) is None and credentials.resolve(a2, "mcp", cfg) == "s3cret-mcp"
    assert one(b, alice, 5, {"op": "refreshCredential", "cred": a1}) == P.refused("revoked")
    assert one(b, "a", 10, {"op": "revoke", "principal": "alice"}) == P.ok({"revoked": 2, "outside": 0})
    assert credentials.resolve(a2, "mcp", cfg) is None and credentials.resolve(b1, "mcp", cfg) == "s3cret-mcp"
    assert one(b, "a", 11, {"op": "revoke", "principal": "bob", "resource": "github"}) == P.ok({"revoked": 0, "outside": 0})


def test_a6_describe_reveals_only_what_the_end_carries(cfg):
    b = auth()
    alice = session(b)
    child = P.ep(P.ok_end(one(b, alice, 1, {"op": "derive", "grants": [{"resource": "github", "scopes": ["repo:read"]}]})))
    d = one(b, child, 1, {"op": "describe"})["ok"]
    assert (d["bound"], d["principal"], d["admin"], d["grants"]) == (True, "alice", False, [{"resource": "github", "scopes": ["repo:read"]}])
    assert d["scopes"] == [{"resource": "github", "scopes": ["repo:read"], "default": "repo:read"}]
    assert d["credential_ttl_s"] == 3600 and d["revokes_outside"] is False
    assert d["effects"]["class"] == "idempotent" and d["effects"]["reconcile"] is True and d["effects"]["fences"] == []
    assert d["effects"]["repeat_safe"] == ["acquireCredential", "resolveAuthorization", "revoke"] and d["effects"]["supersedable"] == []
    # auth.md §4.1, change 5: the operations never ``uncertain``; every other one of Auth's own may be
    assert d["effects"]["effect_free"] == ["derive", "grantAdmin", "resolve", "session"]
    assert d["timed"] == {"adopt_ms": tool.ADOPT_MS, "end_retry_ms": 30_000, "operator_recheck_ms": 60_000}
    assert d["operator"] is False
    assert "session" not in d["ops"] and {"acquireCredential", "refreshCredential", "derive"} <= set(d["ops"])
    top = one(b, alice, 2, {"op": "describe"})["ok"]
    assert {s["resource"] for s in top["scopes"]} == {"github", "notion"}
    admin = one(b, "a", 2, {"op": "describe"})["ok"]
    assert (admin["admin"], admin["bound"], admin["scopes"]) == (True, False, []) and "revoke" not in admin["effects"]["repeat_safe"]
    assert admin["effects"]["repeat_safe"] == ["acquireCredential", "resolveAuthorization"]    # a revoke by principal: no
    assert admin["effects"]["effect_free"] == d["effects"]["effect_free"]
    assert set(admin["ops"]) == {"session", "revoke", "grantAdmin"}
    plain = one(b, "b", 1, {"op": "describe"})["ok"]
    assert (plain["bound"], plain["admin"], plain["scopes"], plain["ops"]) == (False, False, [], {})
    o = auth(operator=True, end_retry_ms=None, operator_recheck_ms=5_000)
    op = one(o, "o", 1, {"op": "describe"})["ok"]
    assert (op["operator"], op["admin"], op["bound"], set(op["ops"])) == (True, False, False, {"resolve"})
    assert op["timed"] == {"adopt_ms": tool.ADOPT_MS, "end_retry_ms": None, "operator_recheck_ms": 5_000}


def test_a12_a13_a14_release_replies_and_notices_are_read(cfg):
    b = auth()
    alice = session(b)
    b.send(alice, P.Reply(7, {"op": "x"}, P.ok()), P.Withdraw(1), P.Stop())
    b.s.run()
    assert b.state.strays == 3 and not b.state.stopping                 # A11: a Stop through a bound end does nothing
    assert "ok" in one(b, alice, 1, acquire())
    b.send(alice, P.Release(2))
    b.s.run()
    assert b.state.low == {alice.dual: 2} and all(k.job.via != alice.dual for k in b.state.record)


# ---- uncertain calls and their evidence ---------------------------------------------------------------------------


def test_an_uncertain_acquire_is_settled_by_the_stores_evidence(cfg, monkeypatch):
    b = auth()
    alice = session(b)
    cid = unsure_issue(b, alice, 1, monkeypatch)
    [grant] = list(credentials.store(cfg)._vault().glob("cred-*"))
    assert one(b, alice, 2, {"op": "reconcile", "call_id": cid}) == P.ok({"disposition": "happened"})
    assert not grant.exists()                                                  # nobody held it: ended
    kept = ledger().row(cid)["resolution"]
    assert (kept["disposition"], kept["basis"]) == ("happened", "reconciled")
    assert one(b, alice, 1, acquire()) == P.ok({"resolved": "happened"})
    assert "cred" in one(b, alice, 3, acquire())["ok"]                         # a new key acquires again


def test_reconcile_is_served_in_settle_and_fences_by_the_store(cfg, monkeypatch):
    """change 2: a caller's ``reconcile`` is served in ``SETTLE`` (Auth's hook writes its store), never in ``SERVE``."""
    b = auth()
    alice = session(b)
    monkeypatch.setattr(AuthStore, "issue", lambda self, *a, **k: (_ for _ in ()).throw(Unknown("sent nothing, said nothing")))
    cid = P.uncertain_call(one(b, alice, 1, acquire()))
    real, seen = AuthStore.lookup, []
    monkeypatch.setattr(AuthStore, "lookup", lambda self, c: seen.append(b.s.state("it").step) or real(self, c))
    start = len(steps(b.s))
    assert one(b, alice, 2, {"op": "reconcile", "call_id": cid}) == P.ok({"disposition": "not_happened"})
    assert seen == ["SETTLE"]               # the control state of the activation that asked the store
    assert steps(b.s)[start:] == ["SETTLE", "SERVE"]
    monkeypatch.undo()
    with pytest.raises(Fenced):                                                # a late issue under it never lands
        AuthStore(cfg).issue(cid, "mcp", "alice", "use", 60)
    assert not list(credentials.store(cfg)._vault().glob("cred-*"))


def test_an_unknown_refresh_is_never_sent_again_and_stays_unknown(cfg, consent, monkeypatch):
    tokens, _ = consent
    tokens["alice"] = "tok-a"
    b = auth()
    alice = session(b)
    cred = one(b, alice, 1, acquire("notion"))["ok"]["cred"]
    cid = unsure_refresh(b, alice, 2, cred, monkeypatch)
    sent = []
    monkeypatch.setattr(oauth, "token", lambda *a: sent.append(a) or "tok-b")
    with pytest.raises(Unknown):                                               # the same call_id: nothing is sent again
        AuthStore(cfg).refresh(cid, cred, "alice", 60)
    assert sent == []
    assert one(b, alice, 3, {"op": "reconcile", "call_id": cid}) == P.ok({"disposition": "unknown"})
    assert ledger().row(cid)["resolution"] is None


def test_a_store_without_dedup_all_cannot_make_an_idempotent_auth(tmp_path):
    world(tmp_path, credential_store={"dedup_all": False})
    try:
        b = auth()
        alice = session(b)
        b.send(alice, (1, acquire()))
        with pytest.raises(runtime.NotHere):
            b.s.run()
        n = auth(effect="nonrepeatable")
        got = one(n, session(n), 1, acquire())
        assert "cred" in got["ok"] and one(n, "a", 9, {"op": "describe"})["ok"]["effects"]["class"] == "nonrepeatable"
    finally:
        runtime.configure({})


# ---- stopping: A9, A9b, A10, and the end check ----------------------------------------------------------------------


def stop(b: Bench, via="a") -> None:
    b.send(via, P.Stop())
    b.s.run()


def gone(b: Bench) -> bool:
    return "it" not in b.s.executors


def test_a10_a9_a9b_after_stop_new_calls_are_ending_repeats_and_settlement_are_served(cfg, monkeypatch):
    b = auth()
    alice = session(b)
    first = one(b, alice, 1, acquire())
    cid = unsure_issue(b, alice, 2, monkeypatch)
    monkeypatch.setattr(AuthStore, "lookup", lambda self, c: "unknown")      # the store cannot say: the operator's
    stop(b)
    assert b.state.stopping and b.state.ending_check.operator == [cid]
    b.send(alice, (1, acquire()), (3, acquire()), (4, {"op": "describe"}), (5, {"op": "resolver", "calls": [cid], "rights": ["check"]}),
           (6, {"op": "unsettled"}), (7, {"op": "reconcile", "call_id": cid}))
    b.s.run()
    said = {m.key: m.out for m in b.me.read(P.Reply, alice)}
    assert said[1] == first and said[3] == said[4] == said[5] == P.refused("ending")
    assert [c["call_id"] for c in said[6]["ok"]["calls"]] == [cid] and said[7] == P.ok({"disposition": "unknown"})
    stop(b, "a")                                                               # a second Stop: read, no effect (A11)
    assert b.state.strays == 1 and not gone(b)
    decided = {"resolution_id": "mine", "disposition": "happened", "by": "alice"}
    assert one(b, alice, 8, {"op": "record_resolution", "call_id": cid, "resolution": decided}) == P.ok({"recorded": "mine"})
    assert gone(b)


def test_stopping_answers_what_was_read_gives_every_end_back_and_terminates(cfg):
    b = auth()
    alice = session(b)
    b.send(alice, (1, acquire()))
    b.send("a", P.Stop())
    b.s.run()
    assert gone(b)
    said = {m.key: m.out for m in b.me.read(P.Reply, alice)}
    assert "cred" in said[1]["ok"]                                             # read before Stop: answered
    last = [steps for name, _, steps in b.s.journal if name == "it" and steps][-1]
    assert [type(x).__name__ for x in last] == ["Term"]                        # the first and only step of its last activation


def test_the_end_check_settles_by_the_store_and_hands_the_rest_to_the_operator(cfg, consent, monkeypatch):
    tokens, _ = consent
    tokens["alice"] = "tok-a"
    b = auth(operator=True)
    alice = session(b)
    c1 = unsure_issue(b, alice, 1, monkeypatch)
    cred = one(b, alice, 2, acquire("notion"))["ok"]["cred"]
    c2 = unsure_refresh(b, alice, 3, cred, monkeypatch)
    # auth.md §2: the operator end lists the unsettled calls at any time, not only at the end (committed, queryable state)
    assert [c["call_id"] for c in one(b, "o", 9, {"op": "unsettled"})["ok"]["calls"]] == [c1, c2]
    stop(b)
    assert not gone(b) and b.state.stopping
    made = next(x["executors"]["it"] for x in b.s.history if "it" in x["executors"]
                and (s := P.state_of(x["executors"]["it"]["data"])) and s[1].get("ending_check"))
    assert P.state_of(made["data"])[1]["ending_check"] == {"todo": [c1, c2], "tries": 0, "operator": []}   # committed before any lookup
    r1 = ledger().row(c1)["resolution"]
    assert (r1["disposition"], r1["basis"]) == ("happened", "reconciled") and ledger().row(c2)["resolution"] is None
    assert b.state.ending_check.operator == [c2] and b.state.ending_check.todo == []
    assert one(b, "a", 10, {"op": "unsettled"})["ok"]["calls"] == []    # change 8: an admin end lists only its own calls
    listed = one(b, "o", 10, {"op": "unsettled"})["ok"]["calls"]       # the operator end: every call of Auth
    assert [c["call_id"] for c in listed] == [c2]
    assert not gone(b)                                                         # never ends with one left
    said = {"resolution_id": "op-1", "disposition": "happened", "by": "operator", "note": "checked at the server"}
    assert one(b, "a", 11, {"op": "record_resolution", "call_id": c2, "resolution": said}) == P.refused("unknown_call")
    assert one(b, "o", 11, {"op": "record_resolution", "call_id": c2, "resolution": said}) == P.ok({"recorded": "op-1"})
    assert gone(b) and ledger().row(c2)["resolution"]["resolution_id"] == "op-1"


def down_store(monkeypatch, asked: list, at: list) -> None:
    def down(self, call_id):
        asked.append(call_id)
        at.append(timing.clock())
        raise credentials.StoreUnavailable("down")
    monkeypatch.setattr(AuthStore, "lookup", down)


def of(b: Bench, duty: str) -> list:
    return [w for w in b.state.waits if w.id.startswith(duty + ":")]


def test_an_unavailable_store_is_tried_five_rounds_woken_by_waits_and_never_read_as_none(cfg, monkeypatch, clock):
    """change 3: after each round that found the store unavailable, ``SETTLE`` commits ``wait_ms`` and spawns its
    ``round`` Wait for it (now + 30, 60, 120, 240 s); the Wait's ``woke`` alone wakes Auth; no retry hint; the fifth
    round hands both calls to the operator. Callers' calls are served at once meanwhile."""
    b = clock["b"] = auth(operator=True)
    alice = session(b)
    c1, c2 = unsure_issue(b, alice, 1, monkeypatch), unsure_issue(b, alice, 2, monkeypatch)
    asked, at, waits = [], [], []
    down_store(monkeypatch, asked, at)
    stop(b)
    first = b.state.ending_check.wait_ms
    listed = one(b, "o", 30, {"op": "unsettled"})["ok"]["calls"]          # served at once, not at wait_ms
    assert [c["call_id"] for c in listed] == [c1, c2] and b.state.ending_check.wait_ms == first and len(asked) == 2
    while b.state.ending_check.todo:
        check = b.state.ending_check
        [w] = of(b, "round")
        assert w.until_ms == check.wait_ms and len(b.s.named("std.wait")) == 1
        waits.append(check.wait_ms - at[-1])
        assert "it" not in b.s.waited       # it rests with no hint
        b.s.time = w.until_ms - BASE        # nothing else arrives: the Wait's time comes
        b.s.run()
    assert waits == [30_000, 60_000, 120_000, 240_000] and asked == [c1, c2] * 5
    assert b.state.ending_check.operator == [c1, c2] and b.state.ending_check.tries == 5
    assert b.state.ending_check.wait_ms is None and of(b, "round") == []
    assert ledger().row(c1)["resolution"] is None and ledger().row(c2)["resolution"] is None
    assert len(b.s.sent(P.Woke)) == 4 and not gone(b)
    for k, c in ((20, c1), (21, c2)):
        said = {"resolution_id": f"op-{k}", "disposition": "happened", "by": "operator"}
        assert one(b, "o", k, {"op": "record_resolution", "call_id": c, "resolution": said}) == P.ok({"recorded": f"op-{k}"})
    assert gone(b) and b.s.named("std.wait") == []


def test_with_end_retry_off_the_store_is_tried_one_round(cfg, monkeypatch, clock):
    """change 3, ``end_retry_ms: null``: one round; what the store cannot answer goes to the operator at once, and no
    ``round`` Wait is spawned."""
    b = clock["b"] = auth(operator=True, end_retry_ms=None)
    alice = session(b)
    c1 = unsure_issue(b, alice, 1, monkeypatch)
    asked = []
    down_store(monkeypatch, asked, [])
    stop(b)
    assert asked == [c1] and b.state.ending_check.operator == [c1] and b.state.ending_check.tries == 1
    assert of(b, "round") == [] and [w.id for w in b.state.waits] == ["recheck:1"]


def test_a_stale_round_woke_after_the_round_ran_changes_nothing(cfg, monkeypatch, clock):
    """A13: the round's Wait wakes after a message already ran the round it was for: its ``woke`` drops the record and
    runs no round; the next round's Wait is planned for the next ``wait_ms``."""
    b = clock["b"] = auth(operator=True)
    alice = session(b)
    unsure_issue(b, alice, 1, monkeypatch)
    asked = []
    down_store(monkeypatch, asked, [])
    stop(b)
    [w] = of(b, "round")
    b.send("b", P.Woke(id=w.id))            # its id, over an end that is no Wait's: a stray
    b.s.run()
    assert b.state.strays == 1 and of(b, "round") == [w] and len(asked) == 1
    sleeping = b.s.sleeping
    b.s.sleeping = lambda n: n in b.s.named("std.wait") and not b.s.context(n).closed()    # a slow Worker
    b.s.time = w.until_ms - BASE
    assert "ok" in one(b, "o", 1, {"op": "unsettled"})      # this activation runs round 2
    assert len(asked) == 2 and b.state.ending_check.tries == 2 and of(b, "round") == [w]    # covered by the tracked Wait
    b.s.sleeping = sleeping
    b.s.run()                               # the old Wait's ``woke`` comes now
    assert len(asked) == 2 and b.state.ending_check.tries == 2     # no round run by it
    [w2] = of(b, "round")
    assert w2.id != w.id and w2.until_ms == b.state.ending_check.wait_ms


def operator_says(cid: str, disposition: str = "happened") -> None:
    """The operator's decision written in the effect ledger directly, outside Auth (admin.md §4.6)."""
    ledger().resolve(cid, {"resolution_id": "op-" + cid[:8], "call_id": cid, "disposition": disposition, "by": "operator",
                           "at": 1, "basis": "statement", "retry": "none"})


def test_resolve_adopts_a_decision_written_in_the_ledger(cfg, monkeypatch):
    """change 4: ``resolve {call_id}`` through the operator end adopts the ledger's decision (``ok {call_id,
    disposition}``); ``unresolved`` before one is written, ``unknown_call`` for a call that is not unsettled; served
    before and after ``Stop``."""
    b = auth(operator=True)
    alice = session(b)
    done = one(b, alice, 1, acquire())
    settled = next(k.call_id for k in b.state.record if k.job.key == 1 and k.job.via == alice.dual)
    cid = unsure_issue(b, alice, 2, monkeypatch)
    assert one(b, "o", 1, {"op": "resolve", "call_id": cid}) == P.refused("unresolved")
    assert [k.st for k in b.state.record if k.call_id == cid] == [St.UNCERTAIN]          # nothing changed
    assert one(b, "o", 2, {"op": "resolve", "call_id": "c-none"}) == P.refused("unknown_call")
    assert one(b, "o", 3, {"op": "resolve", "call_id": settled}) == P.refused("unknown_call")   # answered ok, never unsettled
    assert one(b, "o", 4, {"op": "resolve"}) == P.refused("bad_request")
    operator_says(cid)
    assert one(b, "o", 5, {"op": "resolve", "call_id": cid}) == P.ok({"call_id": cid, "disposition": "happened"})
    assert one(b, alice, 2, acquire()) == P.ok({"resolved": "happened"}) and "cred" in done["ok"]
    assert one(b, "o", 6, {"op": "resolve", "call_id": cid}) == P.ok({"call_id": cid, "disposition": "happened"})  # the same
    late = unsure_issue(b, alice, 3, monkeypatch)
    monkeypatch.setattr(AuthStore, "lookup", lambda self, c: "unknown")
    stop(b)
    assert b.state.ending_check.operator == [late]
    assert one(b, "o", 7, {"op": "resolve", "call_id": late}) == P.refused("unresolved")
    operator_says(late, "not_happened")
    assert one(b, "o", 8, {"op": "resolve", "call_id": late}) == P.ok({"call_id": late, "disposition": "not_happened"})
    assert gone(b)


def test_an_admin_end_cannot_resolve(cfg, monkeypatch):
    b = auth(operator=True)
    alice = session(b)
    cid = unsure_issue(b, alice, 1, monkeypatch)
    operator_says(cid)
    assert one(b, "a", 1, {"op": "resolve", "call_id": cid}) == P.refused("not_permitted")
    assert one(b, alice, 2, {"op": "resolve", "call_id": cid}) == P.refused("not_permitted")
    assert one(b, "b", 1, {"op": "resolve", "call_id": cid}) == P.refused("unbound")
    assert [k.st for k in b.state.record if k.call_id == cid] == [St.UNCERTAIN]


def test_the_operator_end_settles_any_call_at_any_time_and_can_do_nothing_else(cfg, monkeypatch):
    """change 8: the operator end checks, settles and lists every call of Auth, of any end, before and after ``Stop``;
    ``session``, ``revoke``, ``grantAdmin``, an outside operation through it are ``not_permitted``; its ``Stop`` is read
    and has no effect; it is never given back by Auth before the end."""
    b = auth(operator=True)
    alice = session(b)
    c1 = unsure_issue(b, alice, 1, monkeypatch)
    for k, req in enumerate([{"op": "session", "principal": "x"}, {"op": "revoke", "principal": "alice"}, {"op": "grantAdmin"},
                             acquire(), {"op": "derive"}], 1):
        assert one(b, "o", k, req) == P.refused("not_permitted"), req
    b.send("o", P.Stop())
    b.s.run()
    assert not b.state.stopping and b.state.strays == 1
    assert [c["call_id"] for c in one(b, "o", 10, {"op": "unsettled"})["ok"]["calls"]] == [c1]
    assert one(b, "o", 11, {"op": "check_effect", "call_id": c1, "disposition": "happened"})["ok"]["allowed"] is True
    said = {"resolution_id": "op-1", "disposition": "happened", "by": "operator"}
    assert one(b, "o", 12, {"op": "record_resolution", "call_id": c1, "resolution": said}) == P.ok({"recorded": "op-1"})
    assert b.own["o"] in b.state.resolvers and b.own["o"] in b.s.incoming      # no call left: still held
    c2 = unsure_issue(b, alice, 2, monkeypatch)                               # a call made later
    b.give_back(alice)                                                         # its caller gone
    monkeypatch.setattr(AuthStore, "lookup", lambda self, c: "unknown")       # the end hands it to the operator
    stop(b)
    for k, req in enumerate([{"op": "session", "principal": "x"}, {"op": "grantAdmin"}], 20):
        assert one(b, "o", k, req) == P.refused("not_permitted"), req
    assert [c["call_id"] for c in one(b, "o", 30, {"op": "unsettled"})["ok"]["calls"]] == [c2]
    assert one(b, "o", 31, {"op": "reconcile", "call_id": c2}) == P.ok({"disposition": "unknown"})
    assert one(b, "o", 32, {"op": "record_resolution", "call_id": c2, "resolution": {**said, "resolution_id": "op-2"}}) \
        == P.ok({"recorded": "op-2"})
    assert gone(b)


def test_a_decision_written_in_the_ledger_with_no_message_is_adopted_at_the_recheck(cfg, monkeypatch, clock):
    """change 4: ``END_OPERATOR`` keeps a ``recheck`` Wait (60 s, then doubling); a decision the operator wrote in the
    ledger with no message is adopted when it wakes, and Auth ends."""
    b = clock["b"] = auth()
    alice = session(b)
    cid = unsure_issue(b, alice, 1, monkeypatch)
    monkeypatch.setattr(AuthStore, "lookup", lambda self, c: "unknown")
    stop(b)
    check = b.state.ending_check
    [w] = of(b, "recheck")
    assert check.operator == [cid] and w.until_ms == check.recheck_ms and check.rechecks == 1
    assert BASE + b.s.time - 60_000 < w.until_ms - 60_000 <= BASE + b.s.time
    b.s.time = w.until_ms - BASE            # the first re-check: nothing decided yet
    b.s.run()
    [w2] = of(b, "recheck")
    assert b.state.ending_check.rechecks == 2 and w2.until_ms == b.state.ending_check.recheck_ms
    assert w2.until_ms - w.until_ms >= 120_000 and not gone(b)
    operator_says(cid)                      # no message to Auth
    b.s.time = w2.until_ms - BASE
    b.s.run()
    assert gone(b) and len(b.s.sent(P.Woke)) == 2
    assert [m.out for m in b.me.read(P.Reply, alice)] == []                   # nothing owed to the caller


def test_with_the_recheck_off_a_handed_call_waits_for_a_message(cfg, monkeypatch, clock):
    b = clock["b"] = auth(operator_recheck_ms=None)
    alice = session(b)
    cid = unsure_issue(b, alice, 1, monkeypatch)
    monkeypatch.setattr(AuthStore, "lookup", lambda self, c: "unknown")
    stop(b)
    assert b.state.waits == [] and b.state.ending_check.recheck_ms is None and not gone(b)
    operator_says(cid)
    b.s.time += 10 * tool.ADOPT_MS
    b.s.run()
    assert not gone(b)                      # nothing wakes it
    assert one(b, alice, 9, {"op": "describe"}) == P.refused("ending") and gone(b)


def test_ending_gives_back_the_recheck_wait(cfg, monkeypatch, clock):
    b = clock["b"] = auth(operator=True)
    alice = session(b)
    cid = unsure_issue(b, alice, 1, monkeypatch)
    monkeypatch.setattr(AuthStore, "lookup", lambda self, c: "unknown")
    stop(b)
    [w] = of(b, "recheck")
    assert len(b.s.named("std.wait")) == 1
    said = {"resolution_id": "op-1", "disposition": "happened", "by": "operator"}
    assert one(b, "o", 1, {"op": "record_resolution", "call_id": cid, "resolution": said}) == P.ok({"recorded": "op-1"})
    assert gone(b) and b.s.named("std.wait") == [] and b.s.sent(P.Woke) == []      # given back before its time: no woke


def test_a_decision_made_before_the_lookup_wins_and_the_store_is_not_asked(cfg, monkeypatch):
    b = auth()
    alice = session(b)
    cid = unsure_issue(b, alice, 1, monkeypatch)
    said = {"resolution_id": "mine", "disposition": "happened", "by": "alice"}
    assert one(b, alice, 2, {"op": "record_resolution", "call_id": cid, "resolution": said}) == P.ok({"recorded": "mine"})
    monkeypatch.setattr(AuthStore, "lookup", lambda self, c: pytest.fail("asked"))
    stop(b)
    assert gone(b) and ledger().row(cid)["resolution"]["resolution_id"] == "mine"


def test_the_end_check_after_a_worker_lost_at_each_commit(tmp_path, consent, monkeypatch):
    """Lost after every commit of ``stopping``: the same outcome, one resolution, never a lookup read as ``none``."""
    tokens, _ = consent

    def scenario(i: int, crash_after: int | None):
        world(tmp_path, f"w{i}")
        tokens["alice"] = "tok-a"
        b = auth()
        alice = session(b)
        c1 = unsure_issue(b, alice, 1, monkeypatch)
        cred = one(b, alice, 2, acquire("notion"))["ok"]["cred"]
        c2 = unsure_refresh(b, alice, 3, cred, monkeypatch)
        start = len(b.s.journal)
        if crash_after is not None:
            b.s.crash_at = start + crash_after
        b.send("a", P.Stop())
        try:
            b.s.run()
        except Crash:
            b.s.run()
        assert b.state.ending_check.operator == [c2] and not gone(b)
        assert ledger().row(c1)["resolution"]["basis"] == "reconciled"
        db = effects.connect(ledger().path)
        assert [k for (k,) in db.execute("SELECT kind FROM log WHERE call_id = ?", (c1,))].count("resolved") == 1
        return len(b.s.journal) - start
    try:
        total = scenario(0, None)
        for at in range(1, total + 1):
            scenario(at, at)
    finally:
        runtime.configure({})


def test_an_acquire_after_a_worker_lost_at_each_commit_gives_one_reference(tmp_path):
    def scenario(i: int, crash_after: int | None):
        cfg = world(tmp_path, f"w{i}")
        b = auth()
        alice = session(b)
        if crash_after is not None:
            b.s.crash_at = len(b.s.journal) + crash_after
        start = len(b.s.journal)
        b.send(alice, (1, acquire()))
        try:
            b.s.run()
        except Crash:
            b.s.run()
        [got] = [m.out for m in b.me.read(P.Reply, alice)]
        grants = list(credentials.store(cfg)._vault().glob("cred-*"))
        assert [g.name for g in grants] == [got["ok"]["cred"]]                 # the repeat gave the same reference
        return len(b.s.journal) - start
    try:
        total = scenario(0, None)
        for at in range(1, total + 1):
            scenario(at, at)
    finally:
        runtime.configure({})


# ---- the store (§II.6) -------------------------------------------------------------------------------------------


def test_the_store_keeps_every_operation_under_its_call_id(cfg):
    store = AuthStore(cfg)
    a = store.issue("c1", "mcp", "alice", "use", 60)
    assert store.issue("c1", "mcp", "alice", "use", 60) == a                   # a repeat: the same reference
    assert store.lookup("c1") == "done" and credentials.resolve(a["cred"], "mcp", cfg) is None   # nobody held it: ended
    assert store.lookup("c1") == "done"                                        # asked again: the same, nothing more
    with pytest.raises(Fenced):
        store.issue("c1", "mcp", "alice", "use", 60)
    assert store.lookup("c2") == "none" and store.lookup("c2") == "none"
    with pytest.raises(Fenced):
        store.issue("c2", "mcp", "alice", "use", 60)
    r = store.refresh("c3", store.issue("c4", "mcp", "alice", "use", 60)["cred"], "alice", 60)
    assert store.refresh("c3", "anything", "alice", 60) == r
    assert store.revoke("c5", r["cred"], "alice", False) == {"revoked": 1, "outside": 0} == store.revoke("c5", r["cred"], "alice", False)
    assert store.lookup("c5") == "done"


def test_a_replayed_whole_principal_revoke_never_ends_a_later_reference(cfg):
    store = AuthStore(cfg)
    early = store.issue("i1", "mcp", "alice", "use", 60)["cred"]
    real = store._revoked
    store._revoked = lambda *a: (_ for _ in ()).throw(Crash())                # lost before it ended anything
    with pytest.raises(Crash):
        store.revoke_principal("r1", "alice", None, False)
    store._revoked = real
    late = store.issue("i2", "mcp", "alice", "use", 60)["cred"]
    assert store.revoke_principal("r1", "alice", None, False) == {"revoked": 1, "outside": 0}
    assert credentials.resolve(early, "mcp", cfg) is None and credentials.resolve(late, "mcp", cfg) == "s3cret-mcp"


def test_the_sweep_removes_expired_and_revoked_grants_never_a_live_one(cfg):
    store = AuthStore(cfg)
    vault = credentials.store(cfg)._vault()
    old = store.issue("i1", "mcp", "alice", "use", 1)["cred"]
    ended = store.issue("i2", "mcp", "alice", "use", 1)["cred"]
    store.revoke("r1", ended, "alice", False)
    time.sleep(1.1)
    live = store.issue("i3", "mcp", "alice", "use", 60)["cred"]               # each issue sweeps its principal
    assert sorted(p.name for p in vault.glob("cred-*")) == [live]
    assert [g["cred"] for g in store._index("alice")] == [live] and old != live


def test_no_secret_in_any_state_answer_or_ledger(cfg, consent):
    tokens, _ = consent
    tokens["alice"] = "tok-secret-a"
    b = auth()
    alice = session(b)
    for k, r in enumerate(["mcp", "github", "notion"], 1):
        got = one(b, alice, k, acquire(r))
        assert "ok" in got, (r, got)
        assert "ok" in one(b, alice, 10 + k, {"op": "refreshCredential", "cred": got["ok"]["cred"]})
    one(b, "a", 30, {"op": "revoke", "principal": "alice"})
    states = [P.state_of(x["executors"]["it"]["data"]) for x in b.s.history if "it" in x["executors"]]
    seen = json.dumps(states, default=str) + str(b.s.sent(P.Reply)) + ledger().path.read_bytes().decode("latin-1")
    assert "cred-" in seen
    for secret in (*SECRETS.values(), "tok-secret-a"):
        assert secret not in seen


def test_the_end_goes_through_its_control_states_in_order(cfg, consent, monkeypatch):
    """auth.md Part II: SERVE → END_CHECK (commits what to look up) → SETTLE (asks the store) → END_OPERATOR (keeps the
    re-check) → ENDING → ENDED; each hands back to SERVE, which picks the next (change 2: SETTLE replaces END_LOOKUP)."""
    b = auth(operator=True)
    alice = session(b)
    cid = unsure_issue(b, alice, 1, monkeypatch)
    monkeypatch.setattr(AuthStore, "lookup", lambda self, c: "unknown")
    stop(b)
    seen = steps(b.s)
    ending = seen[seen.index("END_CHECK"):]
    assert [x for x in ending if x != "SERVE"] == ["END_CHECK", "SETTLE", "END_OPERATOR"] and not gone(b)
    assert ending == ["END_CHECK", "SERVE", "SETTLE", "SERVE", "END_OPERATOR", "SERVE"]     # each hands back to SERVE
    said = {"resolution_id": "op-1", "disposition": "happened", "by": "operator"}
    assert one(b, "o", 2, {"op": "record_resolution", "call_id": cid, "resolution": said}) == P.ok({"recorded": "op-1"})
    after = steps(b.s)[len(seen):]
    assert after == ["ENDING", "ENDED"] and gone(b)


# ---- its own states (changes 1, 7) -----------------------------------------------------------------------------------


def test_auth_states_are_its_own():
    """change 7: Auth declares its control field and every state of auth.md §II.5 itself, on the library (which has
    none), and is not the reference Tool."""
    import entelia_auth
    names = sorted(k[1] for k in Auth._table if k[0] == "state")
    assert names == sorted(["SERVE", "RECOVER", "ADOPT", "ISSUE", "REFRESH", "REVOKE", "SETTLE", "END_CHECK", "END_OPERATOR",
                            "ENDING", "ENDED"])
    assert Auth.control_field == "step" and AuthState().step == "SERVE" and not issubclass(Auth, tool.Tool)
    for gone_ in ("END_LOOKUP", "TICK_MS"):
        assert not hasattr(entelia_auth, gone_), gone_
    for gone_ in ("for_the_operator", "end_lookup", "rest_round", "after_serving"):
        assert not hasattr(Auth, gone_), gone_
    assert "end_wait_s" not in AuthState.field_schemas() and "next" not in entelia_auth.EndCheck.field_schemas()


def test_each_outside_operation_is_served_in_its_own_state(tmp_path):
    """change 1: the three outside operations read in one activation are served in ``REVOKE``, ``ISSUE``, ``REFRESH``
    (the oldest routed call first), one commit per call; the Worker lost before and after each commit gives one answer
    to each."""
    def scenario(i: int, crash_after: int | None):
        cfg = world(tmp_path, f"w{i}")
        b = auth()
        alice = session(b)
        one_, two = (one(b, alice, k, acquire())["ok"]["cred"] for k in (1, 2))
        start, before, first = len(b.s.journal), len(steps(b.s)), len(b.s.history)
        if crash_after is not None:
            b.s.crash_at = start + crash_after
        b.send(alice, (3, {"op": "revoke", "cred": one_}), (4, acquire("github")), (5, {"op": "refreshCredential", "cred": two}))
        try:
            b.s.run()
        except Crash:
            b.s.run()
        said = [(m.key, m.out) for m in b.me.read(P.Reply, alice)]
        assert sorted(k for k, _ in said if k >= 3) == [3, 4, 5], said
        out = dict(said)
        assert out[3] == P.ok({"revoked": 1, "outside": 0}) and out[4]["ok"]["resource"] == "github"
        assert out[5]["ok"]["resource"] == "mcp" and credentials.resolve(one_, "mcp", cfg) is None
        if crash_after is None:
            assert [x for x in steps(b.s)[before:] if x != "SERVE"] == ["REVOKE", "ISSUE", "REFRESH"]
            done = [len([k for k in P.state_of(h["executors"]["it"]["data"])[1]["record"] if k["st"] == "done"])
                    for h in b.s.history[first:] if "it" in h["executors"]]
            assert all(b_ - a_ <= 1 for a_, b_ in zip(done, done[1:]))          # one call per commit
        return len(b.s.journal) - start
    try:
        total = scenario(0, None)
        for at in range(1, total + 1):
            scenario(at, at)
    finally:
        runtime.configure({})


def test_ending_skips_an_end_closed_with_its_other_end_just_before(cfg, monkeypatch):
    """``ENDING`` closes a channel whose two ends it holds; iterating the view it saw before, it must not then give back
    the end it has just closed with it (``endpoint_not_owned``). Channels given back that the upkeep left open (as when
    a field still names them) reach ``ENDING``."""
    b = auth(operator=True)
    alice, bob = session(b), session(b, "bob", 2)
    monkeypatch.setattr(Auth, "close_returned", lambda self, ctx: None)
    for e in (alice, bob, "b"):
        b.give_back(e)
    stop(b)
    assert gone(b)
