"""Every Worker the tests start names the packages it hosts. Without ``--packages`` a Worker hosts every installed
package, and the tests' PYTHONPATH installs the independent implementations (conftest) beside the SEL: their manifests
name the SDK's Worker runtime, the SEL's name ``entelia_std.runtime:serve``, and such a Worker refuses to start
("the packages name different Worker runtimes") and answers nothing."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from deployment import SEL_PACKAGES
from entelia.packages import PackageError, hosted

HERE = Path(__file__).resolve().parent


def test_sel_packages_host_one_runtime():
    assert hosted(SEL_PACKAGES).worker == "entelia_std.runtime:serve"
    with pytest.raises(PackageError, match="different Worker runtimes"):
        hosted()  # every installed package: the independent ones too


def test_every_worker_start_names_its_packages():
    unnamed = [f"{p.relative_to(HERE)}:{s.group(0)[:60]}" for p in HERE.rglob("*.py") if p.name != Path(__file__).name
               for s in re.finditer(r'"entelia\.worker_cli",[^\]]*', p.read_text()) if '"--packages"' not in s.group(0)]
    assert unnamed == []
