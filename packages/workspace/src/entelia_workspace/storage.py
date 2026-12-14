"""Local storage (H_W): each resource is a directory named by the Worker's configuration
(``storage: {resource: directory}``). Every path is resolved physically and must stay inside its
scope's directory: a link pointing elsewhere is refused (``OutOfScope``), for reads and writes."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .backend import OutOfScope


class LocalStorage:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.dirs = dict(cfg.get("storage") or {})

    def serves(self, resource: str) -> bool:
        return resource in self.dirs

    def _base(self, resource: str) -> Path:
        if resource not in self.dirs:
            raise OutOfScope(f"no storage for {resource!r}")
        return Path(self.dirs[resource])

    def locate(self, resource: str, prefix: str, path: str) -> Path:
        """The physical path of ``path``, inside the physical directory of ``prefix``."""
        base = self._base(resource)
        for p in (prefix, path):  # an absolute path of text only: no relative path, no NUL
            if not isinstance(p, str) or not p.startswith("/") or "\x00" in p:
                raise OutOfScope(repr(path))
        scope = os.path.realpath(base / prefix.lstrip("/"))
        target = os.path.realpath(base / path.lstrip("/"))
        if target != scope and not target.startswith(scope.rstrip("/") + "/"):
            raise OutOfScope(path)
        return Path(target)

    def read(self, resource: str, prefix: str, path: str) -> str | None:
        p = self.locate(resource, prefix, path)
        try:
            return p.read_text() if p.is_file() else None
        except (OSError, UnicodeDecodeError):
            return None

    def write(self, resource: str, prefix: str, path: str, text: str) -> None:
        p = self.locate(resource, prefix, path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.locate(resource, prefix, str(Path(path).parent))  # the created parent, again
        tmp = p.with_name(p.name + ".part")
        tmp.write_text(text)
        os.replace(tmp, p)

    def create(self, resource: str, prefix: str, path: str, text: str) -> bool:
        """Atomic create-if-absent: the text written to a temporary file, then hard-linked into
        place (``link`` fails if the name exists; no reader ever sees a partial file)."""
        p = self.locate(resource, prefix, path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.locate(resource, prefix, str(Path(path).parent))
        tmp = p.with_name(f"{p.name}.{os.getpid()}.{id(text)}.part")
        tmp.write_text(text)
        try:
            os.link(tmp, p)
            return True
        except FileExistsError:
            return self.read(resource, prefix, path) == text
        finally:
            tmp.unlink(missing_ok=True)

    def list(self, resource: str, prefix: str, path: str) -> list[str]:
        p = self.locate(resource, prefix, path)
        return sorted(c.name for c in p.iterdir()) if p.is_dir() else []

    def stat(self, resource: str, prefix: str, path: str) -> dict | None:
        p = self.locate(resource, prefix, path)
        if p.is_dir():
            return {"kind": "dir"}
        if p.is_file():
            return {"kind": "file", "size": p.stat().st_size}
        return None

    def delete(self, resource: str, prefix: str, path: str) -> bool:
        p = self.locate(resource, prefix, path)
        if p.is_file():
            p.unlink()
            return True
        return False
