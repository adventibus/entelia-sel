"""The Sandbox's runtime backends (sandbox.md II §8, version 3).

A runtime is a directory ``<sandbox_root>/<cid>`` on the Worker's host: ``token`` (this creation's mark, so the
backend ID ``<cid>.<token>`` changes when the runtime is made again), ``generation``, ``ready`` (written last: a home
without it is a creation that did not finish, and counts as absent), ``work/`` (the files: the attached scope's copy,
or a standalone runtime's own), ``manifest.json`` (``copy``: each file as last agreed with the storage) and
``runs/<run>`` (background runs). Data kept on release (standalone, ``policy.data: kept``) is moved to
``<sandbox_root>/kept/<cid>-g<generation>``, where no later ``ensure`` removes it.

Each operation is one step of the Sandbox: ``refresh`` pulls, ``exec`` and ``launch`` run, ``poll`` reads,
``write_back`` writes back, ``dispose`` removes and reports what it can prove (``release``: Local the home only,
bwrap each command's processes, a container its absence observed).

Drivers:

- ``LocalRuntime`` (``process``): **no** isolation; runs as the Worker's user and sees the host;
- ``BwrapRuntime`` (``bwrap``): every namespace unshared (Linux), read-only system directories, the files at ``/work``;
- ``ContainerRuntime`` (``container``): a Docker-compatible container kept running, ``exec`` per command.

The limits a command runs under come from the Sandbox's committed policy (``policy``), never from the Worker's
configuration; the Worker's configuration says only where things are (``sandbox_root``, the image, the CLI)."""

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
import time
from pathlib import Path
from typing import Any

from entelia_std import effects
from entelia_std import runtime as activation
from entelia_std.process import process_identity
from entelia_std.tool import NotSent, Unknown

from . import bounded
from . import attachment as storage
from .attachment import NotAttachable, materialize, refresh, unwritten, write_back
from .backend import Gone, NotWritten, Unsupported, UnknownRun

ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
CALL = "ENTELIA_CALL"  # in the environment of everything an invocation starts: its call_id, to find it again
ID = re.compile(r"^[a-z0-9][a-z0-9-]{7,63}$")
DEFAULTS = {"command_s": 30, "background_s": 3600, "parallel": 8, "output_bytes": bounded.TAIL, "copy_bytes": 64 * 2**20}
WORKER_LIMITS = ["command_s", "background_s", "parallel", "output_bytes", "copy_bytes"]  # kept by the Worker's code


def command_env(extra: dict) -> dict[str, str]:
    """The fixed base, the call's name, and the request's own variables (which cannot name the call)."""
    call_id = effects.current_call_id()
    return {**ENV, **extra, **({CALL: call_id} if call_id else {})}


def _empty() -> dict:
    return bounded.output(b"", 0)


class LocalRuntime:
    ABILITIES = {"isolation": "none", "connections": ["copy"], "modes": ["standalone", "r", "rw"], "proves_ended": "never",
                 "background": True, "suspend": False, "release": "home", "network": "open", "mount": None,
                 "enforces": WORKER_LIMITS, "defaults": {**DEFAULTS, "isolation": "none", "network": "open"}}

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.root = Path(cfg.get("sandbox_root") or Path(tempfile.gettempdir()) / "entelia-sandboxes")

    @classmethod
    def describe(cls) -> dict:
        return json.loads(json.dumps(cls.ABILITIES))

    def installed(self) -> None:
        """Nothing beyond Python is needed."""

    # -- a runtime's home -------------------------------------------------------------------------

    def _home(self, cid: str) -> Path:
        if not isinstance(cid, str) or not ID.match(cid):
            raise Gone(f"not a runtime id: {cid!r}")
        return self.root / cid

    def _bid(self, home: Path) -> str:
        return f"{home.name}.{(home / 'token').read_text().strip()}"

    def _reach(self, bid: str) -> Path:
        """The home of the runtime ``bid``, if that very runtime is there."""
        cid, _, token = str(bid).partition(".")
        home = self._home(cid)
        if not (home / "ready").exists() or (home / "token").read_text().strip() != token:
            raise Gone(f"the runtime {bid!r} is not here")
        return home

    def work(self, bid: str) -> Path:
        return self._reach(bid) / "work"

    def lookup(self, cid: str) -> str | None:
        home = self._home(cid)
        return self._bid(home) if (home / "ready").exists() else None

    def ensure(self, cid: str, generation: int, attachment: dict | None, policy: dict, create: bool) -> dict | None:
        home = self._home(cid)
        if (home / "ready").exists():
            resumed = self.start(cid, policy)
            return {"backend_id": self._bid(home), "found": "resumed" if resumed else "reused"}
        if not create:
            return None
        shutil.rmtree(home, ignore_errors=True)  # a creation that did not finish
        (home / "work").mkdir(parents=True)
        (home / "token").write_text(secrets.token_hex(6))
        (home / "generation").write_text(str(generation))
        if attachment is not None:
            materialize(self.cfg, attachment, str(home / "work"), int(policy["copy_bytes"]), str(home / "manifest.json"))
        self.prepare(home / "work")
        self.start(cid, policy)
        (home / "ready").write_text("")
        return {"backend_id": self._bid(home), "found": "created"}

    def prepare(self, work: Path) -> None:
        """The driver's preparation of a runtime's files."""

    def start(self, cid: str, policy: dict) -> bool:
        """The driver's start of an existing runtime; True if it was stopped and is resumed now."""
        return False

    # -- one command --------------------------------------------------------------------------------

    def command(self, work: str, argv: list[str], rel: str, env: dict) -> tuple[list[str], str | None, dict]:
        """``(command, cwd, environment of the process started)``."""
        return argv, os.path.join(work, rel), env

    def _rel(self, rel: str) -> str:
        if rel and (rel.startswith("/") or ".." in rel.split("/")):
            raise NotAttachable(f"not a directory of the runtime: {rel!r}", "cwd")
        return rel

    def refresh(self, bid: str, attachment: dict, policy: dict) -> dict:
        """The storage's changes pulled into the copy (attachment.md §6): ``{pulled, conflicts, complete}``;
        ``NotAttachable`` when the storage cannot be used (nothing ran)."""
        home = self._reach(bid)
        return refresh(self.cfg, attachment, str(home / "work"), str(home / "manifest.json"), int(policy["copy_bytes"]))

    def exec(self, bid: str, argv: list[str], rel: str, env: dict, timeout_s: float, policy: dict) -> dict:
        """One command, and nothing else: no pull before it, no write-back after it (the Sandbox's own steps).
        ``NotAttachable`` before running; ``Unknown`` if its end is not known."""
        home, rel = self._reach(bid), self._rel(rel)
        (home / "work" / rel).mkdir(parents=True, exist_ok=True)
        self.prepare(home / "work")
        return self.run_in(bid, argv, rel, command_env(env), timeout_s, policy)

    def write_back(self, bid: str, attachment: dict, tag: str | None) -> dict | None:
        """The copy's changes since the manifest, written back conditionally (``rw``; else None). The storage is
        reached first: a failure there has written nothing (``NotWritten``); a failure after it may have written
        some (``Unknown``), and the next write-back finishes it (convergent)."""
        if attachment["scope"]["mode"] != "rw":
            return None
        home = self._reach(bid)
        try:
            storage.scope(self.cfg, attachment)
        except Exception as e:  # noqa: BLE001 — not reached, nothing written
            raise NotWritten(f"write-back: {type(e).__name__}: {e}"[:300]) from None
        activation.activation_live()  # finding #3: an ended activation writes nothing back
        try:
            synced = write_back(self.cfg, attachment, str(home / "work"), str(home / "manifest.json"), tag)
        except Exception as e:  # noqa: BLE001 — a write may have landed
            raise Unknown(f"write-back: {type(e).__name__}: {e}"[:300]) from None
        return {k: synced[k] for k in ("written", "deleted", "not_deleted", "conflicts", "complete")}

    def run_in(self, bid: str, argv: list[str], rel: str, env: dict, timeout_s: float, policy: dict) -> dict:
        activation.activation_live()  # H_NR 3, again right before the process starts (finding #3)
        command, cwd, penv = self.command(str(self.work(bid)), argv, rel, env)
        try:  # the output read as it comes, its tail kept (finding #10)
            code, out, err = bounded.run(command, float(timeout_s), int(policy["output_bytes"]), cwd=cwd, env=penv,
                                         start_new_session=True, on_timeout=_end_group, after=_end_group)
        except (FileNotFoundError, PermissionError) as e:  # the command itself: as a shell says it, it ran and failed
            if command is not argv:
                raise NotSent(f"the runtime cannot start: {e}") from None
            text = str(e).encode()
            return {"exit": 127 if isinstance(e, FileNotFoundError) else 126, "timed_out": False, "stdout": _empty(),
                    "stderr": bounded.output(text, len(text))}
        except OSError as e:
            raise NotSent(f"the runtime cannot start: {e}") from None
        return {"exit": code, "timed_out": code is None, "stdout": out, "stderr": err}

    # -- background runs (start, poll, cancel) --------------------------------------------------------

    def _run_dir(self, bid: str, run: str) -> Path:
        if not isinstance(run, str) or not ID.match(run):
            raise UnknownRun(run)
        return self._reach(bid) / "runs" / run

    def launch_command(self, bid: str, run: str, argv: list[str], rel: str, env: dict,
                       timeout_s: float) -> tuple[list[str], str | None, dict]:
        return self.command(str(self.work(bid)), argv, rel, env)

    RUNS_KEPT = 256  # finished runs whose directory is kept (finding #10: runtime files bounded)

    def _prune_runs(self, runs: Path) -> None:
        """The oldest finished runs (``result.json`` written: answered) beyond ``RUNS_KEPT`` lose their directory; a
        poll of one then answers ``unknown_run``. A removed run is never started again: its id comes only from an
        intent, which is never repeated (H_NR)."""
        done = sorted((d for d in runs.iterdir() if (d / "result.json").exists()), key=lambda d: d.stat().st_mtime)
        for d in done[:-self.RUNS_KEPT] if len(done) > self.RUNS_KEPT else []:
            shutil.rmtree(d, ignore_errors=True)

    def launch(self, bid: str, run: str, argv: list[str], rel: str, env: dict, timeout_s: float, policy: dict) -> bool:
        home, rel = self._reach(bid), self._rel(rel)
        d = self._run_dir(bid, run)
        d.parent.mkdir(exist_ok=True)
        self._prune_runs(d.parent)
        try:
            d.mkdir()
        except FileExistsError:
            return False
        (home / "work" / rel).mkdir(parents=True, exist_ok=True)
        self.prepare(home / "work")
        command, cwd, penv = self.launch_command(bid, run, argv, rel, command_env(env), timeout_s)
        activation.activation_live()  # H_NR 3, again right before the process starts (finding #3)
        p = subprocess.Popen([sys.executable, "-m", "entelia_sandbox.waiter", str(d), str(float(timeout_s)),
                              str(int(policy["output_bytes"])), "--", *command], cwd=cwd,
                             env={**penv, "PYTHONPATH": os.pathsep.join(sys.path)}, start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # the run's identity: its waiter's pid, with the host's boot and the process's start, so that a pid reused
        # by another process (after a restart, or a long pause) is never taken for it
        (d / "identity").write_text(json.dumps({"pid": p.pid, "id": process_identity(p.pid)}))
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

    def alive(self, bid: str, run: str) -> bool:
        d = self._run_dir(bid, run)
        return d.exists() and self._alive(d)

    def poll(self, bid: str, run: str) -> dict:
        """A read: ``{status: running}``; the run's end (``exited`` or ``cancelled``, with its output), or the result
        kept for it; ``{status: lost}`` when its waiter is gone without an end (the host restarted)."""
        d = self._run_dir(bid, run)
        if not d.exists():
            raise UnknownRun(run)
        if (d / "result.json").exists():
            return json.loads((d / "result.json").read_text())
        if self._alive(d):
            return {"status": "running"}
        cancelled = (d / "cancelled").exists()
        if not (d / "exit").exists() and not cancelled:
            return {"status": "lost"}
        try:
            end = json.loads((d / "exit").read_text())
        except (OSError, ValueError):
            end = {"exit": -9, "timed_out": False, "stdout": _empty(), "stderr": _empty()}
        return {"status": "cancelled" if cancelled else "exited", **end}

    def keep_result(self, bid: str, run: str, result: dict) -> None:
        """The synced result, beside the run (it then counts as finished for ``RUNS_KEPT``)."""
        d = self._run_dir(bid, run)
        if d.exists():
            tmp = d / "result.part"
            tmp.write_text(json.dumps(result))
            os.replace(tmp, d / "result.json")

    def cancel(self, bid: str, run: str) -> bool:
        d = self._run_dir(bid, run)
        if not d.exists() or not self._alive(d):
            return False
        (d / "cancelled").write_text("")
        self.kill_run(bid, run, d)
        return True

    def kill_run(self, bid: str, run: str, d: Path) -> None:
        pid = self._waiter(d)  # only the run's own waiter, checked by identity, never a bare pid
        if pid is None:
            return
        try:  # its whole session: while any member lives, the kernel never gives its id to another
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass

    def run_ended(self, bid: str, run: str) -> bool | None:
        """Never provable here: without isolation a command can leave a process behind that nothing connects to it."""
        return None

    def suspend(self, bid: str) -> None:
        raise Unsupported("this driver cannot suspend a runtime")

    def dispose(self, cid: str, keep_data: bool = False, call_ids: list[str] | tuple = ()) -> dict:
        """Kills every known run's group, has the driver remove the runtime (``remove``: a container raises
        ``Unknown`` unless observed absent, and the home is then untouched), moves the files aside (``keep_data``) and
        removes the home, then checks it absent. Two facts: ``processes`` (``proven``) and ``home``."""
        cid = str(cid).partition(".")[0]
        home, data = self._home(cid), None
        kept = sorted((self.root / "kept").glob(f"{cid}-g*")) if keep_data else []
        if home.exists():
            runs = home / "runs"
            for d in sorted(runs.iterdir()) if runs.is_dir() else []:  # started runs end with it
                if self._waiter(d) is not None:
                    (d / "cancelled").write_text("")
                    self.kill_run("", d.name, d)
            self.remove(cid)
            if keep_data and (home / "work").is_dir():
                gen = (home / "generation").read_text().strip() if (home / "generation").exists() else "0"
                to = self.root / "kept" / f"{cid}-g{gen}"
                to.parent.mkdir(parents=True, exist_ok=True)
                if not to.exists():
                    os.replace(home / "work", to)
                kept = [to]
            shutil.rmtree(home, ignore_errors=True)
        if kept:
            data = str(kept[-1])
        there = home.exists()
        return {"processes": self.proven(cid, list(call_ids)),
                "home": None if there else "kept" if data else "deleted", "data": data}

    def remove(self, cid: str) -> None:
        """The driver's removal of a runtime's processes, before its home goes."""

    def proven(self, cid: str, call_ids: list[str]) -> str:
        """Whether every process of the runtime is proven ended: here never (an escaped process leaves no trace)."""
        return "unconfirmed"

    def unwritten(self, bid: str, attachment: dict | None) -> bool:
        """A lost command's changes stay in the runtime's copy, and the next write-back takes them along."""
        try:
            home = self._reach(bid)
        except Gone:
            return False
        return attachment is not None and unwritten(str(home / "work"), str(home / "manifest.json"), attachment)

    def ended(self, bid: str, call_id: str) -> bool | None:
        """Whether every process of the call is proven ended. Here it never is."""
        return None


class BwrapRuntime(LocalRuntime):
    """Every namespace unshared (no network, no host processes), system directories read-only, nothing of the host's
    files but those, the runtime's files at ``/work`` and a private ``/tmp``; the process dies with its parent."""

    ABILITIES = {**LocalRuntime.ABILITIES, "isolation": "namespaces", "proves_ended": "always", "network": "none",
                 "release": "per_command", "mount": "/work", "defaults": {**DEFAULTS, "isolation": "namespaces", "network": "none"}}

    def installed(self) -> None:
        if shutil.which("bwrap") is None:
            raise activation.NotHere("this Worker has no bubblewrap")

    def command(self, work: str, argv: list[str], rel: str, env: dict) -> tuple[list[str], str | None, dict]:
        args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
                "--ro-bind", "/usr", "/usr", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
                "--bind", work, "/work", "--chdir", "/work/" + rel]
        for link in ("bin", "lib", "lib64", "sbin"):
            if Path(f"/{link}").is_symlink():
                args += ["--symlink", os.readlink(f"/{link}"), f"/{link}"]
        for k, v in env.items():
            if k != CALL:
                args += ["--setenv", k, v]
        return args + ["--"] + argv, None, env  # bwrap's own environment names the call (``ended``)

    def run_ended(self, bid: str, run: str) -> bool | None:
        """A background command's ``bwrap`` dies with its waiter, and its pid namespace with it."""
        d = self._run_dir(bid, run)
        return d.exists() and self._waiter(d) is None

    def ended(self, bid: str, call_id: str) -> bool | None:
        """Every process of a command is in the pid namespace of its own ``bwrap``, whose environment names the
        call: with no such ``bwrap`` left, the namespace and everything in it is gone."""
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

    def proven(self, cid: str, call_ids: list[str]) -> str:
        """Ended once no ``bwrap`` of any of the runtime's commands is left: each command's pid namespace is gone."""
        return "ended" if all(self.ended("", c) is True for c in call_ids) else "unconfirmed"


class ContainerRuntime(LocalRuntime):
    """A container through a Docker-compatible CLI, with no network, a read-only root, every capability dropped, no
    new privileges, process, memory and CPU limits from the policy, an unprivileged user, the files at ``/work`` and
    a private ``/tmp``. A runtime is a named container ``entelia-sbx-<cid>-<token>`` kept running, and commands run in
    it with ``exec`` under a time limit enforced inside it; ``suspend`` stops it, and the next command starts it.

    Configuration: ``sandbox_image`` (default ``alpine:3``), ``sandbox_container_cli`` (default ``docker``),
    ``sandbox_cli_timeout_s`` (default 60)."""

    ABILITIES = {**LocalRuntime.ABILITIES, "isolation": "container", "proves_ended": "when_stopped", "suspend": True,
                 "release": "confirmed", "network": "none", "mount": "/work", "enforces": [*WORKER_LIMITS, "memory_mb", "processes", "cpu"],
                 "defaults": {**DEFAULTS, "isolation": "container", "network": "none", "memory_mb": 512, "processes": 128}}

    def __init__(self, cfg: dict[str, Any]) -> None:
        super().__init__(cfg)
        self.image = str(cfg.get("sandbox_image", "alpine:3"))
        self.cli = str(cfg.get("sandbox_container_cli", "docker"))
        self.cli_timeout_s = float(cfg.get("sandbox_cli_timeout_s", 60))  # a CLI that does not answer by then proves nothing

    def installed(self) -> None:
        if shutil.which(self.cli) is None:
            raise activation.NotHere(f"this Worker has no container CLI {self.cli!r}")

    def limits(self, policy: dict) -> list[str]:
        # the Worker's own unprivileged user owns the copy; never root (then nobody: 65534)
        user = f"{os.getuid()}:{os.getgid()}" if os.getuid() != 0 else "65534:65534"
        cpu = ["--cpus", str(policy["cpu"])] if policy.get("cpu") else []
        return ["--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--pids-limit", str(int(policy["processes"])), "--memory", f"{int(policy['memory_mb'])}m", *cpu,
                "--user", user, "--tmpfs", "/tmp"]

    def prepare(self, work: Path) -> None:
        if os.getuid() == 0:  # the container runs as nobody: it must be able to write the copy
            for root, dirs, files in os.walk(work):
                for n in dirs + files:
                    p = Path(root) / n
                    if not p.is_symlink():
                        p.chmod(0o777 if p.is_dir() else 0o666)
            work.chmod(0o777)

    def name(self, cid: str) -> str:
        """The container of this runtime home: the id and the home's creation mark, so another deployment's
        container for the same id (its files gone) is never taken for it."""
        token = self._home(cid) / "token"
        mark = token.read_text().strip() if token.exists() else ""
        return f"entelia-sbx-{cid}-{mark}" if mark else f"entelia-sbx-{cid}"

    def _cli(self, *args: str) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([self.cli, *args], capture_output=True, text=True, timeout=self.cli_timeout_s, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise NotAttachable(f"container runtime: {e}", "runtime") from None

    def start(self, cid: str, policy: dict) -> bool:
        state = self._cli("inspect", "-f", "{{.State.Running}}", self.name(cid))
        if state.returncode == 0 and state.stdout.strip() == "true":
            return False
        if state.returncode == 0:
            r, resumed = self._cli("start", self.name(cid)), True
        else:
            r, resumed = self._cli("run", "-d", "--name", self.name(cid), "--label", f"entelia.sandbox.root={self.root}",
                                   *self.limits(policy), "-v", f"{self._home(cid) / 'work'}:/work",
                                   "-w", "/work", "--env", "PATH=/usr/bin:/bin", self.image, "sleep", "2147483647"), False
        if r.returncode != 0:
            raise NotAttachable(f"container runtime: {r.stderr.strip()[:300]}", "runtime")
        return resumed

    def run_in(self, bid: str, argv: list[str], rel: str, env: dict, timeout_s: float, policy: dict) -> dict:
        activation.activation_live()  # H_NR 3, again right before the process starts (finding #3)
        cid, limit = bid.partition(".")[0], max(1, int(timeout_s))
        envs = [a for k, v in env.items() if k != CALL for a in ("-e", f"{k}={v}")]
        began = time.monotonic()
        try:  # the output read as it comes, its tail kept (finding #10)
            code, out, err = bounded.run([self.cli, "exec", *envs, "-w", "/work/" + rel, self.name(cid), "timeout",
                                          "-s", "KILL", str(limit), *argv], limit + 30, int(policy["output_bytes"]))
        except OSError as e:
            raise NotSent(f"container runtime: {e}") from None
        if code is None:  # the CLI stopped answering: the command may go on inside (sandbox.md §5)
            raise Unknown("the container runtime did not answer")
        timed_out = code == 137 and time.monotonic() - began >= limit
        return {"exit": None if timed_out else code, "timed_out": timed_out, "stdout": out, "stderr": err}

    def launch_command(self, bid: str, run: str, argv: list[str], rel: str, env: dict,
                       timeout_s: float) -> tuple[list[str], str | None, dict]:
        # its own process group inside the container, its leader's pid with its start time (field 22 of
        # /proc/<pid>/stat) in the container's /tmp (not in /work: that is written back), so that a cancel kills
        # that process's group only if the process there is still the same one
        cid, limit = bid.partition(".")[0], max(1, int(timeout_s))
        envs = [a for k, v in env.items() if k != CALL for a in ("-e", f"{k}={v}")]
        return [self.cli, "exec", *envs, "-w", "/work/" + rel, self.name(cid), "setsid", "sh", "-c",
                f'echo "$$ $(cut -d" " -f22 /proc/$$/stat)" > /tmp/entelia-run-{run}; '
                f'exec timeout -s KILL {limit} "$@"', "sh", *argv], None, env

    def kill_run(self, bid: str, run: str, d: Path) -> None:
        cid = d.parent.parent.name
        self._cli("exec", self.name(cid), "sh", "-c",
                  f'set -- $(cat /tmp/entelia-run-{run}); '
                  f'[ -n "$1" ] && [ "$(cut -d" " -f22 /proc/$1/stat 2>/dev/null)" = "$2" ] && kill -KILL -"$1"')
        super().kill_run(bid, run, d)

    def _stopped(self, cid: str) -> bool | None:
        try:
            got = self._cli("ps", "-q", "--filter", f"name=^{self.name(cid)}$")
        except NotAttachable:
            return None
        return True if got.returncode == 0 and not got.stdout.strip() else None

    def run_ended(self, bid: str, run: str) -> bool | None:
        """A stopped or removed container runs nothing; in a running one, a command may go on after its client."""
        return self._stopped(bid.partition(".")[0])

    def ended(self, bid: str, call_id: str) -> bool | None:
        return self._stopped(bid.partition(".")[0])

    def suspend(self, bid: str) -> None:
        home = self._reach(bid)
        r = self._cli("stop", "-t", "5", self.name(home.name))
        if r.returncode != 0 or self._stopped(home.name) is not True:
            raise Unknown(f"container runtime: {r.stderr.strip()[:300]}")

    def remove(self, cid: str) -> None:
        """``rm -f``, then ``container inspect``: returns only once the CLI says "no such container". A daemon that
        cannot be reached, a CLI that does not answer in time, or any other answer proves nothing: ``Unknown``."""
        name = self.name(cid)
        for args in (("rm", "-f", name), ("container", "inspect", name)):
            try:
                got = subprocess.run([self.cli, *args], capture_output=True, text=True, timeout=self.cli_timeout_s,
                                     check=False)
            except (OSError, subprocess.TimeoutExpired) as e:
                raise Unknown(f"container runtime: {args[0]}: {e}"[:300]) from None
        said = f"{got.stderr} {got.stdout}".lower()
        if got.returncode != 0 and "no such container" in said:
            return
        raise Unknown(f"container {name} not observed absent: {said.strip()[:300]}")

    def proven(self, cid: str, call_ids: list[str]) -> str:
        return "ended"  # only reached after ``remove`` observed the container absent


def _end_group(p: Any) -> None:
    """A synchronous command's whole process group ended: on its time limit, and after it returns (what it started
    in the background does not outlive it; F.3 audit)."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:  # nothing left of it
        pass
