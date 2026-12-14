"""The Sandbox's local runtimes. Each run gets a scratch copy of the attached scope: links are
copied as links, never followed, and a scope whose physical directory lies outside its resource is
not attached. Changes are not written back (a persistent runtime with the Workspace attached is
M2-D, sel-target.md §12). ``LocalRuntime`` is not an isolation boundary; ``BwrapRuntime`` is
(H_S on Linux, security.md §5)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


class LocalRuntime:
    isolated = False

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.dirs = dict(cfg.get("storage") or {})
        self.s3 = dict(cfg.get("s3") or {})  # resources on S3-compatible storage (entelia-workspace[s3])
        self.cfg = cfg
        self.timeout_s = float(cfg.get("sandbox_timeout_s", 30))
        self.max_bytes = int(cfg.get("sandbox_copy_max_bytes", 64 * 2**20))

    def source(self, attached: dict | None) -> Path | None:
        """The attached scope's physical directory, if it is inside its resource."""
        if not attached or attached.get("resource") not in self.dirs:
            return None
        base = os.path.realpath(self.dirs[attached["resource"]])
        src = os.path.realpath(Path(base) / str(attached.get("prefix", "/")).lstrip("/"))
        return Path(src) if src == base or src.startswith(base.rstrip("/") + "/") else None

    def command(self, scratch: str, argv: list[str]) -> tuple[list[str], str | None]:
        return argv, scratch

    def run(self, argv: list[str], attached: dict | None, tag: Any = None) -> dict:
        with tempfile.TemporaryDirectory(prefix="entelia-sandbox-") as scratch:
            if attached and attached.get("resource") in self.s3:  # copied from the bucket, under the prefix
                from entelia_workspace.backend import OutOfScope, Unavailable
                from entelia_workspace.s3 import S3Storage
                try:
                    S3Storage(self.cfg).export(attached["resource"], str(attached.get("prefix", "/")), scratch,
                                               self.max_bytes)
                except (OutOfScope, Unavailable) as e:
                    return {"exit": -1, "stdout": "", "stderr": f"the scope was not attached: {e}"}
            src = self.source(attached)
            if src is not None and src.is_dir():
                shutil.copytree(src, scratch, symlinks=True, dirs_exist_ok=True)
            command, cwd = self.command(scratch, argv)
            try:
                r = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=self.timeout_s,
                                   check=False, env=ENV)
            except (OSError, subprocess.TimeoutExpired) as e:
                return {"exit": -1, "stdout": "", "stderr": str(e)}
            return {"exit": r.returncode, "stdout": r.stdout[-8192:], "stderr": r.stderr[-8192:]}


class BwrapRuntime(LocalRuntime):
    """Every namespace unshared (no network, no host processes), system directories read-only,
    nothing of the host's files but those, the scratch copy at ``/work`` and a private ``/tmp``; the
    process dies with the Worker."""

    isolated = True

    def command(self, scratch: str, argv: list[str]) -> tuple[list[str], str | None]:
        args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
                "--ro-bind", "/usr", "/usr", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
                "--bind", scratch, "/work", "--chdir", "/work"]
        for link in ("bin", "lib", "lib64", "sbin"):
            if Path(f"/{link}").is_symlink():
                args += ["--symlink", os.readlink(f"/{link}"), f"/{link}"]
        return args + ["--setenv", "PATH", "/usr/bin:/bin", "--"] + argv, None
