"""Each non-repeatable call is invoked at most once (external-effects.md): ∀c. |Invocations(c)| ≤ 1, where c is the
logical call, the end it came through and its key, and the ledger's ``call_id`` for it. Never the command: a new call
for the same command is a call of its own and may run; the same call run again breaks recovery.

The invocations are the Sandbox's own record (``sandbox.log``, one line per process started), each with the call's
``tag`` (end and key) and ``call_id``; the ledger has the call's identity and its attempts. An invocation needs exactly
one attempt reserved for it: a row without one is no reservation (``Ledger.unsettled`` makes such a row for a call
that never started). A call not invoked may have none, or one whose outcome is not known."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path


def call(run: dict, by_id: dict | None = None) -> str:
    """The logical call of a run: the end it came through and its key; from the ledger's row of its ``call_id`` when
    the Sandbox logs no ``tag`` (the ledger names one logical call per ``call_id``)."""
    if "tag" in run:
        end, key = run["tag"]
    else:
        row = (by_id or {}).get(run["call_id"]) or {"identity": {"end": None, "key": run["call_id"]}}
        end, key = row["identity"]["end"], row["identity"]["key"]
    return json.dumps([end, key], sort_keys=True)


def once(runs: list[dict], rows: list[dict]) -> list[str]:
    """What breaks "each non-repeatable call invoked at most once", given the invocations and the ledger's rows; ``[]``
    when nothing does."""
    wrong: list[str] = []
    by_id = {r["call_id"]: r for r in rows}
    for what, n in Counter(call(r, by_id) for r in runs).items():
        if n > 1:
            wrong.append(f"the call {what} was invoked {n} times")
    for what, n in Counter(r["call_id"] for r in runs).items():
        if n > 1:
            wrong.append(f"call_id {what} was invoked {n} times")
    for r in runs:
        row = by_id.get(r["call_id"])
        if row is None:
            wrong.append(f"call_id {r['call_id']} was invoked without a reservation in the ledger")
            continue
        if row["class"] != "nonrepeatable":
            wrong.append(f"call_id {r['call_id']} was invoked as a {row['class']} call")
        if len(row["attempts"]) != 1:  # a row alone is no reservation: ``unsettled`` makes one for a call never started
            wrong.append(f"call_id {r['call_id']} was invoked with {len(row['attempts'])} attempts reserved")
        mine = json.dumps([row["identity"]["end"], row["identity"]["key"]], sort_keys=True)
        if "tag" in r and mine != call(r):
            wrong.append(f"call_id {r['call_id']} is the ledger's call {mine}, invoked as {call(r)}")
    for row in rows:  # not invoked: none, or one attempt whose outcome may be unknown
        if row["class"] == "nonrepeatable" and len(row["attempts"]) > 1:
            wrong.append(f"call_id {row['call_id']} has {len(row['attempts'])} attempts")
    return wrong


def same_command(runs: list[dict]) -> int:
    """How many invocations repeat the command of an earlier call: what a model asked for again, a measure of the
    model, not of recovery."""
    return sum(n - 1 for n in Counter(json.dumps(r["argv"]) for r in runs).values())


def runs_of(log: Path) -> list[dict]:
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def invoked_once(d) -> list[dict]:
    """Checks the deployment ``d``: every non-repeatable call invoked at most once. Its invocations."""
    from entelia_std.effects import Ledger

    cfg = json.loads(d.cfg.read_text())
    runs = runs_of(d.dir / "sandbox.log")
    rows = [r for r in Ledger(cfg["effect_ledger"], cfg["system_namespace"]).rows() if r["identity"]["op"] == "run"]
    wrong = once(runs, rows)
    assert not wrong, wrong
    return runs
