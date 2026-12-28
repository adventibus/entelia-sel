"""Black-box contract tests (docs/spec/executors/*.md Part I): ``contract(impl, **env)`` starts a new system with the
implementation and the test's caller, and stops it when the test ends; the Engine's history is checked on the
oracle (``entelia.testing``'s ``start_server``)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from contract_harness import start  # noqa: E402


def pytest_configure(config):
    config.addinivalue_line("markers", "composed: needs a real Engine (entelia-server) and Workers")


def pytest_collection_modifyitems(items):
    """Every test that starts a real Engine (the ``contract`` fixture) is of the composed tier."""
    here = Path(__file__).resolve().parent
    for item in items:
        if here in Path(str(item.fspath)).resolve().parents and "contract" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.composed)
        for impl in getattr(getattr(item, "callspec", None), "params", {}).values():
            why = getattr(impl, "not_applicable", {}).get(getattr(item, "originalname", item.name))
            if why is not None:
                item.add_marker(pytest.mark.skip(reason=f"not applicable to {impl!r}: {why}"))


@pytest.fixture
def contract(start_server, tmp_path):
    runs = []

    def make(impl, **env):
        run = start(start_server, tmp_path, impl, SimpleNamespace(**env))
        runs.append(run)
        return run

    yield make
    problems = [p for run in runs for p in run.stop()]
    assert not problems, problems


@pytest.fixture
def quick():
    """``quick(impl, **env)``: the implementation in one process (contract_quick), no server."""
    from contract_quick import Quick

    def make(impl, **env):
        return Quick(impl, SimpleNamespace(dir=None, **env))

    return make
