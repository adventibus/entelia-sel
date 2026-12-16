"""The waiter of an asynchronous run (sandbox-runtime-lifecycle.md §2.2): started in its own
session by ``LocalRuntime.launch``, it runs the command with its output in the run's directory,
kills it after the time limit, and records its exit status atomically in ``exit``. It outlives the
Worker that launched it, so a replacement Worker on the same host observes the run.

    python -m entelia_sandbox.waiter <run dir> <timeout s> -- <command…>
"""

from __future__ import annotations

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
    run_dir, timeout, sep, *command = sys.argv[1:]
    assert sep == "--" and command
    # the output is read as it comes and only its tail is written (finding #10): a command that
    # prints without end fills neither the host's disk nor the waiter's memory. The files exist
    # from the start, empty, for a run cancelled before it ends.
    for name in ("stdout", "stderr"):
        open(os.path.join(run_dir, name), "w").close()
    try:
        exit_code, out, err = bounded.run(command, float(timeout), stdin=subprocess.DEVNULL,
                                          on_timeout=lambda p: end_the_rest(), after=lambda p: end_the_rest())
    except OSError as e:
        exit_code, out, err = -1, "", str(e)
    if exit_code is None:
        exit_code, err = -1, err + f"\nkilled after {timeout}s"
    code = exit_code
    for name, text in (("stdout", out), ("stderr", err)):
        with open(os.path.join(run_dir, name), "w") as f:
            f.write(text)
    tmp = os.path.join(run_dir, "exit.part")
    with open(tmp, "w") as f:
        f.write(str(code))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, os.path.join(run_dir, "exit"))


if __name__ == "__main__":
    main()
