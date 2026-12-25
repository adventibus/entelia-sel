"""The Sandbox's runtimes (docs/spec/proposals/sandbox-runtime-lifecycle.md).

A runtime is **persistent**: it has an ``id`` chosen and committed by the Sandbox before any
external effect. Every operation is idempotent by that id, so a retry or a replacement Worker
reaches the same runtime:

- ``ensure(id, attached)`` creates the runtime (the scope copied in, with a manifest) or finds it;
  it returns whether it created it;
- ``exec(id, argv, rel, attached)`` refreshes the copy from the storage, runs in the runtime's
  ``/work/<rel>``, then writes the run's changes back (``rw`` only; attachment);
- ``dispose(id)`` removes the runtime if it is there.

``run(argv, attached)`` is the one-shot form: a throwaway copy, nothing written back.

Drivers:

- ``LocalRuntime`` (``process``): **not** an isolation boundary;
- ``BwrapRuntime`` (``bwrap``): H_S on Linux;
- ``ContainerRuntime`` (``container``): Docker-compatible, also an isolation boundary.

The Worker's ``sandbox_root`` holds the runtimes' directories (security.md §5)."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from entelia_std import effects
from entelia_std import runtime as activation
from entelia_std.process import process_identity

from . import bounded
from .attachment import NotAttachable, filesystem_source, materialize, refresh, unwritten, write_back

ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
CALL = "ENTELIA_CALL"  # in the environment of everything an invocation starts: its call_id, to find it again
ID = re.compile(r"^[a-z0-9][a-z0-9-]{7,63}$")


def env() -> dict[str, str]:
    call_id = effects.current_call_id()
    return {**ENV, **({CALL: call_id} if call_id else {})}


def _out(code: int, stdout: str, stderr: str) -> dict:
    return {"exit": code, "stdout": stdout[-8192:], "stderr": stderr[-8192:]}


class LocalRuntime:
    isolated = False

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.timeout_s = float(cfg.get("sandbox_timeout_s", 30))
        self.max_bytes = int(cfg.get("sandbox_copy_max_bytes", 64 * 2**20))
        self.root = Path(cfg.get("sandbox_root") or Path(tempfile.gettempdir()) / "entelia-sandboxes")

    def source(self, attached: dict | None) -> Path | None:
        """The attached filesystem scope's physical directory, if it is inside its resource."""
        try:
            return filesystem_source(self.cfg, attached or {})
        except NotAttachable:
            return None

    # -- one process ------------------------------------------------------------------------------

    def command(self, work: str, argv: list[str], rel: str = "") -> tuple[list[str], str | None]:
        return argv, os.path.join(work, rel)

    def _spawn(self, work: str, argv: list[str], rel: str) -> dict:
        activation.activation_live()  # H_NR 3, again right before the process starts (finding #3)
        command, cwd = self.command(work, argv, rel)
        try:  # the output read as it comes, its tail kept (finding #10)
            code, out, err = bounded.run(command, self.timeout_s, cwd=cwd, env=env(), start_new_session=True,
                                         on_timeout=_end_group, after=_end_group)  # nothing outlives it
        except OSError as e:
            return _out(-1, "", str(e))
        if code is None:
            return _out(-1, out, err + f"\nkilled after {self.timeout_s}s")
        return _out(code, out, err)

    def run(self, argv: list[str], attached: dict | None, tag: Any = None) -> dict:
        """One-shot: a throwaway copy, nothing written back. ``NotAttachable`` before running."""
        with tempfile.TemporaryDirectory(prefix="entelia-sandbox-") as scratch:
            if attached is not None:
                materialize(self.cfg, attached, scratch, self.max_bytes)
            return self._spawn(scratch, argv, "")

    # -- a persistent runtime -------------------------------------------------------------------

    def _home(self, rid: str) -> Path:
        if not isinstance(rid, str) or not ID.match(rid):
            raise NotAttachable(f"not a runtime id: {rid!r}")
        return self.root / rid

    def work(self, rid: str) -> Path:
        return self._home(rid) / "work"

    def ensure(self, rid: str, attached: dict) -> bool:
        """The runtime ``rid``, created with the scope copied in if absent; True if created here."""
        home = self._home(rid)
        if (home / "ready").exists():
            self.start(rid)
            return False
        shutil.rmtree(home, ignore_errors=True)  # a creation that did not finish
        (home / "work").mkdir(parents=True)
        # this creation's own mark: a runtime id repeats across deployments (it comes from the
        # executor's identity), so whatever the driver makes for it is named by this too
        (home / "token").write_text(secrets.token_hex(6))
        materialize(self.cfg, attached, str(home / "work"), self.max_bytes, manifest=str(home / "manifest.json"))
        self.prepare(home / "work")
        self.start(rid)
        (home / "ready").write_text("")
        return True

    def prepare(self, work: Path) -> None:
        """The driver's preparation of a runtime's files."""

    def start(self, rid: str) -> None:
        """The driver's start of an existing runtime (a container's process, for one)."""

    def exec(self, rid: str, argv: list[str], rel: str, attached: dict, tag: Any = None) -> dict:
        """One command in the runtime, with the storage's changes pulled in before it and its own
        written back after it (``rw``). ``NotAttachable`` before running if the storage is out."""
        home = self._home(rid)
        if not (home / "ready").exists():
            raise NotAttachable(f"no runtime {rid!r} here")
        if rel and (rel.startswith("/") or ".." in rel.split("/")):
            raise NotAttachable(f"not a directory of the scope: {rel!r}")
        manifest = str(home / "manifest.json")
        pulled = refresh(self.cfg, attached, str(home / "work"), manifest, self.max_bytes)
        (home / "work" / rel).mkdir(parents=True, exist_ok=True)
        self.prepare(home / "work")
        out = self.run_in(rid, argv, rel, tag)
        # finding #3 (H_NR 3): a command can outlive its activation (a lease expired or a right
        # revoked while it ran). Its changes then stay in the runtime and are not written to the
        # shared storage by this Worker, which may already have been replaced: ActivationOver
        # makes the call uncertain, never repeated.
        activation.activation_live()
        try:
            synced = write_back(self.cfg, attached, str(home / "work"), manifest)
        except NotAttachable as e:  # the command ran; its effect on the storage is unknown
            return {**out, "synced": None, "sync_error": str(e)}
        conflicts = sorted(set(pulled["conflicts"]) | set(synced["conflicts"]))
        return {**out, "pulled": pulled["pulled"], "conflicts": conflicts,
                "synced": {"written": synced["written"], "deleted": synced["deleted"],
                           **({"not_deleted": synced["not_deleted"]} if "not_deleted" in synced else {})}}

    def run_in(self, rid: str, argv: list[str], rel: str, tag: Any = None) -> dict:
        return self._spawn(str(self.work(rid)), argv, rel)

    # -- asynchronous runs (start, poll, cancel) --------------------------------------------------

    def _run_dir(self, rid: str, run: str) -> Path:
        if not isinstance(run, str) or not ID.match(run):
            raise NotAttachable(f"not a run id: {run!r}")
        return self._home(rid) / "runs" / run

    def launch_command(self, rid: str, run: str, argv: list[str], rel: str) -> tuple[list[str], str | None]:
        return self.command(str(self.work(rid)), argv, rel)

    RUNS_KEPT = 256  # finished runs whose directory is kept (finding #10: runtime files bounded)

    def _prune_runs(self, runs: Path) -> None:
        """The oldest finished runs (``result.json`` written: answered) beyond ``RUNS_KEPT`` lose
        their directory; a poll of one then answers ``unknown``. A removed run is never started
        again: its id would come only from repeating an old intent, which H_NR 2 and 4 exclude."""
        done = sorted((d for d in runs.iterdir() if (d / "result.json").exists()), key=lambda d: d.stat().st_mtime)
        for d in done[:-self.RUNS_KEPT] if len(done) > self.RUNS_KEPT else []:
            shutil.rmtree(d, ignore_errors=True)

    def launch(self, rid: str, run: str, argv: list[str], rel: str, attached: dict) -> bool:
        """Start ``run`` in the runtime, detached, after pulling the storage's changes in; True if
        started here, False if it was already (idempotent by run id). ``NotAttachable`` before
        anything runs."""
        home = self._home(rid)
        if not (home / "ready").exists():
            raise NotAttachable(f"no runtime {rid!r} here")
        if rel and (rel.startswith("/") or ".." in rel.split("/")):
            raise NotAttachable(f"not a directory of the scope: {rel!r}")
        d = self._run_dir(rid, run)
        d.parent.mkdir(exist_ok=True)
        self._prune_runs(d.parent)
        try:
            d.mkdir()
        except FileExistsError:
            return False
        refresh(self.cfg, attached, str(home / "work"), str(home / "manifest.json"), self.max_bytes)
        (home / "work" / rel).mkdir(parents=True, exist_ok=True)
        self.prepare(home / "work")
        command, cwd = self.launch_command(rid, run, argv, rel)
        limit = str(float(self.cfg.get("sandbox_async_timeout_s", 3600)))
        activation.activation_live()  # H_NR 3, again right before the process starts (finding #3)
        p = subprocess.Popen([sys.executable, "-m", "entelia_sandbox.waiter", str(d), limit, "--", *command], cwd=cwd,
                             env={**env(), "PYTHONPATH": os.pathsep.join(sys.path)}, start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # the run's identity: its waiter's pid, with the host's boot and the process's start, so that
        # a pid reused by another process (after a restart, or a long pause) is never taken for it
        (d / "identity").write_text(json.dumps({"pid": p.pid, "id": process_identity(p.pid)}))
        (d / "pid").write_text(str(p.pid))
        return True

    def _waiter(self, d: Path) -> int | None:
        """The run's waiter's pid if that very process is still there, else None."""
        try:
            known = json.loads((d / "identity").read_text())
            pid = int(known["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        try:  # the launching Worker's own child: reaped here, else it stays a zombie that looks alive
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return None
        except ChildProcessError:  # another Worker's (or one before a replacement): not ours to reap
            pass
        now = process_identity(pid)
        return pid if now is not None and now == known.get("id") else None

    def _alive(self, d: Path) -> bool:
        return self._waiter(d) is not None and not (d / "exit").exists()

    def poll(self, rid: str, run: str, attached: dict) -> dict:
        """``{status: running}``; or the run's end, written back once (``rw``):
        ``{status: exited | cancelled, exit, stdout, stderr, synced, conflicts}``; ``{status: lost}``
        when its waiter is gone without an exit (the host restarted): its effects are unknown."""
        d = self._run_dir(rid, run)
        if not d.exists():
            return {"status": "unknown"}
        if (d / "result.json").exists():
            return json.loads((d / "result.json").read_text())
        if self._alive(d):
            return {"status": "running"}
        cancelled = (d / "cancelled").exists()
        if not (d / "exit").exists() and not cancelled:
            return {"status": "lost"}
        code = int((d / "exit").read_text()) if (d / "exit").exists() else -9
        text = lambda n: (d / n).read_text(errors="replace") if (d / n).exists() else ""  # noqa: E731
        out = _out(code, text("stdout"), text("stderr"))
        home = self._home(rid)
        activation.activation_live()  # as in exec: no write-back once the activation has ended
        try:
            synced = write_back(self.cfg, attached, str(home / "work"), str(home / "manifest.json"))
        except NotAttachable as e:
            return {"status": "cancelled" if cancelled else "exited", **out, "synced": None, "sync_error": str(e)}
        result = {"status": "cancelled" if cancelled else "exited", **out, "conflicts": synced["conflicts"],
                  "synced": {"written": synced["written"], "deleted": synced["deleted"],
                           **({"not_deleted": synced["not_deleted"]} if "not_deleted" in synced else {})}}
        tmp = d / "result.part"
        tmp.write_text(json.dumps(result))
        os.replace(tmp, d / "result.json")
        return result

    def cancel(self, rid: str, run: str) -> bool:
        """Stop ``run``: True if it was running (it may have had effects), False if it had ended."""
        d = self._run_dir(rid, run)
        if not d.exists() or not self._alive(d):
            return False
        (d / "cancelled").write_text("")
        self.kill_run(rid, run, d)
        return True

    def kill_run(self, rid: str, run: str, d: Path) -> None:
        pid = self._waiter(d)  # only the run's own waiter, checked by identity, never a bare pid
        if pid is None:
            return
        try:  # its whole session: while any member lives, the kernel never gives its id to another
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass

    def dispose(self, rid: str) -> bool:
        home = self._home(rid)
        if not home.exists():
            return False
        runs = home / "runs"
        for d in sorted(runs.iterdir()) if runs.is_dir() else []:  # started runs end with it
            self.cancel(rid, d.name)
        self.stop(rid)
        shutil.rmtree(home)
        return True

    def stop(self, rid: str) -> None:
        """The driver's removal of a runtime's processes."""

    def unwritten(self, rid: str) -> bool:
        """A lost command's changes stay in the runtime's copy, and the next command's write-back takes
        them along."""
        home = self._home(rid)
        return (home / "ready").exists() and unwritten(str(home / "work"), str(home / "manifest.json"))

    def ended(self, rid: str, call_id: str) -> bool | None:
        """Whether every process of the call is proven ended. Here it never is: without isolation a
        command can leave a process behind that nothing connects to it."""
        return None


class BwrapRuntime(LocalRuntime):
    """Every namespace unshared (no network, no host processes), system directories read-only,
    nothing of the host's files but those, the runtime's copy at ``/work`` and a private ``/tmp``;
    the process dies with the Worker."""

    isolated = True

    def command(self, work: str, argv: list[str], rel: str = "") -> tuple[list[str], str | None]:
        args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
                "--ro-bind", "/usr", "/usr", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
                "--bind", work, "/work", "--chdir", "/work/" + rel]
        for link in ("bin", "lib", "lib64", "sbin"):
            if Path(f"/{link}").is_symlink():
                args += ["--symlink", os.readlink(f"/{link}"), f"/{link}"]
        return args + ["--setenv", "PATH", "/usr/bin:/bin", "--"] + argv, None


    def ended(self, rid: str, call_id: str) -> bool | None:
        """Every process of a command is in the pid namespace of its own ``bwrap``, whose environment
        names the call: with no such ``bwrap`` left, the namespace and everything in it is gone."""
        mark = f"{CALL}={call_id}".encode()
        for p in Path("/proc").iterdir():
            if not p.name.isdigit():
                continue
            try:
                if mark in (p / "environ").read_bytes().split(b"\0"):
                    return False
            except PermissionError:
                try:
                    if (p / "comm").read_text().strip() == "bwrap":
                        return None  # one we may not look at
                except OSError:
                    continue
            except OSError:
                continue  # it ended meanwhile
        return True


class ContainerRuntime(LocalRuntime):
    """A container through a Docker-compatible CLI, with no network, a read-only root, every
    capability dropped, no new privileges, process and memory limits, an unprivileged user, the copy
    at ``/work`` and a private ``/tmp``. A one-shot run is a container removed when it ends; a
    persistent runtime is a named container ``entelia-sbx-<id>`` kept running, and commands run in
    it with ``exec`` under a time limit enforced inside it.

    Configuration: ``sandbox_image`` (default ``alpine:3``), ``sandbox_container_cli`` (default
    ``docker``). Without the CLI or the image the run fails with an error answer, never on the
    host."""

    isolated = True
    def limits(self) -> list[str]:
        # the Worker's own unprivileged user owns the copy; never root (then nobody: 65534)
        user = f"{os.getuid()}:{os.getgid()}" if os.getuid() != 0 else "65534:65534"
        return ["--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--pids-limit", "128", "--memory", "512m", "--user", user, "--tmpfs", "/tmp"]

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__(cfg)
        self.image = str(cfg.get("sandbox_image", "alpine:3"))
        self.cli = str(cfg.get("sandbox_container_cli", "docker"))

    def prepare(self, work: Path) -> None:
        if os.getuid() == 0:  # the container runs as nobody: it must be able to write the copy
            for root, dirs, files in os.walk(work):
                for n in dirs + files:
                    p = Path(root) / n
                    if not p.is_symlink():
                        p.chmod(0o777 if p.is_dir() else 0o666)
            work.chmod(0o777)

    def command(self, work: str, argv: list[str], rel: str = "") -> tuple[list[str], str | None]:
        self.prepare(Path(work))
        return [self.cli, "run", "--rm", *self.limits(), "-v", f"{work}:/work", "-w", "/work/" + rel,
                "--env", "PATH=/usr/bin:/bin", self.image, *argv], None

    def name(self, rid: str) -> str:
        """The container of this runtime home: the id and the home's creation mark, so another
        deployment's container for the same id (its files gone) is never taken for it."""
        token = self._home(rid) / "token"
        mark = token.read_text().strip() if token.exists() else ""
        return f"entelia-sbx-{rid}-{mark}" if mark else f"entelia-sbx-{rid}"

    def _cli(self, *args: str) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([self.cli, *args], capture_output=True, text=True, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise NotAttachable(f"container runtime: {e}") from None

    def start(self, rid: str) -> None:
        state = self._cli("inspect", "-f", "{{.State.Running}}", self.name(rid))
        if state.returncode == 0 and state.stdout.strip() == "true":
            return
        if state.returncode == 0:
            r = self._cli("start", self.name(rid))
        else:
            r = self._cli("run", "-d", "--name", self.name(rid), "--label", f"entelia.sandbox.root={self.root}",
                          *self.limits(), "-v", f"{self.work(rid)}:/work",
                          "-w", "/work", "--env", "PATH=/usr/bin:/bin", self.image, "sleep", "2147483647")
        if r.returncode != 0:
            raise NotAttachable(f"container runtime: {r.stderr.strip()[:300]}")

    def run_in(self, rid: str, argv: list[str], rel: str, tag: Any = None) -> dict:
        activation.activation_live()  # H_NR 3, again right before the process starts (finding #3)
        limit = str(max(1, int(self.timeout_s)))
        try:  # the output read as it comes, its tail kept (finding #10)
            code, out, err = bounded.run([self.cli, "exec", "-w", "/work/" + rel, self.name(rid), "timeout", "-s",
                                          "KILL", limit, *argv], self.timeout_s + 30)
        except OSError as e:
            return _out(-1, "", str(e))
        return _out(-1, out, err + "\nthe container runtime did not answer") if code is None else _out(code, out, err)

    def stop(self, rid: str) -> None:
        self._cli("rm", "-f", self.name(rid))

    def ended(self, rid: str, call_id: str) -> bool | None:
        """A stopped or removed container runs nothing. In a running one, a command may go on
        after its client."""
        try:
            got = self._cli("ps", "-q", "--filter", f"name=^{self.name(rid)}$")
        except NotAttachable:
            return None
        return True if got.returncode == 0 and not got.stdout.strip() else None

    def launch_command(self, rid: str, run: str, argv: list[str], rel: str) -> tuple[list[str], str | None]:
        # its own process group inside the container, its leader's pid in the container's /tmp (not
        # in /work: that is written back), so a cancel can reach it there
        limit = str(max(1, int(float(self.cfg.get("sandbox_async_timeout_s", 3600)))))
        # its pid with its start time (field 22 of /proc/<pid>/stat): a cancel kills that process's
        # group only if the process there is still the same one
        return [self.cli, "exec", "-w", "/work/" + rel, self.name(rid), "setsid", "sh", "-c",
                f'echo "$$ $(cut -d" " -f22 /proc/$$/stat)" > /tmp/entelia-run-{run}; '
                f'exec timeout -s KILL {limit} "$@"', "sh", *argv], None

    def kill_run(self, rid: str, run: str, d: Path) -> None:
        self._cli("exec", self.name(rid), "sh", "-c",
                  f'set -- $(cat /tmp/entelia-run-{run}); '
                  f'[ -n "$1" ] && [ "$(cut -d" " -f22 /proc/$1/stat 2>/dev/null)" = "$2" ] && kill -KILL -"$1"')
        super().kill_run(rid, run, d)


def _end_group(p: Any) -> None:
    """A synchronous command's whole process group ended: on its time limit, and after it returns
    (what it started in the background does not outlive it; F.3 audit)."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:  # nothing left of it
        pass


DRIVERS = {
    "process": "entelia_sandbox.runtimes:LocalRuntime",
    "bwrap": "entelia_sandbox.runtimes:BwrapRuntime",
    "container": "entelia_sandbox.runtimes:ContainerRuntime",
}
