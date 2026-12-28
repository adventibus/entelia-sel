"""The contract tests are black-box: they may import only the Entelia SDK (``entelia``), the standard library, the
test runner and HTTP client, and their own modules here. No SEL package (``entelia_std``, ``entelia_core``,
``entelia_workspace``, …), no conformance helper, no SEL test fixture."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ALLOWED = {"entelia", "pytest", "httpx", "__future__"} | set(sys.stdlib_module_names)


def imported(path: Path) -> list[tuple[str, int]]:
    found = []
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        if isinstance(node, ast.Import):
            found += [(a.name, node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append((node.module, node.lineno))
        elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) in (
                "import_module", "__import__") and node.args and isinstance(node.args[0], ast.Constant):
            found.append((str(node.args[0].value), node.lineno))
    return found


def test_only_the_sdk_and_plain_data():
    local = {p.stem for p in HERE.rglob("*.py")} | {p.name for p in HERE.iterdir() if p.is_dir()}
    bad = [f"{path.relative_to(HERE)}:{line}: {name}"
           for path in sorted(HERE.rglob("*.py"))
           for name, line in imported(path)
           if name.split(".")[0] not in ALLOWED | local]
    assert bad == [], bad


def test_the_scan_finds_a_forbidden_import(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text("import os\nfrom entelia_std import protocol\nimport entelia_core.wait\nfrom entelia import codec\n")
    names = [n for n, _ in imported(probe)]
    assert [n for n in names if n.split(".")[0] not in ALLOWED] == ["entelia_std", "entelia_core.wait"]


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
