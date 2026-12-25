"""A process's output kept bounded (directive finding #10): each pipe is read to its end as it is
written, and only its last ``keep`` bytes are kept, with the count of all it printed. However much a
command prints, the Worker's memory and the run's files stay small, and the command is never
blocked on a full pipe. How much is kept is the Sandbox's committed ``policy.output_bytes``."""

from __future__ import annotations

import subprocess
import threading
from typing import IO, Any

TAIL = 8192  # the default of ``policy.output_bytes``
DRAIN_S = 2.0  # after the command ended, how long its pipes are still read (a background child may hold them)


def output(kept: bytes, total: int) -> dict:
    """``Output`` (sandbox.md §4.1): the last bytes of a stream, whether more was printed, how much."""
    return {"text": kept.decode(errors="replace"), "cut": total > len(kept), "bytes": total}


class Tail:
    """Reads ``pipe`` to its end in a thread, keeping its last ``keep`` bytes and counting all of them."""

    def __init__(self, pipe: IO[bytes], keep: int = TAIL) -> None:
        self.kept, self.total, self.keep = bytearray(), 0, keep
        self.thread = threading.Thread(target=self._read, args=(pipe,), daemon=True)
        self.thread.start()

    def _read(self, pipe: IO[bytes]) -> None:
        with pipe:
            for chunk in iter(lambda: pipe.read(65536), b""):
                self.total += len(chunk)
                self.kept += chunk
                if len(self.kept) > self.keep:
                    del self.kept[:-self.keep]

    def result(self, wait_s: float = DRAIN_S) -> tuple[bytes, int]:
        """What was kept and how much was read; at most ``wait_s`` more for the pipe's end (F.3 audit: a
        background child that keeps the pipe open never blocks the caller)."""
        self.thread.join(wait_s)
        return bytes(self.kept), self.total


def run(command: list[str], timeout: float, keep: int = TAIL, on_timeout: Any = None, after: Any = None,
        **popen: Any) -> tuple[int | None, dict, dict]:
    """``(exit, stdout, stderr)``, each stream an ``Output``; ``exit`` is None when the command outlived
    ``timeout`` (``on_timeout(process)`` then ends it, by default a kill). ``after(process)``, if given, runs
    once the command has ended (to end what it left behind). ``OSError`` if it cannot start."""
    p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen)
    assert p.stdout is not None and p.stderr is not None  # both opened as pipes
    out, err = Tail(p.stdout, keep), Tail(p.stderr, keep)
    try:
        code: int | None = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        (on_timeout or (lambda q: q.kill()))(p)
        p.wait()
        code = None
    if after is not None:
        after(p)
    return code, output(*out.result()), output(*err.result())
