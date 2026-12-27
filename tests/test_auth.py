"""Auth against docs/spec/executors/auth.md: implementation tests of Part II (each handler row A1–A14, ``serve``,
``stopping``, recovery at each commit, the store of §II.6) and protocol tests of Part I, with a real file store
(``LocalVault``) and the effect ledger, in one process without a server."""

from __future__ import annotations

import json
import time

import entelia_auth
import pytest
from entelia.testing.system import Crash
from entelia_auth import ADMINS, MADE, Auth, AuthState, Bound, Grant
from entelia_auth.store import AuthStore, Fenced, Unknown
from entelia_std import credentials, effects, effects_admin, oauth, runtime, timing
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from inprocess import Bench, steps, taken_within_a_tick

SECRETS = {"mcp": "s3cret-mcp", "github": "s3cret-gh"}
POLICY = {"alice": ["credential:mcp", "credential:github:repo:read", "credential:notion"], "bob": ["credential:mcp"]}
FLOW = "https://as.example/authorize?state="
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


def auth(**kw) -> Bench:
    return Bench(Auth, lambda own: AuthState(admins=[own.a], **kw))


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
    assert "session" not in d["ops"] and {"acquireCredential", "refreshCredential", "derive"} <= set(d["ops"])
    top = one(b, alice, 2, {"op": "describe"})["ok"]
    assert {s["resource"] for s in top["scopes"]} == {"github", "notion"}
    admin = one(b, "a", 2, {"op": "describe"})["ok"]
    assert (admin["admin"], admin["bound"], admin["scopes"]) == (True, False, []) and "revoke" not in admin["effects"]["repeat_safe"]
    assert set(admin["ops"]) == {"session", "revoke", "grantAdmin"}
    plain = one(b, "b", 1, {"op": "describe"})["ok"]
    assert (plain["bound"], plain["admin"], plain["scopes"], plain["ops"]) == (False, False, [], {})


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


def test_reconcile_of_a_call_that_wrote_nothing_fences_it(cfg, monkeypatch):
    b = auth()
    alice = session(b)
    monkeypatch.setattr(AuthStore, "issue", lambda self, *a, **k: (_ for _ in ()).throw(Unknown("sent nothing, said nothing")))
    cid = P.uncertain_call(one(b, alice, 1, acquire()))
    assert one(b, alice, 2, {"op": "reconcile", "call_id": cid}) == P.ok({"disposition": "not_happened"})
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
    b = auth()
    alice = session(b)
    c1 = unsure_issue(b, alice, 1, monkeypatch)
    cred = one(b, alice, 2, acquire("notion"))["ok"]["cred"]
    c2 = unsure_refresh(b, alice, 3, cred, monkeypatch)
    stop(b)
    assert not gone(b) and b.state.stopping
    made = next(x["executors"]["it"] for x in b.s.history if "it" in x["executors"]
                and (s := P.state_of(x["executors"]["it"]["data"])) and s[1].get("ending_check"))
    assert P.state_of(made["data"])[1]["ending_check"] == {"todo": [c1, c2], "tries": 0, "operator": []}   # committed before any lookup
    r1 = ledger().row(c1)["resolution"]
    assert (r1["disposition"], r1["basis"]) == ("happened", "reconciled") and ledger().row(c2)["resolution"] is None
    assert b.state.ending_check.operator == [c2] and b.state.ending_check.todo == []
    listed = one(b, "a", 10, {"op": "unsettled"})["ok"]["calls"]
    assert [c["call_id"] for c in listed] == [c2]
    assert not gone(b)                                                         # never ends with one left
    said = {"resolution_id": "op-1", "disposition": "happened", "by": "operator", "note": "checked at the server"}
    assert one(b, "a", 11, {"op": "record_resolution", "call_id": c2, "resolution": said}) == P.ok({"recorded": "op-1"})
    assert gone(b) and ledger().row(c2)["resolution"]["resolution_id"] == "op-1"


def test_an_unavailable_store_is_tried_five_rounds_with_four_waits_and_never_read_as_none(cfg, monkeypatch):
    b = auth()
    alice = session(b)
    c1, c2 = unsure_issue(b, alice, 1, monkeypatch), unsure_issue(b, alice, 2, monkeypatch)
    asked, at, waits = [], [], []
    base = 1_000_000
    monkeypatch.setattr(timing, "clock", lambda: base + b.s.time)     # the Worker's clock: the system's time

    def down(self, call_id):
        asked.append(call_id)
        at.append(timing.clock())
        raise credentials.StoreUnavailable("down")
    monkeypatch.setattr(AuthStore, "lookup", down)
    stop(b)
    assert taken_within_a_tick(b, "a", (30, {"op": "describe"}), entelia_auth.TICK_MS)     # served within a tick, not at ``next``
    while b.state.ending_check.todo:        # each wait committed (``next``); it rests a tick at most (README §8a)
        check = b.state.ending_check
        waits.append(check.next - at[-1])
        assert 0 < b.s.executors["it"].not_before - b.s.time <= entelia_auth.TICK_MS
        b.s.time = check.next - base        # nothing else arrives: woken by its own time
        b.s.run()
    assert waits == [30_000, 60_000, 120_000, 240_000] and asked == [c1, c2] * 5
    assert b.state.ending_check.operator == [c1, c2] and b.state.ending_check.tries == 5
    assert ledger().row(c1)["resolution"] is None and ledger().row(c2)["resolution"] is None
    assert not gone(b)
    for k, c in ((20, c1), (21, c2)):
        said = {"resolution_id": f"op-{k}", "disposition": "happened", "by": "operator"}
        assert one(b, "a", k, {"op": "record_resolution", "call_id": c, "resolution": said}) == P.ok({"recorded": f"op-{k}"})
    assert gone(b)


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
    """auth.md Part II: SERVE → END_CHECK (commits what to look up) → END_LOOKUP (asks the store) → END_OPERATOR (waits
    for a decision) → ENDING → ENDED; each of the first two hands back to SERVE, which picks the next."""
    b = auth()
    alice = session(b)
    cid = unsure_issue(b, alice, 1, monkeypatch)
    monkeypatch.setattr(AuthStore, "lookup", lambda self, c: "unknown")
    stop(b)
    seen = steps(b.s)
    ending = seen[seen.index("END_CHECK"):]
    assert [x for x in ending if x != "SERVE"] == ["END_CHECK", "END_LOOKUP", "END_OPERATOR"] and not gone(b)
    assert ending == ["END_CHECK", "SERVE", "END_LOOKUP", "SERVE", "END_OPERATOR"]     # each hands back to SERVE
    said = {"resolution_id": "op-1", "disposition": "happened", "by": "operator"}
    assert one(b, "a", 2, {"op": "record_resolution", "call_id": cid, "resolution": said}) == P.ok({"recorded": "op-1"})
    after = steps(b.s)[len(seen):]
    assert after[0] == "SERVE" and after[-2:] == ["ENDING", "ENDED"] and gone(b)
