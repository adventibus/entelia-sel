"""The Sandbox's runtimes (H_K; H_S is met by ``bwrap``, NOT by ``local``: security.md §5)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from entelia_std import runtime


def host_path(root: str, path: str) -> Path:
    """Where an attached scope is on the host: the attachment credential's ``root`` and a path in it
    (SEL12; the Workspace's local storage layout)."""
    return Path(root) / path.lstrip("/")


def _bwrap(scratch: str) -> list[str]:
    """The ``bwrap`` runtime (H_S on Linux): every namespace unshared (no network, no host processes),
    system directories read-only, nothing of the host's files but those, the attached copy at
    ``/work`` and a private ``/tmp``; the process dies with the Worker."""
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            "--ro-bind", "/usr", "/usr", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--bind", scratch, "/work", "--chdir", "/work"]
    for link in ("bin", "lib", "lib64", "sbin"):
        if Path(f"/{link}").is_symlink():
            args += ["--symlink", os.readlink(f"/{link}"), f"/{link}"]
    return args + ["--setenv", "PATH", "/usr/bin:/bin", "--"]


def run(argv: list[str], attached: dict | None, tag: Any = None, timeout_s: float = 30.0) -> dict:
    """Runs ``argv`` in a scratch directory holding a copy of the attached scope. ``sandbox_runtime``:
    ``local`` (the default; not an isolation boundary) or ``bwrap`` (isolated, ``_bwrap``). ``sandbox_log`` (configuration) records every start, for tests
    and audit; ``sandbox_hold_file`` holds a started run while the file exists (tests)."""
    with tempfile.TemporaryDirectory(prefix="entelia-sandbox-") as scratch:
        if attached is not None:
            src = host_path(attached["root"], attached["prefix"])
            if src.is_dir():
                shutil.copytree(src, scratch, dirs_exist_ok=True)
        cfg = runtime.config()
        if cfg.get("sandbox_log"):
            with open(cfg["sandbox_log"], "a") as f:
                f.write(json.dumps({"argv": argv, "tag": tag, "right": runtime.current_right()}) + "\n")
        runtime.hold_while(cfg.get("sandbox_hold_file"))
        command, cwd = (_bwrap(scratch) + argv, None) if cfg.get("sandbox_runtime") == "bwrap" else (argv, scratch)
        try:
            r = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout_s, check=False,
                               env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"} if cwd is None else None)
        except (OSError, subprocess.TimeoutExpired) as e:
            return {"exit": -1, "stdout": "", "stderr": str(e)}
        return {"exit": r.returncode, "stdout": r.stdout[-8192:], "stderr": r.stderr[-8192:]}
