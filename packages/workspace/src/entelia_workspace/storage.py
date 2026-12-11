"""The Workspace's storage backend (H_W, SEL11): a directory per Workspace root. Local; a deployment
replaces it."""

from __future__ import annotations

import os
from pathlib import Path


def host_path(root: str, path: str) -> Path:
    return Path(root) / path.lstrip("/")


def read(root: str, path: str) -> str | None:
    try:
        return host_path(root, path).read_text()
    except (OSError, UnicodeDecodeError):
        return None


def write(root: str, path: str, text: str) -> None:
    p = host_path(root, path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".part")
    tmp.write_text(text)
    os.replace(tmp, p)


def list_dir(root: str, path: str) -> list[str]:
    p = host_path(root, path)
    if not p.is_dir():
        return []
    return sorted(c.name + ("/" if c.is_dir() else "") for c in p.iterdir())
