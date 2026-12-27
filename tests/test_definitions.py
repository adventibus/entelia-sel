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


def test_every_plan_composes_std_wait():
    """admin.md B.9 change 2: a timed executor spawns ``std.wait`` whatever the plan names."""
    assert "std.wait" in D.types(plan()) and "std.wait" in D.types([])
    assert D.diagnose([]) == []


def test_entelia_core_is_in_plan_while_a_system_runs():
    """admin.md B.9 change 2: ``std.wait`` is in every plan, so ``entelia/core`` (which hosts it) is never uninstalled
    under a running system, whatever its plan."""
    from entelia_core.configurator import ConfiguratorState, lock_change
    core = {"name": "entelia/core", "version": "0.1.0", "digest": "d", "types": {"std.wait": 1}, "ops": {}}
    for p in ([], plan()):
        s = ConfiguratorState(lock={"entelia/core": core}, plan=p)
        assert "ok" in lock_change(s, {"op": "withdraw", "package": "entelia/core"})
        lock_change(s, {"op": "acknowledged", "version": 1, "providers": []})
        assert lock_change(s, {"op": "uninstall", "package": "entelia/core", "disabled": []}) == {"refused": "in_plan"}


def test_auth_gets_an_operator_settlement_end_not_an_admin_end():
    """admin.md B.9 change 3: the pairing of a provider's admin end, for ``std.auth`` under ``settle:<name>``; its
    ``admins`` as written; a definition cannot name the end itself."""
    import pytest
    p = plan()
    ids = [st["id"] for st in p]
    assert {"settle:auth", "register:auth.settle"} <= set(ids) and "admin:auth" not in ids
    (create,) = [st for st in p if st["id"] == "create:auth"]
    assert create["req"]["init"]["operator"] == "$grant:auth.settle" and create["req"]["init"]["admins"] == ["$self"]
    assert "auth.settle" in create["req"]["move"] and "register:auth.settle" in create["after"]
    assert ids.index("register:auth.settle") < ids.index("create:auth")
    doc = {"apiVersion": "entelia.adventibus.com/v1", "kind": "SystemDefinition",
           "services": {"auth": {"type": "std.auth", "init": {"operator": None}}}}
    with pytest.raises(D.DefinitionError, match="operator end is made by the plan"):
        D.compile_definition(doc)
