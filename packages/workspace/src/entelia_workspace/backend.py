"""What the Workspace needs from storage (H_W, SEL11). The Workspace executor's state names its
``driver`` and ``resource`` (``targets``); the Worker's configuration binds the pair to a backend.
Every call carries the scope prefix the program has already checked the path against. A backend
refuses any path whose physical target lies outside it (a link, a mount), so the logical check is
not the only one, and it does so without a separate check before the use (no TOCTOU).

**The contract every backend keeps:**

- **Mutable files** (``write``): the whole file is replaced atomically. A reader sees the old text
  or the new one, never a mix. ``delete`` removes a file, never a directory. Both are idempotent: a
  retry converges, and the last write wins.
- **Immutable files** (``create``): created only where nothing is, atomically. The same text again
  is a retry (True); other text leaves the file unchanged (False). A transcript or an artifact is
  never replaced.
- **Durability:** when ``write``, ``create`` or ``delete`` returns, the change survives a crash of
  the Worker and of its host. On a local filesystem that means ``fsync`` of the file and the
  directory; on S3 the service's acknowledgement.
- **Versions:** ``stat`` gives a file's ``version``, and ``read_version`` the bytes with the version
  they are of: a text that differs whenever the file's content may have changed. It says nothing more, and
  is compared only for equality.
- **Files in parts** (``parts``): ``place`` publishes a file given as chunks in one step, after the
  last chunk: if the chunks end in an exception, nothing changes. ``tree`` and ``remove`` serve the
  place where parts are staged.
- **Failures:** a path outside the scope is ``OutOfScope``; a backend failure is ``Unavailable``
  (the operation may or may not have happened; a retry converges).
"""

from __future__ import annotations

import builtins
from typing import Iterator, Protocol


class OutOfScope(Exception):
    """The path's physical target is outside the scope."""


class Unavailable(Exception):
    """The backend could not be reached or failed (a network error, a server error). The
    operation may or may not have taken effect; every Workspace operation is idempotent, so the
    Workspace answers ``refused(unavailable)`` and a retry converges (never a silent fallback)."""


class StorageBackend(Protocol):
    """A file's content is bytes; ``str`` is written as UTF-8. ``read`` is ``read_bytes`` decoded
    (None if the file is not UTF-8 text)."""

    def read_bytes(self, resource: str, prefix: str, path: str) -> bytes | None: ...
    def read_range(self, resource: str, prefix: str, path: str, offset: int, length: int) -> bytes | None:
        """At most ``length`` bytes from ``offset`` (within the file). Optional: without it the file
        is read whole and cut."""
        ...
    def read(self, resource: str, prefix: str, path: str) -> str | None: ...
    def write(self, resource: str, prefix: str, path: str, data: str | bytes) -> None: ...
    def create(self, resource: str, prefix: str, path: str, data: str | bytes) -> bool:
        """Writes ``data`` only where nothing is (atomically): True if created, or if the file
        already holds exactly ``data`` (a retry); False if it holds something else, unchanged."""
        ...
    def list(self, resource: str, prefix: str, path: str) -> list[str]: ...
    def stat(self, resource: str, prefix: str, path: str) -> dict | None: ...
    def delete(self, resource: str, prefix: str, path: str) -> bool: ...

    # Optional: without them reads carry no version, and files are written in one request only.
    def read_version(self, resource: str, prefix: str, path: str, offset: int, length: int) -> tuple[bytes, int, str] | None:
        """At most ``length`` bytes from ``offset``, with the size and the version of the file they are of."""
        ...
    def place(self, resource: str, prefix: str, path: str, chunks: Iterator[bytes], exclusive: bool, stage: str) -> bool:
        """The whole file, atomically, in place of what is there (``exclusive``: only where nothing is;
        False if something is). Anything temporary goes into the directory ``stage``."""
        ...
    def tree(self, resource: str, path: str) -> builtins.list[tuple[str, int, float]]:  # ``list`` is the method above
        """Every file below ``path``: its relative name, bytes, and age in seconds by the storage's clock."""
        ...
    def remove(self, resource: str, path: str) -> None:
        """Everything below ``path``."""
        ...
