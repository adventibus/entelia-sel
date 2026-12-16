"""Backends wrapped for fault injection (bound by the tests' Worker configuration): each logs every
start (``<kind>_log``) and holds while a file exists (``<kind>_hold_file``), so a test can kill a
Worker at a chosen boundary and count how often the external effect started. Each package's
wrappers are in a module of their own (``model_backends``, ``sandbox_backends``), importing only that
package: a Worker hosting one package in its own environment loads only its own."""

from __future__ import annotations

import json
import time
from pathlib import Path

from entelia_std import runtime


def started(cfg: dict, kind: str, entry: dict, limit_s: float = 60.0) -> None:
    if cfg.get(f"{kind}_log"):
        with open(cfg[f"{kind}_log"], "a") as f:
            f.write(json.dumps({**entry, "right": runtime.current_right()}) + "\n")
    hold, deadline = cfg.get(f"{kind}_hold_file"), time.monotonic() + limit_s
    while hold and Path(hold).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
