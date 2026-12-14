"""The gateway's OpenID Connect identity provider (production.md C5), against a real issuer (Dex):
a valid ID token names its principal; another audience, another issuer, a forged or unsigned
token, an expired one, an unverified email are refused; in a deployment, users sign in with ID
tokens and see only what is theirs."""

from __future__ import annotations

import base64
import json
import time

import jwt
import pytest
from entelia_session.oidc import Oidc
from fixtures.dex import CLIENT, start

from deployment import until


@pytest.fixture
def issuer(tmp_path):
    proc, dex = start(tmp_path, id_token_ttl="2s")
    yield dex
    proc.kill()
    proc.wait()


def test_the_verifier_admits_only_the_issuers_tokens_for_the_gateway(issuer, tmp_path):
    v = Oidc({"issuer": issuer.issuer, "audience": CLIENT, "principal_claim": "preferred_username", "leeway_s": 0})
    alice = issuer.token("alice")
    assert v.principal(alice) == "alice"
    assert v.principal(issuer.token("bob")) == "bob"
    assert v.principal(issuer.token("alice", "another-app", "another-secret")) is None  # another audience
    head, body, sig = alice.split(".")
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    forged = base64.urlsafe_b64encode(json.dumps({**claims, "preferred_username": "bob"}).encode()).rstrip(b"=").decode()
    assert v.principal(f"{head}.{forged}.{sig}") is None  # the signature does not cover it
    unsigned = jwt.encode({**claims, "preferred_username": "bob"}, None, algorithm="none",
                          headers={"kid": jwt.get_unverified_header(alice)["kid"]})
    assert v.principal(unsigned) is None
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    proc, other = start(other_dir)
    try:  # the same client id at another issuer
        assert v.principal(other.token("alice")) is None
    finally:
        proc.kill()
        proc.wait()
    assert Oidc({"issuer": issuer.issuer, "audience": CLIENT, "principal_claim": "email"}).principal(alice) \
        == "alice@example.com"  # Dex marks its static users' emails verified
    time.sleep(2.5)
    assert v.principal(alice) is None  # expired


@pytest.mark.identity("oidc")
def test_users_sign_in_with_id_tokens_and_see_only_their_own(deployment):
    d = deployment
    alice, bob = d.dex.token("alice"), d.dex.token("bob")
    assert d.call("POST", "/v1/sessions", "tok-alice")[0] == 401  # the users file is not consulted
    sid = d.session(alice)
    d.call("POST", f"/v1/sessions/{sid}/requests", alice, {"key": "t1", "text": "summarize /users/alice/notes/plan.md"})
    prompts = until(lambda: d.call("GET", f"/v1/sessions/{sid}/prompts", alice)[1]["prompts"], what="a prompt")
    d.call("POST", f"/v1/sessions/{sid}/prompts/{prompts[0]['prompt']}", alice, {"key": "r1", "answer": "yes"})
    assert d.done(alice, sid, "r1")["result"] == {"ok": {"answer": "yes", "by": "alice"}}
    assert "words:" in d.done(alice, sid, "t1")["result"]["ok"]["text"]
    assert d.call("GET", f"/v1/sessions/{sid}", bob)[0] == 404
    assert d.call("GET", f"/v1/sessions/{sid}", d.dex.token("alice", "another-app", "another-secret"))[0] == 401
