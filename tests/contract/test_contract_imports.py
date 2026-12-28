"""The contract tests are black-box: they may import only the Entelia SDK (``entelia``), the standard library, the
test runner and HTTP client, and their own modules here. No SEL package (``entelia_std``, ``entelia_core``,
``entelia_workspace``, …), no conformance helper, no SEL test fixture.

One exception: an entry of ``contract_impls`` sets its implementation up in one process (``Impl.inprocess``) with that
implementation's own configuration hooks, imported inside that setup only, never at the module's top.

Independent implementations (``independent/<name>/``, written without SEL's code) import no SEL module at all.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
ALLOWED = {"entelia", "pytest", "httpx", "__future__"} | set(sys.stdlib_module_names)
SETUP = HERE / "contract_impls.py"      # may import an implementation's modules inside functions only


def imported(path: Path, top_only: bool = False) -> list[tuple[str, int]]:
    tree = ast.parse(path.read_text(), str(path))
    found = []
    for node in (tree.body if top_only else ast.walk(tree)):
        if isinstance(node, ast.Import):
            found += [(a.name, node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append((node.module, node.lineno))
        elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) in (
                "import_module", "__import__") and node.args and isinstance(node.args[0], ast.Constant):
            found.append((str(node.args[0].value), node.lineno))
    return found


def sel_modules() -> set[str]:
    """Every top-level module SEL's own code provides (std, packages, conformance, tools)."""
    found = set()
    for src in [REPO / "std" / "src", REPO / "conformance" / "src", *(REPO / "packages").glob("*/src"),
                REPO / "tools" / "packages" / "src", *(REPO / "tools" / "packages").glob("*/src")]:
        if src.is_dir():
            found |= {p.name for p in src.iterdir() if p.is_dir() and not p.name.endswith(".egg-info")}
            found |= {p.stem for p in src.glob("*.py")}
    return found


def test_only_the_sdk_and_plain_data():
    local = {p.stem for p in HERE.rglob("*.py")} | {p.name for p in HERE.iterdir() if p.is_dir()}
    bad = [f"{path.relative_to(HERE)}:{line}: {name}"
           for path in sorted(HERE.rglob("*.py"))
           for name, line in imported(path, top_only=path == SETUP)
           if name.split(".")[0] not in ALLOWED | local]
    assert bad == [], bad


def test_independent_implementations_import_no_sel_module():
    root = REPO / "independent"
    sel = sel_modules()
    assert {"entelia_std", "entelia_core", "entelia_workspace"} <= sel
    bad = [f"{path.relative_to(REPO)}:{line}: {name}"
           for path in (sorted(root.rglob("*.py")) if root.is_dir() else [])
           for name, line in imported(path)
           if name.split(".")[0] in sel]
    assert bad == [], bad


def test_the_scan_finds_a_forbidden_import(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text("import os\nfrom entelia_std import protocol\nimport entelia_core.wait\nfrom entelia import codec\n"
                     "def f():\n    import entelia_mcp\n")
    names = [n for n, _ in imported(probe)]
    assert [n for n in names if n.split(".")[0] not in ALLOWED] == ["entelia_std", "entelia_core.wait", "entelia_mcp"]
    assert [n for n, _ in imported(probe, top_only=True) if n.split(".")[0] not in ALLOWED] == \
        ["entelia_std", "entelia_core.wait"]


def test_independent_implementations_import_only_the_sdk():
    """An independent implementation (independent/<name>/src) is written from Part I and the SDK: it imports the SDK,
    the standard library and its own package, never SEL."""
    root = HERE.parent.parent / "independent"
    bad = []
    for src in sorted(root.glob("*/src")):
        own = {p.name for p in src.iterdir() if p.is_dir()}
        bad += [f"{path.relative_to(root)}:{line}: {name}"
                for path in sorted(src.rglob("*.py"))
                for name, line in imported(path)
                if name.split(".")[0] not in {"entelia", "__future__"} | set(sys.stdlib_module_names) | own]
    assert bad == [], bad
