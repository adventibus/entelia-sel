"""The Workspace storage contract (production.md C2), one suite run on every backend: the local
filesystem and S3-compatible storage (a real MinIO server; set ``ENTELIA_MINIO_BIN`` to its
binary). Scope is enforced by the backend too, after normalization; a service that cannot be reached
is ``NotSent`` (nothing was sent: answered ``refused(unavailable)``), never a fallback."""

from __future__ import annotations

import pytest
from entelia_std import protocol as P
from entelia_workspace import Workspace
from entelia_workspace.backend import NotSent, OutOfScope
from entelia_workspace.storage import LocalStorage

from fixtures.files import unversioned
from fixtures.minio import free_port, minio, s3_storage  # noqa: F401


@pytest.fixture(params=["local", "s3"])
def store(request, tmp_path):
    if request.param == "local":
        (tmp_path / "users").mkdir()
        return LocalStorage({"storage": {"users": str(tmp_path / "users")}})
    m = request.getfixturevalue("minio")
    import hashlib
    return s3_storage(m["url"], root="t-" + hashlib.sha256(request.node.name.encode()).hexdigest()[:12])


A = "/u/alice"


def test_written_text_reads_back_and_is_replaced_whole(store):
    store.write("users", A, "/u/alice/notes/plan.md", "première ligne\n✓")
    assert store.read("users", A, "/u/alice/notes/plan.md") == "première ligne\n✓"
    store.write("users", A, "/u/alice/notes/plan.md", "v2")
    assert store.read("users", A, "/u/alice/notes/plan.md") == "v2"
    assert store.read("users", A, "/u/alice/notes/none.md") is None
    assert store.read("users", A, "/u/alice/notes") is None  # a directory is not text


def test_a_range_of_a_file_is_read_alone(store):
    text = "0123456789" * 10
    store.write("users", "/users/alice", "/users/alice/r.txt", text)
    part = lambda at, n, path="r.txt": store.read_range("users", "/users/alice", f"/users/alice/{path}", at, n)  # noqa: E731
    assert part(0, 5) == b"01234" and part(95, 50) == b"56789" and part(99, 1) == b"9"
    assert part(0, 5, "absent.txt") is None


def test_listing_names_the_immediate_children(store):
    for p in ("/u/alice/a/x.txt", "/u/alice/a/b/y.txt", "/u/alice/a/b/z.txt", "/u/alice/ab.txt"):
        store.write("users", A, p, "t")
    assert store.list("users", A, "/u/alice/a") == ["b", "x.txt"]
    assert store.list("users", A, "/u/alice") == ["a", "ab.txt"]
    assert store.list("users", A, "/u/alice/none") == []


def test_stat_tells_files_from_directories_and_missing(store):
    store.write("users", A, "/u/alice/d/f.txt", "12345")
    assert unversioned(store.stat("users", A, "/u/alice/d/f.txt")) == {"kind": "file", "size": 5}
    assert store.stat("users", A, "/u/alice/d") == {"kind": "dir"}
    assert store.stat("users", A, "/u/alice/nothing") is None


def test_delete_removes_a_file_only(store):
    store.write("users", A, "/u/alice/d/f.txt", "x")
    assert store.delete("users", A, "/u/alice/d") is False
    assert store.delete("users", A, "/u/alice/d/f.txt") is True
    assert store.read("users", A, "/u/alice/d/f.txt") is None
    assert store.delete("users", A, "/u/alice/d/f.txt") is False


@pytest.mark.parametrize("path", ["/u/alice/../bob/x", "/u/bob/x", "/u/alice2/x", "/etc/passwd", "relative/x",
                                  "/u/alice/\x00x"])
def test_a_path_outside_the_scope_is_refused_by_the_backend(store, path):
    store.write("users", "/u/bob", "/u/bob/x", "bob's")
    for op in (lambda: store.read("users", A, path), lambda: store.write("users", A, path, "x"),
               lambda: store.list("users", A, path), lambda: store.stat("users", A, path),
               lambda: store.delete("users", A, path)):
        with pytest.raises(OutOfScope):
            op()
    assert store.read("users", "/u/bob", "/u/bob/x") == "bob's"


def test_an_unknown_resource_is_refused(store):
    with pytest.raises(OutOfScope):
        store.read("other", A, "/u/alice/x")


def test_the_program_answers_through_the_backend(store):
    """The Workspace's operations over this backend, read-only scopes included."""
    op = lambda mode, req: Workspace.operate(store, "users", A, mode, req["path"], req)  # noqa: E731
    assert unversioned(op("rw", {"op": "write", "path": "/u/alice/t.txt", "text": "hi"})) == P.ok()
    assert unversioned(op("r", {"op": "read", "path": "/u/alice/t.txt"})) == P.ok({"text": "hi"})
    assert op("r", {"op": "write", "path": "/u/alice/t.txt", "text": "no"}) == P.refused("read_only")
    assert op("r", {"op": "list", "path": "/u/alice"}) == P.ok({"names": ["t.txt"]})


def test_an_unreachable_s3_service_is_unavailable_never_a_fallback(minio):
    store = s3_storage(f"http://127.0.0.1:{free_port()}")  # nothing listens there
    with pytest.raises(NotSent):
        store.read("users", A, "/u/alice/x")
    with pytest.raises(NotSent):
        store.write("users", A, "/u/alice/x", "t")


def test_one_bucket_shared_by_two_workers_backends(minio):
    """Two Workers' backends over one external resource see each other's writes (C: one resource
    shared by several Workers; a replaced Worker reaches the same resource)."""
    one, two = s3_storage(minio["url"], root="shared"), s3_storage(minio["url"], root="shared")
    one.write("users", A, "/u/alice/x", "from one")
    assert two.read("users", A, "/u/alice/x") == "from one"


def test_an_exclusive_write_creates_once_and_never_replaces(store):
    """Immutable files (transcripts, artifacts): created where nothing is; the same text again is
    a retry (ok); other text is refused and the file is unchanged."""
    assert store.create("users", A, "/u/alice/art/v1.txt", "first") is True
    assert store.create("users", A, "/u/alice/art/v1.txt", "first") is True
    assert store.create("users", A, "/u/alice/art/v1.txt", "other") is False
    assert store.read("users", A, "/u/alice/art/v1.txt") == "first"
    with pytest.raises(OutOfScope):
        store.create("users", A, "/u/bob/x", "t")
    op = lambda req: Workspace.operate(store, "users", A, "rw", req["path"], req)  # noqa: E731
    assert op({"op": "write", "path": "/u/alice/art/v2.txt", "text": "a", "exclusive": True}) == P.ok()
    assert op({"op": "write", "path": "/u/alice/art/v2.txt", "text": "b", "exclusive": True}) == P.refused("exists")
    assert store.list("users", A, "/u/alice/art") == ["v1.txt", "v2.txt"]  # no temporary file left


def test_concurrent_exclusive_writes_have_one_winner(store):
    """Two writers race for one name: exactly one text is kept, and only its writer is told it
    created it."""
    import threading
    results: dict = {}

    def write(i):
        results[i] = store.create("users", A, "/u/alice/race.txt", f"writer {i}")
    threads = [threading.Thread(target=write, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    kept = store.read("users", A, "/u/alice/race.txt")
    assert [i for i, ok in results.items() if ok] == [int(kept.split()[1])]



def test_one_worker_serves_executors_of_different_backends(minio, tmp_path):
    """C2: the executor selects its storage (driver + resource); one Worker's configuration binds
    both; a resource it does not bind for that driver is unresolvable: no answer, no fallback."""
    from entelia_std import runtime
    from entelia_workspace import WorkspaceState, targets
    (tmp_path / "local").mkdir()
    s3 = s3_storage(minio["url"], root="two-drivers", stamp=True)
    (tmp_path / "local" / ".entelia-resource").write_text('{"resource": "local-users"}')
    cfg = {"storage": {"local-users": str(tmp_path / "local")}, "s3": s3.targets}
    runtime.configure(cfg)
    try:
        def run(state, req):
            store = targets.resolve(state.driver, state.resource, runtime.config())
            return Workspace.operate(store, state.resource, A, "rw", req["path"], req)
        fs = WorkspaceState(resource="local-users", driver="filesystem")
        ob = WorkspaceState(resource="users", driver="s3")
        assert unversioned(run(fs, {"op": "write", "path": "/u/alice/x", "text": "on disk"})) == P.ok()
        assert unversioned(run(ob, {"op": "write", "path": "/u/alice/x", "text": "in the bucket"})) == P.ok()
        assert (tmp_path / "local" / "u" / "alice" / "x").read_text() == "on disk"
        assert s3.read("users", A, "/u/alice/x") == "in the bucket"
        for driver, resource in (("s3", "local-users"), ("filesystem", "users"), ("nfs", "users")):
            with pytest.raises(targets.Unresolvable):
                targets.resolve(driver, resource, runtime.config())
        # a replacement Worker binding the same resource names reaches the same storage
        runtime.configure({"storage": {"local-users": str(tmp_path / "local")}, "s3": dict(s3.targets)})
        assert unversioned(run(ob, {"op": "read", "path": "/u/alice/x"})) == P.ok({"text": "in the bucket"})
    finally:
        runtime.configure({})


def test_a_resource_is_served_by_its_own_identity_never_by_a_name_bound_to_it(minio, tmp_path):
    """Gate 42. Two Workers reach one storage by different addresses (127.0.0.1 and localhost, a
    directory and a link to it): both serve it, because the storage says it is ``users``. A Worker
    whose binding under that name reaches another storage, unstamped or stamped as another
    resource, refuses it and serves nothing from it. The identity is the deployment's: the
    Workspace neither shows nor lets anyone touch it."""
    from fixtures.minio import s3_storage
    from entelia_workspace import targets
    s3 = s3_storage(minio["url"], root="ident", stamp=True)
    s3.write("users", "/", "/u/alice/x", "the one")
    by_name = {**s3.targets["users"], "endpoint": minio["url"].replace("127.0.0.1", "localhost")}
    for t in (s3.targets["users"], by_name):
        store = targets.resolve("s3", "users", {"s3": {"users": t}})
        assert unversioned(Workspace.operate(store, "users", A, "rw", "/u/alice/x", {"op": "read", "path": "/u/alice/x"})) == \
            P.ok({"text": "the one"})
    for wrong in ("ident-other", "ident-unstamped"):  # the same bucket, another root: another storage
        other = s3_storage(minio["url"], root=wrong)
        if wrong == "ident-other":
            other.write("users", "/", "/.entelia-resource", '{"resource": "archive"}')
        with pytest.raises(targets.Unresolvable, match="unstamped" if wrong.endswith("unstamped") else "archive"):
            targets.resolve("s3", "users", {"s3": {"users": dict(other.targets["users"])}})
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / ".entelia-resource").write_text('{"resource": "users"}')
    (tmp_path / "link").symlink_to(tmp_path / "real")
    for d in ("real", "link"):
        targets.resolve("filesystem", "users", {"storage": {"users": str(tmp_path / d)}})
    (tmp_path / "elsewhere").mkdir()
    with pytest.raises(targets.Unresolvable, match="unstamped"):
        targets.resolve("filesystem", "users", {"storage": {"users": str(tmp_path / "elsewhere")}})


def test_the_identity_entry_is_never_a_users_file(monkeypatch, tmp_path):
    """The root scope's holder neither sees, reads, writes nor deletes the identity entry."""
    from entelia_std import runtime
    from entelia.wire import Endpoint, Init
    from entelia_std.keyed import Job
    from types import SimpleNamespace
    from entelia_workspace import WorkspaceState
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / ".entelia-resource").write_text('{"resource": "users"}')
    (tmp_path / "w" / "a.txt").write_text("a")
    runtime.configure({"storage": {"users": str(tmp_path / "w")}})
    monkeypatch.setattr(Workspace, "scope", staticmethod(lambda s, via: SimpleNamespace(prefix="/", mode="rw")))  # the root scope
    try:
        ws, s = Workspace(), WorkspaceState(resource="users", driver="filesystem")
        call = lambda req: ws.invoke(s, Job(Endpoint(Init(0), "+"), 1, req))  # noqa: E731
        assert call({"op": "list", "path": "/"}) == P.ok({"names": ["a.txt"]})
        for req in ({"op": "read", "path": "/.entelia-resource"}, {"op": "write", "path": "/.entelia-resource", "text": "x"},
                    {"op": "delete", "path": "/.entelia-resource"}, {"op": "stat", "path": "/.entelia-resource/x"}):
            assert call(req)["refused"]["why"] == "out_of_scope", req
        assert (tmp_path / "w" / ".entelia-resource").read_text() == '{"resource": "users"}'
    finally:
        runtime.configure({})
