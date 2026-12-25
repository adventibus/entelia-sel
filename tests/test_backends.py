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
from fixtures.files import unversioned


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
    assert unversioned(s.stat("u", alice, "/users/alice/notes/a.txt")) == {"kind": "file", "size": 2}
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


def test_storage_confinement_holds_while_a_directory_is_swapped_for_a_link(tmp_path):
    """TOCTOU (review 2026-12-14, P1): while another process keeps replacing a directory of the
    scope with a link to another user's files, no operation ever reaches them: components are
    opened by descriptor with O_NOFOLLOW, so there is no check separate from the use."""
    import threading
    (tmp_path / "users" / "alice" / "d").mkdir(parents=True)
    (tmp_path / "users" / "alice" / "d" / "f.txt").write_text("alice's")
    (tmp_path / "users" / "bob").mkdir(parents=True)
    (tmp_path / "users" / "bob" / "f.txt").write_text("bob's")
    s, alice, stop = LocalStorage({"storage": {"u": str(tmp_path)}}), "/users/alice", threading.Event()
    real, side, bob = tmp_path / "users" / "alice" / "d", tmp_path / "users" / "alice" / "d.real", tmp_path / "users" / "bob"

    swaps = [0]

    def swap():
        while not stop.is_set():
            try:  # the storage may make d itself while it is away: then this round fails
                os.rename(real, side)
                os.symlink(bob, real)
                swaps[0] += 1
                os.unlink(real)
                os.rename(side, real)
            except OSError:
                if not real.exists() and side.exists():
                    os.rename(side, real)
                elif side.exists():
                    import shutil
                    shutil.rmtree(side)
    t = threading.Thread(target=swap)
    t.start()
    seen, writes = set(), 0
    try:
        for i in range(3000):
            try:
                seen.add(s.read("u", alice, "/users/alice/d/f.txt"))
                s.write("u", alice, f"/users/alice/d/w{i % 5}.txt", "alice wrote")
                writes += 1
            except (OutOfScope, FileNotFoundError, FileExistsError):
                pass
    finally:
        stop.set()
        t.join()
    assert "bob's" not in seen  # never another user's file, through any swap
    assert sorted(p.name for p in bob.iterdir()) == ["f.txt"] and (bob / "f.txt").read_text() == "bob's"
    assert writes > 0 and swaps[0] > 200, (writes, swaps)


def test_storage_follows_no_link_even_inside_the_scope(tmp_path):
    (tmp_path / "users" / "alice").mkdir(parents=True)
    (tmp_path / "users" / "alice" / "a.txt").write_text("a")
    os.symlink(tmp_path / "users" / "alice" / "a.txt", tmp_path / "users" / "alice" / "alias.txt")
    s = LocalStorage({"storage": {"u": str(tmp_path)}})
    for op in (lambda: s.read("u", "/users/alice", "/users/alice/alias.txt"),
               lambda: s.stat("u", "/users/alice", "/users/alice/alias.txt"),
               lambda: s.write("u", "/users/alice", "/users/alice/alias.txt", "x"),
               lambda: s.delete("u", "/users/alice", "/users/alice/alias.txt")):
        with pytest.raises(OutOfScope):
            op()
    assert (tmp_path / "users" / "alice" / "a.txt").read_text() == "a"


@pytest.mark.parametrize("backend", ["filesystem", "s3"])
def test_a_workspace_keeps_any_bytes_and_answers_them_as_base64(backend, tmp_path, request):
    """Binary files (a PDF, an image) through the Workspace: ``write``/``read`` with ``encoding:
    base64``; a text read of a file that is not UTF-8 is not_found, never mangled text; an exclusive
    create of the same bytes is a retry."""
    import base64

    from entelia_workspace import Workspace
    if backend == "s3":
        from fixtures.minio import s3_storage
        store = s3_storage(request.getfixturevalue("minio")["url"], root="bytes")
    else:
        (tmp_path / "u" / "users" / "alice").mkdir(parents=True)
        store = LocalStorage({"storage": {"users": str(tmp_path / "u")}})
    data = bytes(range(256)) * 4
    b64 = base64.b64encode(data).decode()
    op = lambda req: Workspace.operate(store, "users", "/users/alice", "rw", req["path"], req)  # noqa: E731
    assert "ok" in op({"op": "write", "path": "/users/alice/x.bin", "encoding": "base64", "data": b64})
    assert unversioned(op({"op": "read", "path": "/users/alice/x.bin", "encoding": "base64"})) == {"ok": {"data": b64}}
    assert op({"op": "read", "path": "/users/alice/x.bin"}) == {"refused": "not_text"}
    assert op({"op": "write", "path": "/users/alice/y.bin", "encoding": "base64", "data": "%%%"}) == \
        {"refused": {"why": "bad_request", "field": "data"}}
    created = {"op": "write", "path": "/users/alice/z.bin", "encoding": "base64", "data": b64, "exclusive": True}
    assert "ok" in op(created) and "ok" in op(created)  # a retry of the same bytes
    assert op({**created, "data": base64.b64encode(b"other").decode()}) == {"refused": "exists"}
    assert store.read_bytes("users", "/users/alice", "/users/alice/z.bin") == data
