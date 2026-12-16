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
    # a new optional field: the old open schema accepted any value under that name, so it narrows ...
    widened = v2(lambda p: p["description"]["operations"]["text"]["input_schema"]["properties"].update(lang={"type": "string"}))
    assert L.incompatible(locked, widened) == "operation text of acme.pdf: its input schema narrows"
    # ... unless the old schema was closed (additionalProperties: false): then nothing used that name
    closed = copy.deepcopy(V1)
    closed["programs"][0]["description"]["operations"]["text"]["input_schema"]["additionalProperties"] = False
    added = copy.deepcopy(closed)
    added["metadata"]["version"] = "0.2.0"
    added["programs"][0]["description"]["operations"]["text"]["input_schema"]["properties"]["lang"] = {"type": "string"}
    assert L.incompatible(L.entry(closed, "d"), added) is None
    # the protocol and a type's declared effect class are part of the contract
    assert L.incompatible(locked, {**v2(lambda p: None), "interop": {"sel": "v2"}}) == "its protocol (interop) changed"
    assert L.incompatible(locked, v2(lambda p: p["description"].update(effect="nonrepeatable"))) == \
        "type acme.pdf: its effect class changed"
    for old, new in (({"enum": ["a", "b"]}, {"enum": ["a"]}), ({"type": "integer"}, {"type": "integer", "maximum": 5}),
                     ({"type": "string"}, {"type": "string", "pattern": "^a"}),
                     ({"type": "object", "properties": {"x": {"type": "integer"}}},
                      {"type": "object", "properties": {"x": {"type": "integer", "minimum": 1}}})):
        nested = v2(lambda p: p["description"]["operations"]["text"]["input_schema"]["properties"].update(data=new))
        base = copy.deepcopy(V1)
        base["programs"][0]["description"]["operations"]["text"]["input_schema"]["properties"]["data"] = old
        assert "narrows" in L.incompatible(L.entry(base, "d"), nested), (old, new)
    narrowed = v2(lambda p: p["description"]["operations"]["text"]["input_schema"].update(required=["data", "lang"]))
    assert L.incompatible(locked, narrowed) == "operation text of acme.pdf: its input schema narrows"
    retyped = v2(lambda p: p["description"]["operations"]["text"]["input_schema"]["properties"].update(data={"type": "object"}))
    assert "narrows" in L.incompatible(locked, retyped)
    assert L.incompatible(locked, v2(lambda p: p.update(state={"version": 2, "accepts": [2, 2]}))) == \
        "type acme.pdf: state version 1 not accepted (2..2)"
    assert L.incompatible(locked, v2(lambda p: p.update(state={"version": 2, "accepts": [1, 2]}))) is None
    assert L.incompatible(locked, v2(lambda p: p.update(type="acme.other"))) == "type acme.pdf removed"
    assert L.incompatible(locked, {**V1, "metadata": {"name": "acme/other", "version": "1"}}) == "another package"
