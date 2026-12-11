"""The ``bwrap`` sandbox runtime isolates (H_S, SEL12): the attached scope only, no host files, no
network, no host processes; the ``local`` runtime does not (stated, security.md §5)."""

import shutil

import pytest
from entelia_sandbox import runtimes
from entelia_std import runtime

pytestmark = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap is not installed")


def run(argv, attached, mode):
    runtime.configure({"sandbox_runtime": mode})
    try:
        return runtimes.run(argv, attached)
    finally:
        runtime.configure({})


def test_bwrap_isolates(tmp_path):
    (tmp_path / "scope").mkdir()
    (tmp_path / "scope" / "f.txt").write_text("a\nb\n")
    secret = tmp_path / "outside.txt"
    secret.write_text("host secret")
    attached = {"root": str(tmp_path), "prefix": "/scope", "mode": "r"}
    assert run(["wc", "-l", "f.txt"], attached, "bwrap")["stdout"].split()[0] == "2"
    assert run(["cat", str(secret)], attached, "bwrap")["exit"] != 0  # the host's files are not there
    assert run(["cat", "/etc/hostname"], attached, "bwrap")["exit"] != 0
    assert run(["ls", "/proc"], attached, "bwrap")["stdout"].split() .count("1") == 1  # its own pid namespace
    net = run(["cat", "/proc/net/dev"], attached, "bwrap")["stdout"]
    assert [l.split(":")[0].strip() for l in net.splitlines()[2:]] == ["lo"]  # no network but loopback
    assert run(["cat", str(secret)], attached, "local")["stdout"] == "host secret"  # local: no isolation
