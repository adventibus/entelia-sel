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
    assert rt.run(["id", "-u"], attached)["stdout"].strip() == "65534"
    assert rt.run(["touch", "/etc/x"], attached)["exit"] != 0  # read-only root
    assert rt.run(["sh", "-c", "echo hi > /work/new && cat /work/new"], attached)["stdout"] == "hi\n"


def test_a_missing_container_runtime_is_an_error_never_the_host(store):
    rt = ContainerRuntime({"storage": {"r": str(store)}, "sandbox_container_cli": "/nonexistent/docker"})
    out = rt.run(["echo", "host"], {"resource": "r", "prefix": "/scope", "mode": "r"})
    assert out["exit"] == -1 and out["stdout"] == ""
