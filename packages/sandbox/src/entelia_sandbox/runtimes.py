"""The Sandbox's local runtimes. Each run gets a scratch copy of the attached scope: links are
copied as links, never followed, and a scope whose physical directory lies outside its resource is
not attached. Changes are not written back (a persistent runtime with the Workspace attached is
M2-D, sel-target.md §12). ``LocalRuntime`` is not an isolation boundary; ``BwrapRuntime`` is
(H_S on Linux, security.md §5)."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .attachment import NotAttachable, filesystem_source, materialize

ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


class LocalRuntime:
    isolated = False

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.timeout_s = float(cfg.get("sandbox_timeout_s", 30))
        self.max_bytes = int(cfg.get("sandbox_copy_max_bytes", 64 * 2**20))

    def source(self, attached: dict | None) -> Path | None:
        """The attached filesystem scope's physical directory, if it is inside its resource."""
        try:
            return filesystem_source(self.cfg, attached or {})
        except NotAttachable:
            return None

    def command(self, scratch: str, argv: list[str]) -> tuple[list[str], str | None]:
        return argv, scratch

    def run(self, argv: list[str], attached: dict | None, tag: Any = None) -> dict:
        """Raises ``NotAttachable`` before running when the attachment cannot be materialized."""
        with tempfile.TemporaryDirectory(prefix="entelia-sandbox-") as scratch:
            if attached is not None:
                materialize(self.cfg, attached, scratch, self.max_bytes)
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


class ContainerRuntime(LocalRuntime):
    """A container per run (production.md C3), through a Docker-compatible CLI: no network, a
    read-only root, every capability dropped, no new privileges, a process and memory limit, the
    scratch copy at ``/work`` and a private ``/tmp``; removed when the run ends. Configuration:
    ``sandbox_image`` (default ``alpine:3``), ``sandbox_container_cli`` (default ``docker``).
    Without the CLI or the image the run fails with an error answer: never a host fallback."""

    isolated = True

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__(cfg)
        self.image = str(cfg.get("sandbox_image", "alpine:3"))
        self.cli = str(cfg.get("sandbox_container_cli", "docker"))

    def command(self, scratch: str, argv: list[str]) -> tuple[list[str], str | None]:
        os.chmod(scratch, 0o777)  # the container's user writes its scratch copy
        return [self.cli, "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--pids-limit", "128", "--memory", "512m",
                "--user", "65534:65534", "--tmpfs", "/tmp", "-v", f"{scratch}:/work", "-w", "/work",
                "--env", "PATH=/usr/bin:/bin", self.image, *argv], None
