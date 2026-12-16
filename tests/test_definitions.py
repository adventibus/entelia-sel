"""Diagnostics of a system definition against the manifests known here (definitions.diagnose,
worker-package.md §4): they report, they never refuse — a type may be installed elsewhere, and an
interface may be served from outside the plan."""

from __future__ import annotations

from deployment import DEFINITION, DEFINITIONS

from entelia_core import definitions as D


def plan() -> list[dict]:
    return D.load(DEFINITIONS / DEFINITION, {})


def test_the_standard_definition_has_no_notes():
    p = plan()
    assert {"std.agent", "std.ui", "std.sandbox", "std.registry"} <= set(D.types(p))
    assert D.diagnose(p) == []


def test_notes_are_diagnostics_not_refusals():
    p = plan()
    p[-1]["req"]["init"]["target"]["type"] = "acme.nothing"  # perhaps installed on another machine
    assert D.diagnose(p) == ["type acme.nothing is not known here (installed elsewhere?)"]
    p = [s for s in plan() if s["req"].get("type") != "std.model"]  # the model comes from elsewhere
    assert any(n.startswith("model/v1, required by std.agent") for n in D.diagnose(p))
