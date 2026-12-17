"""The external input of an exposed program."""

from __future__ import annotations

from . import bounds, decimals


def json_input(body: bytes) -> dict | None:
    """A JSON map with a text ``"op"``, nested no deeper than a state can hold it; else ``None``."""
    try:
        v = decimals.loads(body)
    except ValueError:  # not JSON, or nested without end
        return None
    return v if isinstance(v, dict) and isinstance(v.get("op"), str) and not decimals.deeper(v, bounds.DEPTH) else None
