"""The waiter of an asynchronous run (sandbox-runtime-lifecycle.md §2.2): started in its own
session by ``LocalRuntime.launch``, it runs the command with its output in the run's directory,
kills it after the time limit, and records its exit status atomically in ``exit``. It outlives the
Worker that launched it, so a replacement Worker on the same host observes the run.

    python -m entelia_sandbox.waiter <run dir> <timeout s> -- <command…>
"""

from __future__ import annotations

import os
import subprocess
import sys


def main() -> None:
    run_dir, timeout, sep, *command = sys.argv[1:]
    assert sep == "--" and command
    with open(os.path.join(run_dir, "stdout"), "wb") as out, open(os.path.join(run_dir, "stderr"), "wb") as err:
        try:
            p = subprocess.Popen(command, stdout=out, stderr=err, stdin=subprocess.DEVNULL)
        except OSError as e:
            err.write(str(e).encode())
            code = -1
        else:
            try:
                code = p.wait(timeout=float(timeout))
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
                err.write(f"\nkilled after {timeout}s".encode())
                code = -1
    tmp = os.path.join(run_dir, "exit.part")
    with open(tmp, "w") as f:
        f.write(str(code))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, os.path.join(run_dir, "exit"))


if __name__ == "__main__":
    main()
