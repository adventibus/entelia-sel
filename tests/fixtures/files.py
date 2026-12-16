"""Helpers for the answers of the Workspace."""

from __future__ import annotations


def unversioned(answer: dict) -> dict:
    """A ``stat`` or a ``read`` answer without the file's ``version``, which every one has."""
    found = answer.get("ok", answer)
    assert isinstance(found["version"], str) and found["version"]
    rest = {k: v for k, v in found.items() if k != "version"}
    return {"ok": rest} if "ok" in answer else rest
