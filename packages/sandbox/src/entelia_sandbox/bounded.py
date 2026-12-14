"""A process's output kept bounded (directive finding #10): each pipe is read to its end as it is
written, and only its last ``TAIL`` bytes are kept. However much a command prints, the Worker's
memory and the run's files stay small, and the command is never blocked on a full pipe."""

from __future__ import annotations

import subprocess
import threading
from typing import IO, Any

TAIL = 8192  # bytes of each stream kept: the end of the output, which says how a command ended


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

    def text(self) -> str:
        self.thread.join()
        return self.kept.decode(errors="replace")


def run(command: list[str], timeout: float, on_timeout: Any = None, **popen: Any) -> tuple[int | None, str, str]:
    """``(exit, stdout tail, stderr tail)``; ``exit`` is None when the command outlived ``timeout``
    (``on_timeout(process)`` then ends it, by default a kill). ``OSError`` if it cannot start."""
    p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen)
    out, err = Tail(p.stdout), Tail(p.stderr)
    try:
        code: int | None = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        (on_timeout or (lambda q: q.kill()))(p)
        p.wait()
        code = None
    return code, out.text(), err.text()
