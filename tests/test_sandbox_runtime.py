"""The Sandbox runtimes (H_S, SEL12): ``BwrapRuntime`` isolates — the attached scope only, no host
files, no network, no host processes; ``LocalRuntime`` does not (stated, security.md §5). Neither
follows a link out of the attached scope."""

import os
import shutil

import pytest
from entelia_sandbox.attachment import NotAttachable
from entelia_sandbox.runtimes import BwrapRuntime, ContainerRuntime, LocalRuntime

needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap is not installed")


@pytest.fixture
def store(tmp_path):
    (tmp_path / "scope").mkdir()
    (tmp_path / "scope" / "f.txt").write_text("a\nb\n")
    (tmp_path / "outside.txt").write_text("host secret")
    return tmp_path


@needs_bwrap
def test_bwrap_isolates(store):
    rt, attached = BwrapRuntime({"storage": {"r": str(store)}}), {"resource": "r", "prefix": "/scope", "mode": "r"}
    secret = str(store / "outside.txt")
    assert rt.run(["wc", "-l", "f.txt"], attached)["stdout"].split()[0] == "2"
    assert rt.run(["cat", secret], attached)["exit"] != 0  # the host's files are not there
    assert rt.run(["cat", "/etc/hostname"], attached)["exit"] != 0
    assert rt.run(["ls", "/proc"], attached)["stdout"].split().count("1") == 1  # its own pid namespace
    net = rt.run(["cat", "/proc/net/dev"], attached)["stdout"]
    assert [line.split(":")[0].strip() for line in net.splitlines()[2:]] == ["lo"]  # no network but loopback
    assert LocalRuntime({"storage": {"r": str(store)}}).run(["cat", secret], attached)["stdout"] == "host secret"


def test_a_scope_whose_directory_is_outside_its_resource_is_not_attached(store, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (elsewhere / "x.txt").write_text("not this resource")
    os.symlink(elsewhere, store / "scope" / "out")
    rt = LocalRuntime({"storage": {"r": str(store)}})
    assert rt.source({"resource": "r", "prefix": "/scope", "mode": "r"}) == store / "scope"
    assert rt.source({"resource": "r", "prefix": "/scope/out", "mode": "r"}) is None
    assert rt.source({"resource": "other", "prefix": "/", "mode": "r"}) is None
    with pytest.raises(NotAttachable):  # refused before running (was: an empty scratch)
        rt.run(["ls"], {"resource": "r", "prefix": "/scope/out", "mode": "r"})


@needs_bwrap
def test_links_are_copied_as_links_and_lead_nowhere(store):
    os.symlink(store / "outside.txt", store / "scope" / "link.txt")
    rt, attached = BwrapRuntime({"storage": {"r": str(store)}}), {"resource": "r", "prefix": "/scope", "mode": "r"}
    assert rt.run(["cat", "link.txt"], attached)["exit"] != 0



@pytest.mark.parametrize("runtime", [LocalRuntime, pytest.param(BwrapRuntime, marks=needs_bwrap)])
def test_a_scope_on_s3_is_copied_in_and_nothing_else(minio, runtime):
    """C2: a Workspace scope on S3 attached to a run: the objects under the prefix only, in the
    scratch copy (isolated too: the runtime has no network); over the size limit, not attached."""
    from fixtures.minio import s3_storage
    s3 = s3_storage(minio["url"], root="sandbox-" + runtime.__name__)
    s3.write("users", "/", "/u/alice/notes/f.txt", "a\nb\n")
    s3.write("users", "/", "/u/alice/top.txt", "t")
    s3.write("users", "/", "/u/bob/secret.txt", "bob's")
    cfg = {"s3": s3.targets}
    rt = runtime(cfg)
    attached = {"driver": "s3", "resource": "users", "prefix": "/u/alice", "mode": "r"}
    out = rt.run(["sh", "-c", "find . -type f | sort; cat notes/f.txt"], attached)
    assert out["exit"] == 0, out
    assert out["stdout"].split() == ["./notes/f.txt", "./top.txt", "a", "b"]
    with pytest.raises(NotAttachable):
        runtime({**cfg, "sandbox_copy_max_bytes": 3}).run(["true"], attached)


@pytest.mark.parametrize("attached", [
    {"driver": "filesystem", "resource": "unknown", "prefix": "/scope", "mode": "r"},
    {"driver": "s3", "resource": "r", "prefix": "/scope", "mode": "r"},  # r is a filesystem resource here
    {"driver": "nfs", "resource": "r", "prefix": "/scope", "mode": "r"},
    {"driver": "filesystem", "resource": "r", "prefix": "/scope/../..", "mode": "r"}])
def test_an_attachment_that_cannot_be_materialized_is_refused_before_running(store, tmp_path, attached):
    marker = tmp_path / "ran"
    with pytest.raises(NotAttachable):
        LocalRuntime({"storage": {"r": str(store)}}).run(["touch", str(marker)], attached)
    assert not marker.exists()



def _docker_ok() -> bool:
    import subprocess
    return shutil.which("docker") is not None and subprocess.run(
        ["docker", "image", "inspect", "alpine:3"], capture_output=True, check=False).returncode == 0


needs_docker = pytest.mark.skipif(not _docker_ok(), reason="docker with the alpine:3 image is not available")


@needs_docker
def test_a_container_isolates_and_sees_the_scope_only(store):
    """C3, a container runtime: the attached scope at /work; no host files, no network, not root,
    a read-only root filesystem."""
    rt, attached = ContainerRuntime({"storage": {"r": str(store)}}), {"resource": "r", "prefix": "/scope", "mode": "r"}
    assert rt.run(["wc", "-l", "f.txt"], attached)["stdout"].split()[0] == "2"
    assert rt.run(["cat", str(store / "outside.txt")], attached)["exit"] != 0
    net = rt.run(["cat", "/proc/net/dev"], attached)["stdout"]
    assert [line.split(":")[0].strip() for line in net.splitlines()[2:]] == ["lo"]
    assert rt.run(["id", "-u"], attached)["stdout"].strip() not in ("", "0")  # never root
    assert rt.run(["touch", "/etc/x"], attached)["exit"] != 0  # read-only root
    assert rt.run(["sh", "-c", "echo hi > /work/new && cat /work/new"], attached)["stdout"] == "hi\n"


def test_a_missing_container_runtime_is_an_error_never_the_host(store):
    rt = ContainerRuntime({"storage": {"r": str(store)}, "sandbox_container_cli": "/nonexistent/docker"})
    out = rt.run(["echo", "host"], {"resource": "r", "prefix": "/scope", "mode": "r"})
    assert out["exit"] == -1 and out["stdout"] == ""


DRIVERS = [LocalRuntime, pytest.param(BwrapRuntime, marks=needs_bwrap), pytest.param(ContainerRuntime, marks=needs_docker)]


def _scope(kind, request, tmp_path):
    """(cfg, attached, read(rel), write(rel, text)) for a fresh scope on the filesystem or on S3."""
    if kind == "filesystem":
        (tmp_path / "res" / "u" / "alice").mkdir(parents=True)
        base = tmp_path / "res" / "u" / "alice"
        cfg = {"storage": {"users": str(tmp_path / "res")}}
        rd = lambda rel: (base / rel).read_text() if (base / rel).exists() else None  # noqa: E731
        wr = lambda rel, t: ((base / rel).parent.mkdir(parents=True, exist_ok=True), (base / rel).write_text(t))  # noqa: E731
    else:
        import hashlib
        from fixtures.minio import s3_storage
        m = request.getfixturevalue("minio")
        s3 = s3_storage(m["url"], root="rt-" + hashlib.sha256(request.node.name.encode()).hexdigest()[:10])
        cfg = {"s3": s3.targets}
        rd = lambda rel: s3.read("users", "/", "/u/alice/" + rel)  # noqa: E731
        wr = lambda rel, t: s3.write("users", "/", "/u/alice/" + rel, t)  # noqa: E731
    return cfg, {"driver": kind, "resource": "users", "prefix": "/u/alice", "mode": "rw"}, rd, wr


@pytest.mark.parametrize("storage", ["filesystem", "s3"])
@pytest.mark.parametrize("runtime", DRIVERS)
def test_a_persistent_runtime_keeps_its_files_and_writes_back(runtime, storage, request, tmp_path):
    cfg, attached, rd, wr = _scope(storage, request, tmp_path)
    wr("notes/a.txt", "a\n")
    rt = runtime({**cfg, "sandbox_root": str(tmp_path / "sbx")})
    rid = "rt-" + os.urandom(4).hex()
    try:
        assert rt.ensure(rid, attached) is True
        assert rt.ensure(rid, attached) is False  # idempotent by id
        out = rt.exec(rid, ["sh", "-c", "echo kept > tmp.txt; echo b >> notes/a.txt; echo new > notes/b.txt"], "", attached)
        assert out["exit"] == 0, out
        assert out["synced"] == {"written": ["notes/a.txt", "notes/b.txt", "tmp.txt"], "deleted": []}
        assert rd("notes/a.txt") == "a\nb\n" and rd("notes/b.txt") == "new\n"
        # the runtime keeps its files between runs; the storage's own change is pulled in
        wr("notes/c.txt", "from the workspace\n")
        out = rt.exec(rid, ["sh", "-c", "cat tmp.txt notes/c.txt; rm notes/b.txt"], "", attached)
        assert out["stdout"] == "kept\nfrom the workspace\n", out
        assert out["pulled"] == ["notes/c.txt"] and out["synced"]["deleted"] == ["notes/b.txt"]
        assert rd("notes/b.txt") is None
        # a change of the storage between runs is pulled in first, then the run's own goes back
        wr("notes/a.txt", "workspace edit\n")
        out = rt.exec(rid, ["sh", "-c", "cat a.txt; echo run edit > a.txt"], "notes", attached)
        assert out["stdout"] == "workspace edit\n" and rd("notes/a.txt") == "run edit\n"
        # changed on both sides since the last agreement: the storage's version is kept, reported
        (rt.work(rid) / "notes" / "a.txt").write_text("runtime side\n")
        wr("notes/a.txt", "storage side\n")
        out = rt.exec(rid, ["true"], "", attached)
        assert out["conflicts"] == ["notes/a.txt"] and rd("notes/a.txt") == "storage side\n"
        # a read-only attachment is never written back
        out = rt.exec(rid, ["sh", "-c", "echo x > ro.txt"], "", {**attached, "mode": "r"})
        assert out["synced"] == {"written": [], "deleted": []} and rd("ro.txt") is None
        # a replacement Worker (another runtime object, same root) reaches the same runtime
        again = runtime({**cfg, "sandbox_root": str(tmp_path / "sbx")})
        assert again.ensure(rid, attached) is False
        assert again.exec(rid, ["cat", "tmp.txt"], "", attached)["stdout"] == "kept\n"
    finally:
        assert rt.dispose(rid) is True
    assert rt.dispose(rid) is False
    with pytest.raises(NotAttachable):
        rt.exec(rid, ["true"], "", attached)


def test_a_runaway_command_is_killed_with_its_children(tmp_path):
    cfg, attached, _, _ = _scope("filesystem", None, tmp_path)
    rt = LocalRuntime({**cfg, "sandbox_root": str(tmp_path / "sbx"), "sandbox_timeout_s": 1})
    rt.ensure("rt-runaway1", attached)
    out = rt.exec("rt-runaway1", ["sh", "-c", "sleep 30 & sleep 30"], "", attached)
    assert out["exit"] == -1 and "killed" in out["stderr"]
    rt.dispose("rt-runaway1")


@pytest.mark.parametrize("runtime", DRIVERS)
def test_an_asynchronous_run_is_observed_written_back_and_cancelled(runtime, request, tmp_path):
    """C3 (sandbox-runtime-lifecycle.md §2.2): ``launch`` starts a run detached and is idempotent by
    run id; ``poll`` answers running, then its end, written back once; ``cancel`` stops a running
    command (its process group, the container's too), which is then answered ``cancelled`` with
    what it had done, never as not run."""
    import time
    cfg, attached, rd, wr = _scope("filesystem", request, tmp_path)
    rt = runtime({**cfg, "sandbox_root": str(tmp_path / "sbx")})
    rid = "rt-" + os.urandom(4).hex()
    poll = lambda run: rt.poll(rid, run, attached)  # noqa: E731
    try:
        rt.ensure(rid, attached)
        assert rt.launch(rid, "run-0000000000000001", ["sh", "-c", "sleep 1; echo made > out.txt; echo hi"], "", attached)
        assert not rt.launch(rid, "run-0000000000000001", ["sh", "-c", "echo twice > twice.txt"], "", attached)
        assert poll("run-0000000000000001")["status"] == "running"
        deadline = time.monotonic() + 30
        while (got := poll("run-0000000000000001"))["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.2)
        assert got["status"] == "exited" and got["exit"] == 0 and got["stdout"].strip() == "hi", got
        assert got["synced"]["written"] == ["out.txt"] and rd("out.txt") == "made\n"
        assert poll("run-0000000000000001") == got and rd("twice.txt") is None  # once
        rt.launch(rid, "run-0000000000000002", ["sh", "-c", "echo started > s.txt; sleep 30; echo never > n.txt"], "", attached)
        deadline = time.monotonic() + 30
        while not (rt.work(rid) / "s.txt").exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert rt.cancel(rid, "run-0000000000000002") is True
        deadline = time.monotonic() + 30
        while (got := poll("run-0000000000000002"))["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.2)
        assert got["status"] == "cancelled", got
        assert rd("s.txt") == "started\n"  # what it did before is written back
        time.sleep(1)
        assert not (rt.work(rid) / "n.txt").exists()
        assert rt.cancel(rid, "run-0000000000000002") is False  # it has ended
        assert poll("run-0000000000000099") == {"status": "unknown"}
    finally:
        rt.dispose(rid)


@pytest.mark.parametrize("runtime", DRIVERS)
def test_disposing_a_runtime_ends_its_started_runs(runtime, request, tmp_path):
    """C3: a run started and never polled does not outlive its runtime's disposal (its waiter's
    whole session is killed before the runtime's files are removed)."""
    import time
    cfg, attached, _, _ = _scope("filesystem", request, tmp_path)
    rt = runtime({**cfg, "sandbox_root": str(tmp_path / "sbx")})
    rid = "rt-" + os.urandom(4).hex()
    rt.ensure(rid, attached)
    rt.launch(rid, "run-00000000000000d1", ["sh", "-c", "echo up > up.txt; sleep 30"], "", attached)
    deadline = time.monotonic() + 30
    while not (rt.work(rid) / "up.txt").exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    pid = int((rt._run_dir(rid, "run-00000000000000d1") / "pid").read_text())
    assert rt.dispose(rid) is True
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.waitpid(pid, os.WNOHANG)  # the waiter is this process's child here: reap it
        except ChildProcessError:
            pass
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError(f"the run's process group {pid} outlived the disposal")
