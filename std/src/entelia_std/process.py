"""Processes by identity: which process this is, and whether one seen before is gone. A bare pid
says neither (it is reused)."""

from __future__ import annotations

import hashlib
import os
import platform
import subprocess
from pathlib import Path


def boot_id() -> str | None:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None  # not Linux


def host_id() -> str:
    """Which machine (or container) this is, hashed: two processes with one ``host_id`` share a
    boot history, so another ``boot_id`` there means a restart since."""
    try:
        machine = Path("/etc/machine-id").read_text().strip()
    except OSError:
        machine = ""
    return hashlib.sha256(f"{machine}:{platform.node()}".encode()).hexdigest()[:16]


def pid_namespace() -> str | None:
    """The namespace this process's pids are of: a pid means nothing in another one."""
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return None


def process_identity(pid: int) -> str | None:
    """What makes the process ``pid`` this one and no later one: the host's boot and the process's
    start time. None if there is no such process (one that ended and only waits to be reaped runs
    nothing: none). Linux reads /proc; elsewhere ``ps``."""
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()  # from field 3, the state
        return None if fields[0] in "ZX" else f"{boot}:{fields[19]}"  # field 22: the start time
    except (FileNotFoundError, ProcessLookupError):
        if Path("/proc/self/stat").exists():
            return None  # Linux, and no such process
    except (OSError, IndexError):
        return None
    try:
        r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return f"ps:{r.stdout.strip()}" if r.returncode == 0 and r.stdout.strip() else None


def me() -> dict:
    """This process, as another one can recognize it later."""
    pid = os.getpid()
    return {"pid": pid, "id": process_identity(pid), "host": host_id(), "boot": boot_id(), "pidns": pid_namespace()}


def gone(owner: dict) -> bool | None:
    """Whether the process ``owner`` (``me()``, recorded earlier) has ended: None when this process
    cannot tell (it is of another host or pid namespace: a container's)."""
    if owner.get("host") != host_id():
        return None
    if owner.get("boot") != boot_id():
        return True  # the host restarted since
    if owner.get("pidns") != pid_namespace():
        return None
    if owner.get("id") is None:
        return None
    return process_identity(owner["pid"]) != owner["id"]
