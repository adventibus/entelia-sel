"""Scoped credential references (production.md C5): issuer, resource, principal, scope and
expiry recorded with each; an expired or foreign reference never resolves; the vault's files are
owner-only."""

import json
import os
import time

from entelia_std.credentials import LocalVault


def test_a_reference_is_scoped_and_expires(tmp_path):
    (tmp_path / "secrets.json").write_text(json.dumps({"mcp": "s3cret", "other": "x"}))
    v = LocalVault({"vault_dir": str(tmp_path / "vault"), "resource_secrets_file": str(tmp_path / "secrets.json"),
                    "credential_ttl_s": 1})
    iota = v.issue("mcp", "alice")
    grant = json.loads((tmp_path / "vault" / iota).read_text())
    assert {k: grant[k] for k in ("issuer", "resource", "principal", "scope")} == \
        {"issuer": "entelia-auth", "resource": "mcp", "principal": "alice", "scope": "use"}
    assert grant["expires_at"] - grant["issued_at"] == 1
    assert os.stat(tmp_path / "vault" / iota).st_mode & 0o077 == 0
    assert v.resolve(iota, "mcp") == "s3cret"
    assert v.resolve(iota, "other") is None  # one resource only
    assert v.resolve("cred-../../secrets.json", "mcp") is None
    time.sleep(1.1)
    assert v.resolve(iota, "mcp") is None  # expired
