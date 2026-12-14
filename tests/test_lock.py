"""The package lock's compatibility rules (entelia_std.lock; proposals/package-lifecycle.md §1)."""

from __future__ import annotations

import copy

from entelia_std import lock as L

V1 = {"metadata": {"name": "acme/pdf", "version": "0.1.0"}, "programs": [{
    "type": "acme.pdf", "description": {"operations": {"text": {
        "input_schema": {"type": "object", "required": ["data"], "properties": {"data": {"type": "string"}}}}}}}]}


def v2(change) -> dict:
    m = copy.deepcopy(V1)
    m["metadata"]["version"] = "0.2.0"
    change(m["programs"][0])
    return m


def test_compatible_and_incompatible_upgrades():
    locked = L.entry(V1, "d")
    assert locked["types"] == {"acme.pdf": 1}
    assert L.incompatible(locked, v2(lambda p: None)) is None
    widened = v2(lambda p: p["description"]["operations"]["text"]["input_schema"]["properties"].update(lang={"type": "string"}))
    assert L.incompatible(locked, widened) is None  # a new optional field
    narrowed = v2(lambda p: p["description"]["operations"]["text"]["input_schema"].update(required=["data", "lang"]))
    assert L.incompatible(locked, narrowed) == "operation text of acme.pdf: its input schema narrows"
    retyped = v2(lambda p: p["description"]["operations"]["text"]["input_schema"]["properties"].update(data={"type": "object"}))
    assert "narrows" in L.incompatible(locked, retyped)
    assert L.incompatible(locked, v2(lambda p: p.update(state={"version": 2, "accepts": [2, 2]}))) == \
        "type acme.pdf: state version 1 not accepted (2..2)"
    assert L.incompatible(locked, v2(lambda p: p.update(state={"version": 2, "accepts": [1, 2]}))) is None
    assert L.incompatible(locked, v2(lambda p: p.update(type="acme.other"))) == "type acme.pdf removed"
    assert L.incompatible(locked, {**V1, "metadata": {"name": "acme/other", "version": "1"}}) == "another package"
