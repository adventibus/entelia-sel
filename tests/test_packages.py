"""M2-A acceptance (docs/plans/platform-design.md §11): independently packaged programs are loaded
through entry points, with no hard-coded program list, and executed by different Worker pools on
the same Engine; work of a pool waits for that pool and resumes after its Worker is replaced."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from deployment import POOLS, until
from entelia import packages

ALICE = "tok-alice"
REPO = Path(__file__).resolve().parents[1]
EXPECTED = {
    "entelia/core": {"std.registry", "std.provider", "std.admin", "std.configurator", "std.wait"},
    "entelia/session": {"std.sessions", "std.session"},
    "entelia/agent": {"std.agent"},
    "entelia/model": {"std.model"},
    "entelia/workspace": {"std.workspace"},
    "entelia/sandbox": {"std.sandbox"},
    "entelia/mcp": {"std.mcp"},
    "entelia/auth": {"std.auth"},
    "entelia/interaction": {"std.ui"},
}


def test_the_installed_packages_are_found_by_their_entry_points():
    found = {n: p for n, p in packages.installed().items() if n.startswith("entelia/")}  # SEL's own (independent/: not)
    assert {n: set(p.programs) for n, p in found.items()} == EXPECTED
    # the standard types together leave no interface to others: a property of this set, reported by
    # the diagnostic, never required of a Worker's environment (worker-package.md §4)
    assert packages.unmet([t for p in found.values() for t in p.programs]) == {}
    # the pools of the tests are disjoint and cover every installed package
    pooled = [n for names in POOLS.values() for n in names]
    assert sorted(pooled) == sorted(found) and len(pooled) == len(set(pooled))


def test_a_worker_hosts_only_the_packages_it_is_given():
    hosting = packages.hosted(["entelia/sandbox", "entelia/model"])
    assert hosting.worker == "entelia_std.runtime:serve"  # the SEL Worker runtime, named by the manifests
    types = sorted(p.type for p in hosting.programs)
    assert types == ["std.model", "std.sandbox"]
    with pytest.raises(packages.PackageError, match="not installed: entelia/nope"):
        packages.hosted(["entelia/nope"])


def test_no_program_list_and_no_imports_between_packages():
    """The shared library names no program, and a package imports no other package: they create
    each other's types by name, from their descriptors (worker-package.md §5)."""
    import entelia_std
    assert not hasattr(entelia_std, "PROGRAMS")
    modules = {f"entelia_{d.name}" for d in (REPO / "packages").iterdir() if d.is_dir()}
    for path in [*(REPO / "std" / "src").rglob("*.py"), *(REPO / "packages").rglob("*.py")]:
        rel = path.relative_to(REPO).parts           # a file of packages/<name>/ (its tests too) is entelia_<name>'s own
        own = f"entelia_{rel[1]}" if rel[0] == "packages" else None
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else []
            for name in names:
                top = name.split(".")[0]
                assert top not in modules or top == own, f"{path.relative_to(REPO)} imports {name}"


def test_pools_run_their_own_types_and_recover_after_replacement(deployment):
    """The tools pool's Worker is killed while the Sandbox command runs. No other pool takes the
    Sandbox: its call stays open (the right is offered only to Workers hosting ``std.sandbox``).
    A replacement tools Worker answers ``uncertain`` (H_NR); the Agent does not repeat it
    (production.md decision 1) and the task completes, reporting the uncertain call. Every Worker's log is checked when the deployment stops: none was offered a type
    its pool does not host."""
    d = deployment
    hold = d.dir / "hold"
    hold.write_text("")
    sid = d.session(ALICE)
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    log = d.dir / "sandbox.log"
    until(lambda: log.exists() and log.read_text().strip(), what="the run started")
    d.kill_worker("tools-1")
    hold.unlink()
    time.sleep(4)  # two leases: the Sandbox is offerable, but no Worker left hosts its type

    def sandbox_runs() -> list[dict]:
        return [e for _, t, x, _ in d.states() if t == "std.sandbox" for e in x["record"] if e["job"]["req"]["op"] == "run"]
    assert [e["st"] for e in sandbox_runs()] == ["intent"], sandbox_runs()
    assert d.request(ALICE, sid, "t1")["status"] == "dispatched"

    d.start_worker("tools-2", "tools")
    prompt = d.prompted(ALICE, sid)["prompts"][0]["prompt"]  # the agents pool asks the user
    d.respond(ALICE, sid, prompt, "r1", "yes")
    ok = d.done(ALICE, sid, "t1")["result"]["ok"]
    assert "lines: ?" in ok["text"] and [u["what"]["tool"] for u in ok["unknown"]] == ["sandbox__run"], ok
    runs = [json.loads(r) for r in log.read_text().splitlines()]
    assert len(runs) == 1, runs  # started once, never again
    assert [e["st"] for e in sandbox_runs()] == ["uncertain"]
    hosting = {p.name: p.read_text() for p in d.logs}
    assert all("hosting " in text for text in hosting.values()), hosting.keys()


@pytest.mark.artifacts
def test_every_package_runs_from_its_own_environment_installed_from_wheels(deployment):
    """production.md D (artifacts, installation and hosting): every standard package is built as a
    wheel, locked with hashes (native wheels among its dependencies), installed into an environment
    of its own (scripts/artifacts.py), and hosted by a Worker of its own started from it. A session
    task uses all of them. Each Worker's packages are imported from its environment, never from
    this repository, and an environment holds no other standard package."""
    d = deployment
    standard = ["agent", "auth", "control", "interaction", "mcp", "model", "sandbox", "workspace"]
    assert set(standard) <= set(d.pools), d.pools  # and any independent package added (``artifacts.py add``)
    assert d.pools["control"] == ["entelia/core", "entelia/session"]  # std.sessions has no descriptor
    sid = d.session(ALICE)
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    prompt = d.prompted(ALICE, sid)["prompts"][0]["prompt"]
    d.respond(ALICE, sid, prompt, "r1", "yes")
    text = d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    assert "lines: 3" in text and "words:" in text, text
    for name, proc in d.workers.items():
        pool = name.rsplit("-", 1)[0]
        # the interpreter path it was started with (every venv's python resolves to the same base
        # interpreter, so the resolved executable says nothing about the environment)
        argv0 = Path(f"/proc/{proc.pid}/cmdline").read_bytes().split(b"\0")[0].decode()
        assert argv0 == str(d.envs / pool / "bin" / "python"), (name, argv0)
        mine = [p.replace("/", "_") for p in d.pools[pool]]  # entelia/core: entelia_core
        code = subprocess.run([str(d.envs / pool / "bin" / "python"), "-I", "-c",
                               "import importlib; print(*[importlib.import_module(m).__file__ for m in %r])"
                               % (mine + ["entelia_std", "entelia"])],
                              capture_output=True, text=True, check=True).stdout.split()
        assert len(code) == len(mine) + 2 and all(path.startswith(str(d.envs / pool)) for path in code), code
        others = [p.replace("/", "_") for q, ps in d.pools.items() if q != pool for p in ps]
        leaked = subprocess.run([str(d.envs / pool / "bin" / "python"), "-I", "-c",
                                 "import importlib.util as u; print([p for p in %r if u.find_spec(p)])" % others],
                                capture_output=True, text=True, check=True).stdout.strip()
        assert leaked == "[]", (pool, leaked)
