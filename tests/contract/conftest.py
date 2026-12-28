"""Black-box contract tests (docs/spec/executors/*.md Part I).

Two ways to run an implementation, one interface (``contract_harness.Running``, ``contract_quick.Quick``):

- ``system(impl, **env)``: in this process (quick tier) when the implementation's entry can set itself up there
  (``Impl.inprocess``), else on a real Engine (composed tier).
- ``contract(impl, **env)``: always on a real Engine and Workers, for what only that shows (a lost Worker). Each
  such test has its own Engine: there is at most one per module, so a shared one would save nothing.

A test an implementation's entry declares not applicable (``Impl.not_applicable``: a capability it does not offer) is
reported skipped with the entry's reason.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from contract_harness import Impl, start  # noqa: E402

HERE = Path(__file__).resolve().parent


def pytest_configure(config):
    config.addinivalue_line("markers", "composed: needs a real Engine (entelia-server) and Workers")


def _impl(item) -> Impl | None:
    params = getattr(getattr(item, "callspec", None), "params", {})
    return next((v for v in params.values() if isinstance(v, Impl)), None)


def pytest_collection_modifyitems(items):
    """A test on a real Engine is of the composed tier: one using ``contract``, or ``system`` with an implementation
    that runs on a Worker only. A test an implementation declares not applicable is reported skipped with its reason."""
    for item in items:
        if HERE not in Path(str(item.fspath)).resolve().parents:
            continue
        names, impl = getattr(item, "fixturenames", ()), _impl(item)
        if "contract" in names or "system" in names and impl is not None and impl.inprocess is None:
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
def quick(tmp_path):
    """``quick(impl, **env)``: the implementation in one process (contract_quick), no server."""
    from contract_quick import Quick
    runs = []

    def make(impl, **env):
        d = tmp_path / "contract"
        d.mkdir(exist_ok=True)
        run = Quick(impl, SimpleNamespace(dir=d, **env))
        runs.append(run)
        return run

    yield make
    for run in runs:
        run.stop()


@pytest.fixture
def system(request, tmp_path):
    """``system(impl, **env)``: in process where the implementation can be, else on a real Engine."""
    def make(impl, **env):
        which = "quick" if impl.inprocess is not None else "contract"
        return request.getfixturevalue(which)(impl, **env)

    return make
