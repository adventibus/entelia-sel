"""A process's output kept bounded (directive finding #10): each pipe is read to its end as it is
written, and only its last ``TAIL`` bytes are kept. However much a command prints, the Worker's
memory and the run's files stay small, and the command is never blocked on a full pipe."""

from __future__ import annotations

import subprocess
import threading
from typing import IO, Any

TAIL = 8192  # bytes of each stream kept: the end of the output, which says how a command ended
DRAIN_S = 2.0  # after the command ended, how long its pipes are still read (a background child may hold them)


class Tail:
    """Reads ``pipe`` to its end in a thread, keeping its last ``TAIL`` bytes."""

    def __init__(self, pipe: IO[bytes]) -> None:
        self.kept = bytearray()
        self.thread = threading.Thread(target=self._read, args=(pipe,), daemon=True)
        self.thread.start()

    def _read(self, pipe: IO[bytes]) -> None:
        with pipe:
            for chunk in iter(lambda: pipe.read(65536), b""):
                self.kept += chunk
                if len(self.kept) > TAIL:
                    del self.kept[:-TAIL]

    def text(self, wait_s: float = DRAIN_S) -> str:
        """What was read; at most ``wait_s`` more for the pipe's end (F.3 audit: a background
        child that keeps the pipe open never blocks the caller)."""
        self.thread.join(wait_s)
        return bytes(self.kept).decode(errors="replace")


def run(command: list[str], timeout: float, on_timeout: Any = None, after: Any = None,
        **popen: Any) -> tuple[int | None, str, str]:
    """``(exit, stdout tail, stderr tail)``; ``exit`` is None when the command outlived ``timeout``
    (``on_timeout(process)`` then ends it, by default a kill). ``after(process)``, if given, runs
    once the command has ended (to end what it left behind). ``OSError`` if it cannot start."""
    p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen)
    assert p.stdout is not None and p.stderr is not None  # both opened as pipes
    out, err = Tail(p.stdout), Tail(p.stderr)
    try:
        code: int | None = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        (on_timeout or (lambda q: q.kill()))(p)
        p.wait()
        code = None
    if after is not None:
        after(p)
    return code, out.text(), err.text()
