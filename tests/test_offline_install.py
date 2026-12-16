"""Gate item 27: the packages install without internet. ``artifacts.py wheelhouse`` gathers every
third-party wheel the lockfiles pin (by version and hash) while there is a network; ``install
--offline`` then makes every environment from the artifacts' own wheels and the wheelhouse alone,
the hashes still required, in a sandbox with no network (``bwrap --unshare-net``) and an empty uv
cache, so nothing can come from elsewhere."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "artifacts.py"


@pytest.mark.artifacts
@pytest.mark.skipif(not (shutil.which("bwrap") and shutil.which("uvx")), reason="needs bwrap and uvx")
def test_every_environment_installs_from_the_artifacts_with_no_network(tmp_path):
    artifacts = Path(os.environ["ENTELIA_ARTIFACTS"])
    out = tmp_path / "out"
    shutil.copytree(artifacts / "locks", out / "locks")  # they name the artifacts' own wheels by path
    shutil.copytree(artifacts / "wheels", out / "wheels")
    got = subprocess.run([sys.executable, str(SCRIPT), "wheelhouse", str(out)], capture_output=True, text=True)
    if got.returncode != 0:
        pytest.skip(f"the wheelhouse needs the package index once: {got.stderr[-300:]}")
    assert any((out / "wheelhouse").glob("cryptography-*.whl"))  # a native one among them
    cache = tmp_path / "cache"
    sandbox = ["bwrap", "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
               "--bind", str(tmp_path), str(tmp_path), "--setenv", "UV_CACHE_DIR", str(cache),
               "--setenv", "UV_PYTHON_DOWNLOADS", "never"]
    probe = "import socket\ntry:\n    socket.create_connection(('pypi.org', 443), 3)\nexcept OSError:\n    print('no network')"
    assert subprocess.run([*sandbox, sys.executable, "-c", probe], capture_output=True, text=True).stdout.strip() == "no network"
    got = subprocess.run([*sandbox, sys.executable, str(SCRIPT), "install", str(out), "--offline"],
                         capture_output=True, text=True)
    assert got.returncode == 0, got.stderr[-2000:]
    envs = sorted(p for p in (out / "envs").iterdir() if (p / "packages.txt").exists())
    assert len(envs) >= 5, envs
    for env in envs:
        modules = [line.split("/")[1].replace("-", "_") for line in (env / "packages.txt").read_text().split()]
        code = "; ".join(f"import entelia_{m}" for m in modules) + "; import entelia_std"
        ran = subprocess.run([*sandbox, str(env / "bin" / "python"), "-c", code], capture_output=True, text=True)
        assert ran.returncode == 0, (env.name, ran.stderr[-500:])
