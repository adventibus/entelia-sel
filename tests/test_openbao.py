"""OpenBao as the credential store (production.md C5), against a running server: the Worker's
secrets and the references Auth issues are kept there, never in a file of the Worker's; a reference
is written once, scoped to its resource, expires, and is revoked; the Worker's AppRole reaches only
Entelia's paths and logs in again when its token expires."""

from __future__ import annotations

import json
import time

import pytest
from entelia_std.bao import Bao, BaoError
from entelia_std.credentials import BaoVault
from fixtures.openbao import openbao  # noqa: F401


def test_references_and_secrets_live_in_openbao(openbao):  # noqa: F811
    openbao.put_secret("mcp", "s3cret")
    v = BaoVault({"bao": openbao.config(), "credential_ttl_s": 30})
    assert v.secret("mcp") == "s3cret" and v.secret("absent") is None
    with pytest.raises(KeyError):
        v.issue("absent", "alice")
    iota = v.issue("mcp", "alice")
    assert v.resolve(iota, "mcp") == "s3cret"
    assert v.resolve(iota, "other") is None  # one resource only
    assert v.resolve("cred-" + "0" * 24, "mcp") is None  # never issued
    assert v.resolve("cred-../../secrets/mcp", "mcp") is None
    with pytest.raises(BaoError):  # written once: an issued reference is never replaced
        v.bao.create("grants", iota, {"resource": "mcp", "principal": "mallory", "expires_at": 1e12})
    assert v.bao.read("grants", iota)["principal"] == "alice"
    v.revoke(iota)
    assert v.resolve(iota, "mcp") is None


def test_the_workers_approle_reaches_only_entelia_and_logs_in_again(openbao):  # noqa: F811
    openbao.put_secret("mcp", "s3cret")
    openbao.http.post("/v1/secret/data/other/thing", json={"data": {"value": "not entelia's"}}).raise_for_status()
    b = Bao(openbao.config())
    assert b.read("secrets", "mcp") == {"value": "s3cret"}
    assert b._call("GET", "/v1/secret/data/other/thing").status_code == 403
    with pytest.raises(BaoError):  # the Worker may read its secrets, never write them
        b.create("secrets", "mcp2", {"value": "x"})
    first = b.token
    time.sleep(3.5)  # the login expired
    assert b.read("secrets", "mcp") == {"value": "s3cret"} and b.token != first


def test_an_unreachable_store_is_not_a_missing_secret(openbao):  # noqa: F811
    v = BaoVault({"bao": {**openbao.config(), "addr": "http://127.0.0.1:9"}})
    with pytest.raises(BaoError):
        v.secret("mcp")


@pytest.mark.credentials("bao")
def test_a_deployment_whose_secrets_are_only_in_openbao(deployment):
    """No Worker has a secrets file: the MCP server's secret, issued as a reference by Auth and
    resolved by MCP, comes from OpenBao; the AppRole's secret id and the root token are in no
    history, state or log (the deployment's secret scan)."""
    from deployment import until
    d = deployment
    assert "resource_secrets_file" not in json.loads(d.cfg.read_text())
    alice = "tok-alice"
    sid = d.session(alice)
    d.call("POST", f"/v1/sessions/{sid}/requests", alice, {"key": "t1", "text": "summarize /users/alice/notes/plan.md"})
    prompts = until(lambda: d.call("GET", f"/v1/sessions/{sid}/prompts", alice)[1]["prompts"], what="a prompt")
    d.call("POST", f"/v1/sessions/{sid}/prompts/{prompts[0]['prompt']}", alice, {"key": "r1", "answer": "yes"})
    text = d.done(alice, sid, "t1")["result"]["ok"]["text"]
    assert "words:" in text, text
    assert len((d.dir / "mcp.log").read_text().splitlines()) == 1
