"""The waiter of a background run (sandbox.md II §6): started in its own session by ``launch``, it
runs the command with its output in the run's directory, kills it after the time limit, and records
its end atomically in ``exit`` (JSON ``{exit, timed_out, stdout, stderr}``, each stream an
``Output``). It outlives the Worker that launched it, so a replacement Worker on the same host
observes the run.

    python -m entelia_sandbox.waiter <run dir> <timeout s> <output bytes> -- <command…>
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys

from entelia_sandbox import bounded


def end_the_rest() -> None:
    """Every other process of the waiter's own group (the command and what it started) killed.
    The command stays in the waiter's group so that a cancel, which kills that group, reaches it;
    so the waiter ends it member by member, never itself (F.3 audit: on its time limit and after
    it returns, nothing it left keeps running or keeps the output open)."""
    me, group = os.getpid(), os.getpgrp()
    for stat in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not stat.isdigit() or int(stat) == me:
            continue
        try:
            with open(f"/proc/{stat}/stat") as f:
                fields = f.read().rsplit(")", 1)[1].split()
            if int(fields[2]) == group:  # pgrp
                os.kill(int(stat), signal.SIGKILL)
        except (OSError, ValueError, IndexError):
            continue


def main() -> None:
    run_dir, timeout, keep, sep, *command = sys.argv[1:]
    assert sep == "--" and command
    try:
        code, out, err = bounded.run(command, float(timeout), int(keep), stdin=subprocess.DEVNULL,
                                     on_timeout=lambda p: end_the_rest(), after=lambda p: end_the_rest())
    except OSError as e:  # it could not start: as a shell says it
        code, out, err = 127, bounded.output(b"", 0), bounded.output(str(e).encode(), len(str(e).encode()))
    tmp = os.path.join(run_dir, "exit.part")
    with open(tmp, "w") as f:
        json.dump({"exit": code, "timed_out": code is None, "stdout": out, "stderr": err}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, os.path.join(run_dir, "exit"))


if __name__ == "__main__":
    main()
