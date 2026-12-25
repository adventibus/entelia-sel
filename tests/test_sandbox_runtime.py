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
    (tmp_path / ".entelia-resource").write_text('{"resource": "r"}')  # its identity, as deployed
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


def test_a_lost_commands_changes_are_unwritten_until_the_next_command(store, monkeypatch):
    """The call could still take effect: the next command's write-back takes them along. Each kind of
    change counts; a runtime in step with the storage has none."""
    from entelia_sandbox import runtimes
    rt = LocalRuntime({"storage": {"r": str(store)}, "sandbox_root": str(store / "boxes")})
    attached = {"resource": "r", "prefix": "/scope", "mode": "rw"}
    assert rt.unwritten("sbx-lost") is False  # none yet
    rt.ensure("sbx-lost", attached)
    assert rt.unwritten("sbx-lost") is False
    for command in ("echo new > g.txt", "echo c >> f.txt", "rm f.txt"):
        with monkeypatch.context() as m:
            def lost(*a):
                raise KeyboardInterrupt
            m.setattr(runtimes, "write_back", lost)  # the Worker dies right before it
            with pytest.raises(KeyboardInterrupt):
                rt.exec("sbx-lost", ["sh", "-c", command], "", attached)
        assert rt.unwritten("sbx-lost") is True, command
        assert rt.exec("sbx-lost", ["true"], "", attached)["synced"] != {"written": [], "deleted": []}
        assert rt.unwritten("sbx-lost") is False, command
    assert (store / "scope" / "g.txt").read_text() == "new\n" and not (store / "scope" / "f.txt").exists()


def test_a_storage_that_is_not_the_attached_resource_is_not_attached(store, tmp_path_factory):
    """Gate 42 at the Sandbox: it reaches the storage by its own Worker's binding, and attaches only
    a storage that says it is the attached resource; the identity entry is never synchronized."""
    for given in (None, '{"resource": "archive"}'):
        elsewhere = tmp_path_factory.mktemp("elsewhere")
        (elsewhere / "scope").mkdir()
        if given:
            (elsewhere / ".entelia-resource").write_text(given)
        with pytest.raises(NotAttachable, match="archive" if given else "unstamped"):
            LocalRuntime({"storage": {"r": str(elsewhere)}}).run(["ls"], {"resource": "r", "prefix": "/scope", "mode": "r"})
    out = LocalRuntime({"storage": {"r": str(store)}}).run(["sh", "-c", "ls -A; echo x > .entelia-resource"],
                                                           {"resource": "r", "prefix": "/", "mode": "rw"})
    assert ".entelia-resource" not in out["stdout"].split()
    assert (store / ".entelia-resource").read_text() == '{"resource": "r"}'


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
    s3 = s3_storage(minio["url"], root="sandbox-" + runtime.__name__, stamp=True)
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
        (tmp_path / "res" / ".entelia-resource").write_text('{"resource": "users"}')
        cfg = {"storage": {"users": str(tmp_path / "res")}}
        rd = lambda rel: (base / rel).read_text() if (base / rel).exists() else None  # noqa: E731
        wr = lambda rel, t: ((base / rel).parent.mkdir(parents=True, exist_ok=True), (base / rel).write_text(t))  # noqa: E731
    else:
        import hashlib
        from fixtures.minio import s3_storage
        m = request.getfixturevalue("minio")
        s3 = s3_storage(m["url"], root="rt-" + hashlib.sha256(request.node.name.encode()).hexdigest()[:10], stamp=True)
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
        assert out["pulled"] == ["notes/c.txt"]
        if storage == "filesystem":
            assert out["synced"]["deleted"] == ["notes/b.txt"] and rd("notes/b.txt") is None
        else:  # MinIO ignores If-Match on DELETE: the deletion is reported, never made unconditionally
            assert out["synced"]["deleted"] == [] and out["synced"]["not_deleted"] == ["notes/b.txt"]
            assert rd("notes/b.txt") == "new\n"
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


@pytest.mark.parametrize("storage", ["filesystem", "s3"])
@pytest.mark.parametrize("runtime", DRIVERS)
def test_a_users_entelia_directory_is_no_part_of_what_a_command_gets_or_changes(runtime, storage, request, tmp_path):
    """The transcripts and the settings: not copied in, not listed, and never changed, made or deleted
    by a command, in a kept runtime and in a throwaway one."""
    cfg, attached, rd, wr = _scope(storage, request, tmp_path)
    log, settings = ".entelia/conversations/s/c/transcript/0-a.json", ".entelia/settings.json"
    for rel in (log, settings, "notes/a.txt"):
        wr(rel, "kept\n")
    rt = runtime({**cfg, "sandbox_root": str(tmp_path / "sbx")})
    rid = "rt-" + os.urandom(4).hex()
    try:
        rt.ensure(rid, attached)
        wr(".entelia/conversations/s/c/transcript/1-b.json", "later\n")
        wr("notes/b.txt", "pulled\n")
        out = rt.exec(rid, ["sh", "-c", "find . -type f | sort; mkdir -p .entelia; echo forged > .entelia/settings.json; echo n > notes/n.txt"],
                      "", attached)
        assert out["stdout"] == "./notes/a.txt\n./notes/b.txt\n", out
        assert out["pulled"] == ["notes/b.txt"] and out["synced"] == {"written": ["notes/n.txt"], "deleted": []}, out
        out = rt.exec(rid, ["rm", "-r", ".entelia"], "", attached)
        assert out["pulled"] == out["conflicts"] == [] and out["synced"] == {"written": [], "deleted": []}, out
        assert rd(log) == rd(settings) == "kept\n"
        out = rt.run(["sh", "-c", "find . -type f | sort"], attached)
        assert "entelia" not in out["stdout"] and "./notes/a.txt" in out["stdout"], out
        with pytest.raises(NotAttachable):
            rt.run(["true"], {**attached, "prefix": "/u/alice/.entelia"})
    finally:
        rt.dispose(rid)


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


@pytest.mark.parametrize("storage", ["filesystem", "s3"])
def test_a_write_between_the_compare_and_the_write_back_is_a_conflict_never_lost(storage, request, tmp_path, monkeypatch):
    """Directive F.2 #1. Write-back is conditional at the backend: another writer's change that lands
    after the Sandbox compared the file and before it writes is never overwritten. On a filesystem
    the Workspace's own write waits for the writers' lock; on S3 the store refuses the stale
    If-Match. Either way that change survives and the run's is reported as a conflict."""
    import threading
    from entelia_sandbox import attachment
    cfg, attached, rd, wr = _scope(storage, request, tmp_path)
    wr("notes/a.txt", "base\n")
    rt = LocalRuntime({**cfg, "sandbox_root": str(tmp_path / "sbx")})
    rid = "rt-" + os.urandom(4).hex()
    rt.ensure(rid, attached)
    try:
        cls = attachment.FsScope if storage == "filesystem" else attachment.S3Scope
        real = cls.__dict__["_current"]
        real = real.__func__ if isinstance(real, staticmethod) else real.__get__
        other: list = []

        def between(self, *a):  # the compare: then another writer, before the Sandbox's write
            got = real(*a) if storage == "filesystem" else real(self)(*a)
            if not other:
                if storage == "filesystem":  # the Workspace's write: it must wait for the lock
                    from entelia_workspace.storage import LocalStorage
                    t = threading.Thread(target=LocalStorage(cfg).write,
                                         args=("users", "/u/alice", "/u/alice/notes/a.txt", "workspace\n"))
                    t.start()
                    other.append(t)
                    t.join(0.5)
                    assert t.is_alive()  # held off by the Sandbox's lock until its write is done
                else:
                    wr("notes/a.txt", "workspace\n")
                    other.append(None)
            return got
        monkeypatch.setattr(cls, "_current", between)
        out = rt.exec(rid, ["sh", "-c", "echo sandbox > notes/a.txt"], "", attached)
        if storage == "filesystem":  # the Sandbox won the lock: its write, then the Workspace's
            other[0].join(5)
            assert out["synced"]["written"] == ["notes/a.txt"] and rd("notes/a.txt") == "workspace\n"
        else:  # the store saw the other write first: the Sandbox's is refused, reported
            assert out["conflicts"] == ["notes/a.txt"] and rd("notes/a.txt") == "workspace\n"
    finally:
        rt.dispose(rid)


def test_a_reused_pid_is_never_taken_for_the_run(request, tmp_path):
    """Directive F.2 #2. A run is known by its waiter's identity (the host's boot and the process's
    start), not by a pid alone. When the pid now names another process (after a host restart or a
    long pause), the run is not running (``lost``: its effects unknown), and a cancel kills nothing."""
    import json
    import subprocess
    import time
    cfg, attached, _, _ = _scope("filesystem", request, tmp_path)
    rt = LocalRuntime({**cfg, "sandbox_root": str(tmp_path / "sbx")})
    rid, run = "rt-" + os.urandom(4).hex(), "run-00000000000000e1"
    rt.ensure(rid, attached)
    rt.launch(rid, run, ["sleep", "30"], "", attached)
    d = rt._run_dir(rid, run)
    assert rt.poll(rid, run, attached) == {"status": "running"}
    rt.cancel(rid, run)
    time.sleep(0.5)
    other = subprocess.Popen(["sleep", "30"], start_new_session=True)  # an unrelated process ...
    try:
        (d / "cancelled").unlink()
        known = json.loads((d / "identity").read_text())
        (d / "identity").write_text(json.dumps({"pid": other.pid, "id": known["id"]}))  # ... at the run's pid
        (d / "pid").write_text(str(other.pid))
        assert rt.poll(rid, run, attached) == {"status": "lost"}
        assert rt.cancel(rid, run) is False
        time.sleep(0.2)
        assert other.poll() is None  # untouched
    finally:
        other.kill()
        other.wait()
        rt.dispose(rid)


@needs_docker
def test_a_container_of_another_deployment_with_the_same_runtime_id_is_never_taken(store, tmp_path):
    """Found by the reference run: a runtime id comes from the executor's identity, so it repeats
    across deployments. A container left by an earlier deployment for the same id (its files
    gone) must never serve this one: each runtime home's container is named by the home's own
    creation mark, and labelled with its sandboxes root."""
    import subprocess
    rid = "sbx-" + "0" * 20
    stale = f"entelia-sbx-{rid}"  # an older deployment's container, by the id alone
    subprocess.run(["docker", "rm", "-f", stale], capture_output=True)
    gone = tmp_path / "gone"
    gone.mkdir()
    subprocess.run(["docker", "run", "-d", "--name", stale, "-v", f"{gone}:/work", "alpine:3", "sleep", "600"],
                   capture_output=True, check=True)
    gone.rmdir()
    try:
        rt = ContainerRuntime({"storage": {"r": str(store)}, "sandbox_root": str(tmp_path / "sandboxes")})
        sc = {"resource": "r", "prefix": "/scope", "mode": "r"}
        assert rt.ensure(rid, sc) is True
        assert rt.name(rid) != stale
        out = rt.exec(rid, ["sh", "-c", "pwd && ls"], "", sc)
        assert out["exit"] == 0 and out["stdout"].startswith("/work"), out
        label = subprocess.run(["docker", "inspect", "-f", "{{index .Config.Labels \"entelia.sandbox.root\"}}", rt.name(rid)],
                               capture_output=True, text=True).stdout.strip()
        assert label == str(tmp_path / "sandboxes")
        rt.stop(rid)
    finally:
        subprocess.run(["docker", "rm", "-f", stale], capture_output=True)


@pytest.mark.parametrize("storage", ["filesystem", "s3"])
def test_a_command_that_outlives_its_activation_writes_nothing_back(storage, request, tmp_path, monkeypatch):
    """Directive finding #3 (stale Workers, H_NR 3): the activation ends while a command runs (a
    lease expired, a right revoked). The command's changes stay in the runtime; nothing reaches
    the shared storage from this Worker, and the call ends ActivationOver (made uncertain by the
    Tool, never repeated)."""
    from entelia_std import runtime as activation
    cfg, attached, rd, wr = _scope(storage, request, tmp_path)
    wr("notes/a.txt", "a\n")
    rt = LocalRuntime({**cfg, "sandbox_root": str(tmp_path / "sbx")})
    rid = "rt-" + os.urandom(4).hex()
    assert rt.ensure(rid, attached) is True

    class Activation:  # a live leased activation, until the command has run
        ended, lease_ms, lease_left_ms = False, 3000, 3000
    act = Activation()
    monkeypatch.setattr(activation, "current", lambda: act)
    real = rt.run_in

    def run_then_end(*a, **k):
        out = real(*a, **k)
        act.ended = True  # the lease ran out while the command ran
        return out
    monkeypatch.setattr(rt, "run_in", run_then_end)
    with pytest.raises(activation.ActivationOver):
        rt.exec(rid, ["sh", "-c", "echo stale >> notes/a.txt; echo new > notes/b.txt"], "", attached)
    assert rd("notes/a.txt") == "a\n" and rd("notes/b.txt") is None  # nothing written back
    assert (rt.work(rid) / "notes" / "b.txt").read_text() == "new\n"  # kept in the runtime


@pytest.mark.parametrize("runtime", DRIVERS)
def test_a_command_that_prints_without_end_keeps_only_its_tail(runtime, store, tmp_path):
    """Directive finding #10: a command's output is read as it comes and only its last 8 KB are
    kept, in the answer and in the Worker's memory, however much it prints (here about 200 MB)."""
    import resource
    rt = runtime({"storage": {"r": str(store)}, "sandbox_root": str(tmp_path / "sbx"), "sandbox_timeout_s": 60})
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    out = rt.run(["sh", "-c", "yes 0123456789abcdef0123456789abcdef | head -c 200000000; echo; echo the-end"],
                 {"resource": "r", "prefix": "/scope", "mode": "r"})
    assert out["exit"] == 0, out["stderr"]
    assert len(out["stdout"]) <= 8192 and out["stdout"].endswith("the-end\n")
    grown_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before
    assert grown_kb < 50_000, grown_kb  # nowhere near the 200 MB printed


def test_finished_runs_beyond_the_kept_number_lose_their_directory(store, tmp_path):
    """Directive finding #10: a runtime keeps the directories of its last ``RUNS_KEPT`` finished
    runs only; older answered runs are removed when another starts, so a long-lived runtime's
    files stay bounded. A run still going is never removed."""
    import time
    rt = LocalRuntime({"storage": {"r": str(store)}, "sandbox_root": str(tmp_path / "sbx")})
    rt.RUNS_KEPT = 2
    attached = {"resource": "r", "prefix": "/scope", "mode": "r"}
    rid = "rt-" + os.urandom(4).hex()
    rt.ensure(rid, attached)
    runs = [f"run-{i:016x}" for i in range(4)]
    assert rt.launch(rid, "run-00000000000000ff", ["sleep", "30"], "", attached)  # still going
    for r in runs:
        assert rt.launch(rid, r, ["true"], "", attached)
        until = time.monotonic() + 10
        while rt.poll(rid, r, attached).get("status") == "running" and time.monotonic() < until:
            time.sleep(0.05)
        assert rt.poll(rid, r, attached)["status"] == "exited"
    assert rt.launch(rid, "run-0000000000000010", ["true"], "", attached)
    kept = sorted(p.name for p in (rt._home(rid) / "runs").iterdir())
    assert kept == ["run-0000000000000002", "run-0000000000000003", "run-0000000000000010", "run-00000000000000ff"], kept
    assert rt.poll(rid, "run-0000000000000000", attached) == {"status": "unknown"}
    rt.cancel(rid, "run-00000000000000ff")
