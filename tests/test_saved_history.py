"""``saved.history`` gives the checkers the states that ``Replayed`` computes going forward, not every
state decoded again from a spilled copy. Both forms are the same states: on every saved history,
every prefix's decoded states, data and channels are equal, and every checker reports the same
(violations, and the situations each contract met)."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
from entelia_conformance import checks, saved
from entelia_conformance.contracts import checked
from entelia_std.authz import LocalPolicy

HERE = Path(__file__).parent / "histories"


def spilled(m0: dict, records: list) -> checks.Spilled:
    """Every state written whole and decoded again on each read: the form ``saved.history`` gave before."""
    out = checks.Spilled(checks.Snapshot)
    state = copy.deepcopy({"executors": m0["executors"], "channels": m0["channels"]})
    out.append(state)
    for r in records:
        saved.apply(state, r)
        out.append(state)
    return out


@pytest.mark.parametrize("path", sorted(HERE.glob("*.json.gz")), ids=lambda p: p.name.split(".")[0])
def test_the_replayed_states_are_the_spilled_ones_and_every_checker_agrees(path):
    doc = saved.load(path)
    m0, records = doc["m0"], doc["records"]
    allow = LocalPolicy({"policy": doc["policy"]}).allow if "policy" in doc else lambda p, a: False
    a, b = spilled(m0, records), saved.Replayed(m0, records)
    assert len(a) == len(b) == len(records) + 1
    for i in range(len(a)):
        x, y = a[i], b[i]
        assert (x.states, x.data, x.channels) == (y.states, y.data, y.channels), i
    assert checks.all_checks(a, allow, records) == checks.all_checks(b, allow, records)
    assert checked(a, records, allow) == checked(b, records, allow)
