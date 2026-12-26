"""A test server's retained history with its journal: what every contract checker takes. With
``ENTELIA_HISTORIES`` set, each one is also kept as a file (``entelia_conformance.saved``)."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from entelia_conformance import checks, saved


def reader(server: Any) -> tuple[Callable[[int], dict], Callable[[int, int], dict]]:
    """``(snapshot(i), journal(from, limit))`` of the operator's API."""
    headers = {"Authorization": f"Bearer {server.token('admin.token')}"}

    def get(path: str, **params: int) -> dict:
        r = httpx.get(f"{server.direct_url}/v1/admin/{path}", params=params, headers=headers, timeout=60)
        r.raise_for_status()
        return r.json()
    return (lambda i: get("snapshot", prefix=i)), (lambda start, limit: get("journal", **{"from": start, "limit": limit}))


def history(server: Any) -> Any:
    """The states after every prefix of the retained journal (``saved.history``: replayed, checked against the
    Engine's snapshots)."""
    snapshot, journal = reader(server)
    return saved.history(snapshot, checks.journal(journal, journal(1, 1)["journal_length"]))


def violations(server: Any) -> list[str]:
    """Every checker on the retained history of a server with no sessions (nobody is allowed
    anything)."""
    snapshot, journal = reader(server)
    records = checks.journal(journal, journal(1, 1)["journal_length"])
    h = saved.history(snapshot, records)
    keep(snapshot, records)
    return checks.all_checks(h, lambda principal, action: False, records)


def keep(snapshot: Callable[[int], dict], records: list, **more: Any) -> None:
    if where := os.environ.get("ENTELIA_HISTORIES"):
        name = re.sub(r"[^A-Za-z0-9_.-]+", "-", os.environ.get("PYTEST_CURRENT_TEST", "history").split(" ")[0].split("/")[-1])
        saved.save(Path(where) / f"{name}.json.gz", snapshot, records, **more)
