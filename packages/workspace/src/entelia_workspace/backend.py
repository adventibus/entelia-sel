"""What the Workspace needs from storage (H_W, SEL11; workspace.md Part II §6). The Workspace executor's state names
its ``driver`` and ``resource`` (``targets``); the Worker's configuration binds the pair to a backend. Every call
carries the scope prefix the program has already checked the path against. A backend refuses any path whose
physical target lies outside it (a link, a mount), so the logical check is not the only one, and it does so without
a separate check before the use (no TOCTOU).

**The contract every backend keeps:**

- **Mutable files** (``write``): the whole file is replaced atomically. A reader sees the old text or the new one,
  never a mix. ``delete`` removes a file, never a directory. A plain write is last-writer-wins.
- **Immutable files** (``create``): created only where nothing is, atomically. The same text again is a retry (True);
  other text leaves the file unchanged (False).
- **Durability:** when a change returns, it survives a crash of the Worker and of its host.
- **Versions:** ``stat`` gives a file's ``version``, and ``read_version`` the bytes with the version they are of: a
  text that differs whenever the file's content may have changed, compared only for equality. Whether an old version
  can come back is the backend's declared fact ``versions_return``.
- **Files in parts** (``parts``): ``place`` publishes a file given as chunks in one step; ``tree`` and ``remove``
  serve the place where parts are staged.
- **Failures** (README §3), raised, never guessed: ``OutOfScope`` (the physical target is outside the scope);
  ``NotSent`` (nothing reached the storage); ``Rejected(kind)`` (the storage answered that it did nothing);
  ``Unknown`` (sent, and no usable answer). Any other exception counts as ``Unknown``.

**Optional operations** (each declared in ``abilities``): ``replace_if``, ``delete_if``, ``move_if`` with a request
``tag`` (the call's id, kept as the file's proof where the backend has ``proof``), ``tag_of``, ``mkdir``.

**Declared facts** (class attributes): ``versions_return``, ``proof``, ``covers``, ``effect_deadline_ms``,
``deduplicates``, ``conditional_delete``, ``move`` (``"atomic"`` or ``"none"``), ``kind`` (the attachment kind it
can issue), ``connections``, ``search``. A backend never decides the control state, an answer beyond its failure
kind, any reply or end, a scope's widening, or when Entelia commits.
"""

from __future__ import annotations

import builtins
from dataclasses import dataclass
from typing import Iterator, Protocol

from entelia_std.tool import NotSent, Rejected, Unknown

__all__ = ["Conflict", "Done", "Exists", "NotSent", "OutOfScope", "Rejected", "StorageBackend", "Unavailable", "Unknown"]


class OutOfScope(Exception):
    """The path's physical target is outside the scope."""


Unavailable = Unknown           # the name a Worker's own driver may still raise: counted as ``Unknown``


@dataclass(frozen=True)
class Done:
    """A conditional change was made; ``version`` is the file's new one (None after a delete)."""
    version: str | None


@dataclass(frozen=True)
class Conflict:
    """A conditional change was not made: the storage holds ``version`` (None: absent), not the one expected."""
    version: str | None


@dataclass(frozen=True)
class Exists:
    """A ``move`` without ``to_version`` found something at its target; nothing was moved."""


class StorageBackend(Protocol):
    """A file's content is bytes; ``str`` is written as UTF-8. ``read`` is ``read_bytes`` decoded (None if the file
    is not UTF-8 text)."""

    versions_return: bool
    proof: bool

    def read_bytes(self, resource: str, prefix: str, path: str) -> bytes | None: ...
    def read_range(self, resource: str, prefix: str, path: str, offset: int, length: int) -> bytes | None: ...
    def read(self, resource: str, prefix: str, path: str) -> str | None: ...
    def write(self, resource: str, prefix: str, path: str, data: str | bytes) -> None: ...
    def create(self, resource: str, prefix: str, path: str, data: str | bytes) -> bool: ...
    def list(self, resource: str, prefix: str, path: str) -> list[str]: ...
    def stat(self, resource: str, prefix: str, path: str) -> dict | None: ...
    def delete(self, resource: str, prefix: str, path: str) -> bool: ...

    # Optional: without them reads carry no version, and files are written in one request only.
    def read_version(self, resource: str, prefix: str, path: str, offset: int, length: int) -> tuple[bytes, int, str] | None: ...
    def place(self, resource: str, prefix: str, path: str, chunks: Iterator[bytes], exclusive: bool, stage: str) -> bool: ...
    def tree(self, resource: str, path: str) -> builtins.list[tuple[str, int, float]]: ...
    def remove(self, resource: str, path: str) -> None: ...

    # Optional conditional changes (workspace.md §6.3), each with the calling request's ``tag``.
    def replace_if(self, resource: str, prefix: str, path: str, expected: str | None, data: bytes, tag: str) -> Done | Conflict: ...
    def delete_if(self, resource: str, prefix: str, path: str, expected: str, tag: str) -> Done | Conflict: ...
    def move_if(self, resource: str, prefix: str, src: str, dst: str, expected: str | None, to_version: str | None,
                tag: str) -> Done | Conflict | Exists: ...
    def tag_of(self, resource: str, prefix: str, path: str) -> str | None: ...
    def mkdir(self, resource: str, prefix: str, path: str) -> bool: ...
