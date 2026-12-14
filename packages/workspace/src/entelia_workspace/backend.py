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
- **Failures:** a path outside the scope is ``OutOfScope``; a backend failure is ``Unavailable``
  (the operation may or may not have happened; a retry converges).
"""

from __future__ import annotations

from typing import Protocol


class OutOfScope(Exception):
    """The path's physical target is outside the scope."""


class Unavailable(Exception):
    """The backend could not be reached or failed (a network error, a server error). The
    operation may or may not have taken effect; every Workspace operation is idempotent, so the
    Workspace answers ``refused(unavailable)`` and a retry converges (never a silent fallback)."""


class StorageBackend(Protocol):
    def read(self, resource: str, prefix: str, path: str) -> str | None: ...
    def write(self, resource: str, prefix: str, path: str, text: str) -> None: ...
    def create(self, resource: str, prefix: str, path: str, text: str) -> bool:
        """Writes ``text`` only where nothing is (atomically): True if created, or if the file
        already holds exactly ``text`` (a retry); False if it holds something else, unchanged."""
        ...
    def list(self, resource: str, prefix: str, path: str) -> list[str]: ...
    def stat(self, resource: str, prefix: str, path: str) -> dict | None: ...
    def delete(self, resource: str, prefix: str, path: str) -> bool: ...
