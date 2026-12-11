"""Workspace scopes (SEL11): absolute normalized paths and the prefix order ``within``. Shared by
every executor that checks a path against a scope — the Workspace, the Sandbox, the attachment
credential's holder."""

from __future__ import annotations

import posixpath
from typing import Any


def norm(path: Any) -> str | None:
    if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
        return None
    n = posixpath.normpath(path)
    return "/" if n == "/" else n.rstrip("/")


def within(path: str, prefix: str) -> bool:
    return prefix == "/" or path == prefix or path.startswith(prefix + "/")
