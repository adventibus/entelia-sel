"""Fixtures: the SDK's test harness (``entelia.testing``: a real ``entelia-server`` behind the
recorder, the history checked on the oracle when each test ends) and a standard deployment on it.
Set ``ENTELIA_SERVER_BIN`` and ``ENTELIA_ORACLE_BIN`` (README)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

pytest_plugins = ["entelia.testing"]

from deployment import deployment  # noqa: E402, F401
from fixtures.minio import minio  # noqa: E402, F401


def pytest_runtest_setup(item):
    """An ``artifacts`` test needs scripts/artifacts.py's output: skipped, never failed, without it."""
    import os
    if item.get_closest_marker("artifacts") and not os.environ.get("ENTELIA_ARTIFACTS"):
        import pytest
        pytest.skip("artifacts: set ENTELIA_ARTIFACTS to scripts/artifacts.py's output")
