"""The packages' local backends keep their own boundaries (SEL11, SEL15, SEL2): storage never
follows a link out of a scope; an MCP server never gets the Worker's environment; the policy denies
by default everywhere."""

import json
import os
import sys

import pytest
from entelia_mcp.client import StdioClient
from entelia_session.gateway import Gateway
from entelia_std.authz import LocalPolicy
from entelia_workspace.backend import OutOfScope
from entelia_workspace.storage import LocalStorage


def test_storage_never_follows_a_link_out_of_the_scope(tmp_path):
    (tmp_path / "users" / "alice").mkdir(parents=True)
    (tmp_path / "users" / "bob").mkdir(parents=True)
    (tmp_path / "users" / "bob" / "secret.txt").write_text("bob's")
    os.symlink(tmp_path / "users" / "bob" / "secret.txt", tmp_path / "users" / "alice" / "link.txt")
    os.symlink(tmp_path / "users" / "bob", tmp_path / "users" / "alice" / "bobdir")
    s, alice = LocalStorage({"storage": {"u": str(tmp_path)}}), "/users/alice"
    for op in (lambda: s.read("u", alice, "/users/alice/link.txt"),
               lambda: s.list("u", alice, "/users/alice/bobdir"),
               lambda: s.write("u", alice, "/users/alice/bobdir/new.txt", "x"),
               lambda: s.delete("u", alice, "/users/alice/bobdir/secret.txt")):
        with pytest.raises(OutOfScope):
            op()
    assert (tmp_path / "users" / "bob" / "secret.txt").read_text() == "bob's" and not (tmp_path / "users" / "bob" / "new.txt").exists()
    s.write("u", alice, "/users/alice/notes/a.txt", "ok")
    assert s.read("u", alice, "/users/alice/notes/a.txt") == "ok"
    assert s.stat("u", alice, "/users/alice/notes") == {"kind": "dir"}
    assert s.stat("u", alice, "/users/alice/notes/a.txt") == {"kind": "file", "size": 2}
    assert s.delete("u", alice, "/users/alice/notes/a.txt") and s.stat("u", alice, "/users/alice/notes/a.txt") is None


def test_an_mcp_server_gets_a_minimal_environment(tmp_path, monkeypatch):
    server = tmp_path / "env_server.py"
    server.write_text('''import json, os, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" in m:
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": dict(os.environ)}), flush=True)
''')
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-worker-secret")
    c = StdioClient({"mcp_servers": {"s": {"command": [sys.executable, str(server)], "env": {"OWN": "1"}}}})
    [r] = c.session("s", [{"method": "tools/list"}], "the-token")
    env = r["result"]
    assert "ANTHROPIC_API_KEY" not in env and env["OWN"] == "1" and env["MCP_TOKEN"] == "the-token"
    assert c.session("unknown", [{"method": "tools/list"}], None)[0]["error"]


def test_the_policy_denies_by_default(tmp_path):
    assert not LocalPolicy({}).allow("alice", "session:task")
    assert LocalPolicy({"policy": {"allow": {"alice": ["session:task"]}}}).allow("alice", "session:task")
    (tmp_path / "key").write_text("k")
    (tmp_path / "users.json").write_text(json.dumps({}))
    gw = Gateway({"engine": "http://127.0.0.1:9", "alias_dir": str(tmp_path), "assertion_key_file": str(tmp_path / "key"),
                  "users_file": str(tmp_path / "users.json")})
    assert not gw.allowed("alice", "task")  # no policy configured: denied, as for the executors
