"""What the Workspace needs from storage (H_W, SEL11). A Workspace's state names its ``resource``;
the Worker's configuration binds the backend that holds it (``backends: {storage: …}``). Every call
carries the scope prefix the program has already checked the path against: a backend refuses any
path whose physical target lies outside it (a link, a mount), so the logical check is not the only
one."""

from __future__ import annotations

from typing import Protocol


class OutOfScope(Exception):
    """The path's physical target is outside the scope."""


class StorageBackend(Protocol):
    def read(self, resource: str, prefix: str, path: str) -> str | None: ...
    def write(self, resource: str, prefix: str, path: str, text: str) -> None: ...
    def list(self, resource: str, prefix: str, path: str) -> list[str]: ...
    def stat(self, resource: str, prefix: str, path: str) -> dict | None: ...
    def delete(self, resource: str, prefix: str, path: str) -> bool: ...
