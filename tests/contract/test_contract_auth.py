"""Auth, Part I (docs/spec/executors/auth.md; tool.md for settlement), from outside only.

Roles (contract_impls): ``admin`` an admin end; ``alice`` a bound end of principal ``alice`` (policy: credentials for
``mcp``, nothing else); ``operator`` the operator end.
"""

from __future__ import annotations

import os
import re
import stat
import time

import pytest

import contract_impls
from contract_forms import call_id, kind, ok, reason, refused, sizes
from contract_harness import until

IMPLS = contract_impls.of("auth")
CRED = re.compile(r"^cred-[0-9a-f]{24}$")


@pytest.fixture(params=IMPLS, ids=repr)
def auth(request, system):
    return system(request.param)


def check_credential(c: dict, resource: str = "mcp") -> None:
    assert set(c) == {"cred", "resource", "scope", "expires_at"}, c
    assert CRED.match(c["cred"]) and c["resource"] == resource and isinstance(c["scope"], str)
    assert isinstance(c["expires_at"], int) and c["expires_at"] > time.time() * 1000


# ---- §4 ok shapes ----------------------------------------------------------------------------------------------


def test_describe_timed_is_exactly_the_committed_settings(auth):
    """§4: `timed` lists exactly the timed settings Auth commits: its two and the shared `adopt_ms` (GAPS.md G4)."""
    d = ok(auth.ask(auth.end("alice"), {"op": "describe"}))
    assert set(d["timed"]) == {"end_retry_ms", "operator_recheck_ms", "adopt_ms"}
    assert d["timed"]["end_retry_ms"] is None and d["timed"]["operator_recheck_ms"] is None
    assert d["timed"]["adopt_ms"] is None or isinstance(d["timed"]["adopt_ms"], int)


def test_describe_by_end(auth):
    d = ok(auth.ask(auth.end("alice"), {"op": "describe"}))
    assert {"bound", "principal", "grants", "admin", "operator", "credential_ttl_s", "scopes", "revokes_outside",
            "effects", "timed", "ops"} <= set(d), sorted(d)
    assert d["bound"] is True and d["principal"] == "alice" and d["admin"] is False and d["operator"] is False
    assert [s["resource"] for s in d["scopes"]] == ["mcp"] and all("default" in s for s in d["scopes"])
    e = d["effects"]
    assert e["class"] == "nonrepeatable" and e["reconcile"] is True and e["fences"] == [] and e["supersedable"] == []
    assert {"session", "derive", "grantAdmin", "resolve"} <= set(e["effect_free"])
    assert {"end_retry_ms", "operator_recheck_ms"} <= set(d["timed"])
    sizes(d)                                                               # tool.md §4.3 (C8)
    a = ok(auth.ask(auth.end("admin"), {"op": "describe"}))
    assert a["admin"] is True and a["bound"] is False and a["scopes"] == []
    o = ok(auth.ask(auth.end("operator"), {"op": "describe"}))
    assert o["operator"] is True and o["scopes"] == []
    p = ok(auth.ask(auth.dup(auth.end("alice")), {"op": "describe"}))              # a plain end: describe only
    assert p["bound"] is False and p["principal"] is None and p["scopes"] == []


def test_acquire_refresh_revoke(auth):
    alice = auth.end("alice")
    c = ok(auth.ask(alice, {"op": "acquireCredential", "resource": "mcp"}))
    check_credential(c)
    default = next(s["default"] for s in ok(auth.ask(alice, {"op": "describe"}))["scopes"] if s["resource"] == "mcp")
    assert c["scope"] == default                                                   # scope absent: the default
    r = ok(auth.ask(alice, {"op": "refreshCredential", "cred": c["cred"]}))
    check_credential(r)
    assert r["cred"] != c["cred"] and (r["resource"], r["scope"]) == (c["resource"], c["scope"])   # the same triple
    assert ok(auth.ask(alice, {"op": "revoke", "cred": r["cred"]})) == {"revoked": 1, "outside": 0}
    assert reason(auth.ask(alice, {"op": "refreshCredential", "cred": r["cred"]})) == "revoked"
    assert reason(auth.ask(alice, {"op": "refreshCredential", "cred": "cred-" + "0" * 24})) == "unknown_credential"
    assert reason(auth.ask(alice, {"op": "revoke", "cred": "cred-" + "0" * 24})) == "unknown_credential"
    whole = ok(auth.ask(auth.end("admin"), {"op": "revoke", "principal": "alice"}))
    assert set(whole) == {"revoked", "outside"} and whole["revoked"] >= 1 and whole["outside"] == 0


def test_outside_revoke_only_where_the_store_can(auth):
    alice = auth.end("alice")
    c = ok(auth.ask(alice, {"op": "acquireCredential", "resource": "mcp"}))
    can = ok(auth.ask(alice, {"op": "describe"}))["revokes_outside"]
    out = auth.ask(alice, {"op": "revoke", "cred": c["cred"], "outside": True})
    if can:
        assert ok(out)["revoked"] == 1
    else:
        assert reason(out) == "outside_unsupported"
        ok(auth.ask(alice, {"op": "refreshCredential", "cred": c["cred"]}))        # nothing revoked


# ---- §5 refusals -------------------------------------------------------------------------------------------------


def test_acquire_refusals(auth):
    alice = auth.end("alice")
    assert reason(auth.ask(alice, {"op": "acquireCredential", "resource": "other"})) == "not_allowed"
    assert reason(auth.ask(alice, {"op": "acquireCredential", "resource": "mcp", "scope": "everything"})) \
        in ("scope_unsupported", "not_allowed")
    assert reason(auth.ask(alice, {"op": "acquireCredential"})) == "bad_request"
    assert reason(auth.ask(alice, {"op": "resolveAuthorization", "pending": "p-none"})) == "unknown_pending"
    assert reason(auth.ask(alice, {"op": "fly"})) == "unknown_op"


def test_store_unavailable_hands_nothing_out(auth):
    alice = auth.end("alice")
    ok(auth.ask(alice, {"op": "acquireCredential", "resource": "mcp"}))
    vault = auth.dir / "vault"
    if not vault.is_dir():
        pytest.skip("the implementation keeps no store at the configured vault_dir")
    mode = vault.stat().st_mode
    os.chmod(vault, stat.S_IRUSR | stat.S_IXUSR)
    try:
        out = auth.ask(alice, {"op": "acquireCredential", "resource": "mcp"}, timeout=90)
    finally:
        os.chmod(vault, mode)
    if kind(out) == "uncertain":                                                   # something may have been written
        cid = call_id(out)
        assert ok(auth.ask(alice, {"op": "reconcile", "call_id": cid}))["disposition"] in ("happened", "not_happened")
    else:
        assert reason(out) == "store_unavailable", out


# ---- §3 authority ------------------------------------------------------------------------------------------------


def test_end_kinds(auth):
    admin, alice, op = auth.end("admin"), auth.end("alice"), auth.end("operator")
    plain = auth.dup(alice)
    assert reason(auth.ask(plain, {"op": "acquireCredential", "resource": "mcp"})) == "unbound"
    assert reason(auth.ask(auth.dup(admin), {"op": "session", "principal": "bob"})) in ("unbound", "not_permitted")
    assert reason(auth.ask(alice, {"op": "session", "principal": "bob"})) == "not_permitted"
    assert reason(auth.ask(alice, {"op": "grantAdmin"})) == "not_permitted"
    assert reason(auth.ask(admin, {"op": "acquireCredential", "resource": "mcp"})) == "not_permitted"
    for req in ({"op": "acquireCredential", "resource": "mcp"}, {"op": "session", "principal": "x"},
                {"op": "grantAdmin"}, {"op": "revoke", "principal": "alice"}):
        assert reason(auth.ask(op, req)) == "not_permitted", req                  # settlement only
    assert reason(auth.ask(alice, {"op": "resolve", "call_id": "c-1"})) == "not_permitted"


def test_session_and_derive_narrow(auth):
    admin, alice = auth.end("admin"), auth.end("alice")
    bob = ok(auth.ask(admin, {"op": "session", "principal": "bob"}))["ep"]
    d = ok(auth.ask(bob, {"op": "describe"}))
    assert d["principal"] == "bob" and d["grants"] is None
    assert reason(auth.ask(bob, {"op": "acquireCredential", "resource": "mcp"})) == "not_allowed"   # policy
    assert reason(auth.ask(admin, {"op": "session", "principal": ""})) == "bad_request"
    narrower = ok(auth.ask(alice, {"op": "derive", "grants": [{"resource": "mcp", "scopes": None}]}))["ep"]
    nd = ok(auth.ask(narrower, {"op": "describe"}))
    assert nd["principal"] == "alice" and nd["grants"] == [{"resource": "mcp", "scopes": None}]
    check_credential(ok(auth.ask(narrower, {"op": "acquireCredential", "resource": "mcp"})))
    empty = ok(auth.ask(narrower, {"op": "derive", "grants": [{"resource": "other", "scopes": None}]}))["ep"]
    assert ok(auth.ask(empty, {"op": "describe"}))["grants"] == []                 # asked ∩ caller's: never wider
    assert reason(auth.ask(empty, {"op": "acquireCredential", "resource": "mcp"})) == "not_allowed"
    assert reason(auth.ask(auth.dup(narrower), {"op": "acquireCredential", "resource": "mcp"})) == "unbound"
    second = ok(auth.ask(admin, {"op": "grantAdmin"}))["ep"]
    assert ok(auth.ask(second, {"op": "describe"}))["admin"] is True


def test_operator_end(auth):
    op = auth.end("operator")
    assert ok(auth.ask(op, {"op": "unsettled"}))["calls"] == []
    assert reason(auth.ask(op, {"op": "resolve", "call_id": "c-none"})) == "unknown_call"
    assert reason(auth.ask(op, {"op": "check_effect", "call_id": "c-none", "disposition": "happened"})) == "unknown_call"


# ---- §7 repeats ----------------------------------------------------------------------------------------------------


def test_repeat_and_conflict(auth):
    alice, admin = auth.end("alice"), auth.end("admin")
    first = auth.ask(alice, {"op": "acquireCredential", "resource": "mcp"}, key=2)
    auth.call(alice, {"op": "acquireCredential", "resource": "mcp"}, key=2)
    assert auth.answer(alice, 2, nth=2) == first                                     # the same reference
    assert reason(auth.ask(alice, {"op": "acquireCredential", "resource": "other"}, key=2, nth=3)) == "conflict"
    s1 = auth.ask(admin, {"op": "session", "principal": "carol"}, key=3)
    auth.call(admin, {"op": "session", "principal": "carol"}, key=3)
    assert auth.answer(admin, 3, nth=2) == s1                                         # the same end


# ---- §8 lifecycle --------------------------------------------------------------------------------------------------


def test_stop_through_an_admin_end(auth):
    alice = auth.end("alice")
    first = auth.ask(alice, {"op": "acquireCredential", "resource": "mcp"}, key=8)
    auth.send(auth.end("admin"), {"p": "stop"})
    out = auth.answered_or_returned(alice, auth.call(alice, {"op": "acquireCredential", "resource": "mcp"}))
    assert out is None or refused(out, "ending"), out
    auth.call(alice, {"op": "acquireCredential", "resource": "mcp"}, key=8)          # a repeat: never `ending`
    until(lambda: len(auth.replies(alice, 8)) > 1 or auth.returned(alice, 8), 60, "the repeat answered or returned")
    again = auth.replies(alice, 8)
    assert len(again) == 1 or again[1]["out"] == first
    auth.wait_gone("auth")
