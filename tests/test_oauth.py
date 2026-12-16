"""OAuth for MCP resources (mcp-oauth.md, approved 2026-12-14), against a running authorization
server (tests/mcp_http_server.py --oauth): PKCE flow, the callback's one-use state, refresh on
expiry, revocation leading to a new authorization, one principal's token never another's, and
dynamic registration only when opted in."""

from __future__ import annotations

import json
import time
import urllib.parse

import httpx
import pytest
from entelia_std import credentials, oauth, runtime
from fixtures.openbao import openbao  # noqa: F401
from test_mcp_http import start

pytest.importorskip("mcp.server.mcpserver", reason="the MCP SDK runs the test server")


@pytest.fixture(params=["files", "bao"])
def setup(tmp_path, request):
    bao = request.getfixturevalue("openbao") if request.param == "bao" else None  # may skip: before the server starts
    proc, url, secrets = start(tmp_path, "--oauth", "--expires", "2")
    try:
        store: dict = {"vault_dir": str(tmp_path / "vault"), "resource_secrets_file": str(secrets)}
        if bao is not None:  # every OAuth entry (pending, tokens, clients) in OpenBao, none in a file
            store = {"backends": {"credentials": "entelia_std.credentials:BaoVault"}, "bao": bao.config()}
        cfg = {**store,
               "oauth": {"mcp": {"resource_url": url, "client_id": "entelia-test",
                                 "redirect_uri": "http://127.0.0.1:9/v1/oauth/callback"}}}
        yield cfg, url, proc
    finally:
        proc.kill()
        proc.wait()
    if request.param == "bao":
        assert not (tmp_path / "vault").exists()


def consent(cfg, auth_url):
    """The user's browser: the authorization server redirects with a code; the gateway completes."""
    r = httpx.get(auth_url, follow_redirects=False, timeout=10)
    assert r.status_code == 302
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(r.headers["location"]).query))
    return oauth.complete(cfg, q["state"], q["code"]), q


def test_the_flow_refresh_revocation_and_isolation(setup):
    cfg, url, _ = setup
    runtime.configure(cfg)
    try:
        with pytest.raises(oauth.AuthorizationRequired) as needed:
            credentials.issue("mcp", "alice")
        assert "code_challenge_method=S256" in needed.value.url and "resource=" in needed.value.url
        principal, q = consent(cfg, needed.value.url)
        assert principal == "alice"
        with pytest.raises(oauth.OAuthError):  # the state is one use
            oauth.complete(cfg, q["state"], q["code"])
        iota = credentials.issue("mcp", "alice")
        first = credentials.resolve(iota, "mcp")
        assert first
        # the token works on the server; after expiry it is refreshed, without a new consent
        call = lambda tok: httpx.post(url, timeout=10, headers={"Authorization": f"Bearer {tok}", "Accept": "application/json, text/event-stream"},  # noqa: E731
                                      json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "word_stats", "arguments": {"text": "a"}}})
        assert call(first).status_code != 401
        time.sleep(2.5)
        assert call(first).status_code == 401  # expired at the server
        second = credentials.resolve(iota, "mcp")
        assert second and second != first and call(second).status_code != 401
        # another principal never gets alice's token, even holding a reference for the resource
        with pytest.raises(oauth.AuthorizationRequired):
            credentials.issue("mcp", "bob")
        # revoked at the server: the refresh fails, the token is forgotten, consent is asked again
        httpx.post(url.rsplit("/mcp", 1)[0] + "/admin/revoke", timeout=10)
        time.sleep(2.5)
        assert credentials.resolve(iota, "mcp") is None
        with pytest.raises(oauth.AuthorizationRequired):
            credentials.issue("mcp", "alice")
    finally:
        runtime.configure({})


def test_dynamic_registration_only_when_opted_in(setup):
    cfg, url, _ = setup
    conf = {k: v for k, v in cfg["oauth"]["mcp"].items() if k != "client_id"}
    with pytest.raises(oauth.OAuthError, match="opt-in"):
        oauth.begin({**cfg, "oauth": {"mcp": conf}}, "mcp", "alice")
    opted = {**cfg, "oauth": {"mcp": {**conf, "register": True}}}
    auth_url = oauth.begin(opted, "mcp", "alice")
    client = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(auth_url).query))["client_id"]
    assert client.startswith("dyn-")
    assert consent(opted, auth_url)[0] == "alice" and oauth.token(opted, "mcp", "alice")


def test_a_stale_or_forged_callback_is_refused(setup):
    cfg, _, _ = setup
    with pytest.raises(oauth.OAuthError):
        oauth.complete(cfg, "never-issued-state", "code")
    with pytest.raises(oauth.OAuthError):
        oauth.complete(cfg, "../../etc/passwd", "code")


def test_a_refresh_that_fails_for_a_while_keeps_the_tokens_and_a_lost_race_takes_the_winners(monkeypatch):
    """F.3 audit: a token endpoint that does not answer, or answers 429/5xx, is
    ``StoreUnavailable`` (refused before anything is sent, asked again) and the tokens are kept; a
    refusal after another Worker's refresh rotated the refresh token returns that Worker's token;
    a refusal of the token the store still holds deletes it (a new authorization)."""
    from types import SimpleNamespace
    store: dict = {}
    fake = SimpleNamespace(kept_get=lambda kind, n: store.get(n), kept_delete=lambda kind, n: store.pop(n, None))
    monkeypatch.setattr(oauth, "_store", lambda cfg: fake)
    monkeypatch.setattr(oauth, "_client", lambda *a: ("cid", None))
    cfg = {"oauth": {"mcp": {"resource_url": "https://r", "redirect_uri": "https://g/cb", "client_id": "cid"}}}
    name = oauth._name("alice", "mcp")
    old = {"access_token": "a1", "refresh_token": "r1", "expires_at": 0, "token_endpoint": "https://t"}
    answers = []

    def post(url, **kw):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        if callable(a):
            return a()
        return SimpleNamespace(status_code=a)
    monkeypatch.setattr(oauth.httpx, "post", post)
    store[name] = dict(old)
    answers[:] = [httpx.ConnectError("down"), 503, 429]
    for _ in range(3):
        with pytest.raises(credentials.StoreUnavailable):
            oauth.token(cfg, "mcp", "alice")
        assert store[name] == old  # kept
    winner = {**old, "access_token": "a2", "refresh_token": "r2", "expires_at": time.time() + 60}

    def lost_race():
        store[name] = winner  # the other Worker's refresh landed first
        return SimpleNamespace(status_code=400)
    answers[:] = [lost_race]
    assert oauth.token(cfg, "mcp", "alice") == "a2" and store[name] == winner
    store[name] = dict(old)
    answers[:] = [400]
    assert oauth.token(cfg, "mcp", "alice") is None and name not in store
