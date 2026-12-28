"""Fixtures: the SDK's test harness (``entelia.testing``: a real ``entelia-server`` behind the
recorder, the history checked on the oracle when each test ends) and a standard deployment on it.
Set ``ENTELIA_SERVER_BIN`` and ``ENTELIA_ORACLE_BIN`` (README)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

# The independent implementations (independent/<name>/src, each with its entry points beside its package, as
# tests/thirdparty): known to this process and, through PYTHONPATH, to every Worker it starts.
_INDEPENDENT = [str(p) for p in sorted((Path(__file__).resolve().parent.parent / "independent").glob("*/src"))]
if _INDEPENDENT:
    import os as _os
    sys.path[1:1] = [p for p in _INDEPENDENT if p not in sys.path]
    _os.environ["PYTHONPATH"] = _os.pathsep.join(
        [*_INDEPENDENT, *[p for p in _os.environ.get("PYTHONPATH", "").split(_os.pathsep) if p and p not in _INDEPENDENT]])

pytest_plugins = ["entelia.testing"]

from deployment import deployment  # noqa: E402, F401
from fixtures.minio import minio  # noqa: E402, F401


@pytest.fixture
def effect_ledger(tmp_path):
    """An effect ledger for a Tool run without a Worker, named by the default configuration: the two
    settings, for a test that configures more. Without it such a Tool refuses to invoke."""
    from entelia_std import effects, effects_admin, runtime
    settings = {"effect_ledger": str(tmp_path / "effects.sqlite"), "system_namespace": effects.new_namespace()}
    effects_admin.create(Path(settings["effect_ledger"]), settings["system_namespace"])
    runtime.configure({**runtime.config(), **settings})
    yield settings
    runtime.configure({k: v for k, v in runtime.config().items() if k not in settings})


def pytest_collection_modifyitems(config, items):
    """Two tiers. A test that starts a real ``entelia-server`` (``start_server``, directly or through ``deployment``)
    is ``composed``: Engine, Workers, gateway and the oracle together, run at the merge gate. Every other test is
    quick (in-process, one unit), run while developing: ``-m "not composed and not bounds"`` (``bounds``: the size and volume checks, also at the
    gate)."""
    for item in items:
        if "start_server" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.composed)


def pytest_runtest_setup(item):
    """An ``artifacts`` test needs scripts/artifacts.py's output: skipped, never failed, without it."""
    import os
    if item.get_closest_marker("artifacts") and not os.environ.get("ENTELIA_ARTIFACTS"):
        import pytest
        pytest.skip("artifacts: set ENTELIA_ARTIFACTS to scripts/artifacts.py's output")


@pytest.fixture(autouse=True, scope="module")
def _memory_back_after_each_file():
    """After each test file the memory its in-process states used is given back to the system. Freed memory stays
    with the allocator otherwise: `test_commit_bounds.py` builds states near the commit bound in this process and
    left about 4.7 GB held (with no more live objects than before), which killed a whole-suite run at its cap."""
    yield
    import ctypes
    import gc
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):     # not glibc: nothing to give back this way
        pass
