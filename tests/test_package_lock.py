"""The system's package lock (proposals/package-lifecycle.md §1; production.md D: replacement,
upgrade, uninstall). The lock is committed by the Configurator, from the operator's artifacts.
Workers host only locked packages, and the lock changes only by a compatible upgrade or an
uninstall nothing uses. Runs on the artifacts (``ENTELIA_ARTIFACTS``)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from deployment import until
from fixtures.pdf import document
from test_extensibility import add_docs

ALICE = "tok-alice"
REPO = Path(__file__).resolve().parent.parent


def read_pdf(d, sid: str, key: str) -> str:
    d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": key, "text": "read /users/alice/report.pdf"})
    return d.done(ALICE, sid, key)["result"]["ok"]["text"]


def version_2(tmp: Path, artifacts: Path, change) -> tuple[Path, dict]:
    """acme-pdf 0.2.0, changed by ``change(manifest)``, built and installed by ``artifacts.py add``
    into its own artifacts directory (the standard wheels copied in); its environment and manifest."""
    project = tmp / "acme-pdf-2"
    shutil.copytree(REPO / "examples" / "acme-pdf", project)
    py = project / "pyproject.toml"
    py.write_text(py.read_text().replace('version = "0.1.0"', 'version = "0.2.0"'))
    mf = project / "src" / "acme_pdf" / "entelia.yaml"
    manifest = yaml.safe_load(mf.read_text())
    manifest["metadata"]["version"] = "0.2.0"
    change(manifest)
    mf.write_text(yaml.safe_dump(manifest))
    out = tmp / "artifacts-2"
    (out / "wheels").mkdir(parents=True)
    for w in (artifacts / "wheels").glob("entelia*.whl"):
        shutil.copy(w, out / "wheels")
    shutil.copytree(artifacts / "catalog", out / "catalog", ignore=shutil.ignore_patterns("acme-pdf"))
    subprocess.run([sys.executable, str(REPO / "scripts" / "artifacts.py"), "add", str(out), str(project)], check=True)
    return out, manifest


def upgrade(d, key: str, manifest: dict, out: Path) -> dict:
    entry = json.loads((out / "lock.json").read_text())["acme/pdf"]
    return d.admin(key, "bootstrap:lookup", {"op": "upgrade", "package": "acme/pdf", "manifest": manifest,
                                             "digest": entry["digest"]})


@pytest.mark.artifacts
@pytest.mark.definition(add_docs, {"model": "pdf"})
def test_the_lock_admits_compatible_upgrades_only_and_workers_follow_it(deployment, tmp_path):
    d = deployment
    artifacts = d.envs.parent
    (d.dir / "ws" / "users" / "alice" / "report.pdf").write_bytes(document(["one page"]))
    sid = d.session(ALICE)
    assert read_pdf(d, sid, "t1") == "docs__text: 1 pages: one page"
    locked = d.admin("l1", "bootstrap:lookup", {"op": "lock"})["ok"]["lock"]
    assert locked == json.loads((artifacts / "lock.json").read_text())  # committed as the operator built it

    # a Worker whose installed files are not the locked ones is refused at start
    bad = json.loads((d.dir / "lock.json").read_text())
    bad["acme/pdf"]["digest"] = "0" * 64
    (tmp_path / "bad-lock.json").write_text(json.dumps(bad))
    cfg = {**json.loads(d.cfg.read_text()), "package_lock": str(tmp_path / "bad-lock.json")}
    (tmp_path / "bad.json").write_text(json.dumps(cfg))
    p = subprocess.run([str(d.envs / "acme-pdf" / "bin" / "python"), "-m", "entelia.worker_cli", "--packages", "acme/pdf",
                        d.server.url, str(d.server.dir / "worker.token"), str(tmp_path / "bad.json"), "acme-pdf-x"],
                       env=d.worker_env("acme-pdf"), capture_output=True, text=True, timeout=60)
    assert p.returncode != 0 and "installed files are not the locked ones" in p.stderr, p.stderr

    # incompatible: an operation removed; refused, the lock unchanged
    _, broken = version_2(tmp_path / "broken", artifacts, lambda m: m["programs"][0]["description"]["operations"].pop("text"))
    got = upgrade(d, "u1", broken, artifacts)
    assert got == {"refused": "incompatible: operation text of acme.pdf removed"}, got
    # uninstall: refused until provisioning is withdrawn, then while the plan creates its type (F.2 #8)
    lookup = "bootstrap:lookup"
    assert d.admin("x0", lookup, {"op": "uninstall", "package": "acme/pdf", "executors": 0}) == {"refused": "not_withdrawn"}
    assert d.admin("w1", lookup, {"op": "withdraw", "package": "acme/pdf"}) == {"ok": {"withdrawn": "acme/pdf"}}
    assert d.admin("x1", lookup, {"op": "uninstall", "package": "acme/pdf", "executors": 0}) == {"refused": "in_plan"}
    assert d.admin("a1", lookup, {"op": "allow", "package": "acme/pdf"}) == {"ok": {"allowed": "acme/pdf"}}

    # compatible: a new operation, states of version 1 still read (accepts [1, 2])
    def widen(m):
        m["programs"][0]["state"] = {"version": 2, "accepts": [1, 2]}
        m["programs"][0]["description"]["operations"]["pages"] = {
            "description": "The number of pages of a PDF document.",
            "input_schema": {"type": "object", "required": ["data"], "properties": {"data": {"type": "string"}}}}
    out2, manifest = version_2(tmp_path / "v2", artifacts, widen)
    got = upgrade(d, "u2", manifest, out2)
    assert got == {"ok": {"upgraded": "acme/pdf", "version": "0.2.0"}}, got
    lock = d.export_lock()
    assert lock["acme/pdf"]["version"] == "0.2.0" and lock["acme/pdf"]["types"] == {"acme.pdf": 2}
    old = d.workers["acme-pdf-1"]
    until(lambda: old.poll() is not None, 30, "the 0.1.0 Worker leaves")  # its package left the lock
    assert old.returncode == 3
    d.envs = out2 / "envs"  # the new environment for acme-pdf from here on
    d.start_worker("acme-pdf-2", "acme-pdf")
    time.sleep(1)
    assert d.workers["acme-pdf-2"].poll() is None  # 0.2.0 is locked: it runs
    assert read_pdf(d, sid, "t2") == "docs__text: 1 pages: one page"  # the same executor, served by 0.2.0
    [c] = [x for _, t, x, _ in d.states() if t == "std.configurator"]
    # the restore check: this lock needs acme/pdf 0.2.0, present among the new artifacts only
    check = [sys.executable, str(REPO / "scripts" / "artifacts.py"), "check-lock"]
    p = subprocess.run([*check, str(artifacts), str(d.dir / "lock.json")], capture_output=True, text=True)
    assert p.returncode != 0 and "acme/pdf 0.2.0: no wheel" in p.stderr, p.stderr
    assert subprocess.run([*check, str(out2), str(d.dir / "lock.json")], capture_output=True, text=True).returncode == 0
    assert [ch["out"] for ch in c["changes"]] == [got_ for got_ in (
        {"refused": "incompatible: operation text of acme.pdf removed"}, {"refused": "not_withdrawn"},
        {"ok": {"withdrawn": "acme/pdf"}}, {"refused": "in_plan"}, {"ok": {"allowed": "acme/pdf"}},
        {"ok": {"upgraded": "acme/pdf", "version": "0.2.0"}})]

    # the operator's tool counts the executors itself, from the Engine (F.2 #8): the docs service
    # the plan made is one, so the uninstall is refused in_use whatever anyone would have claimed
    tool = [sys.executable, str(REPO / "scripts" / "packages.py")]
    admin = tmp_path / "admin.token"
    admin.write_text(d.admin_token)
    engine, engine_admin = d.server.direct_url, str(d.server.dir / "admin.token")
    lock_file = tmp_path / "lock.json"
    lock_file.write_text(json.dumps(d.export_lock()))
    count = subprocess.run([*tool, "executors", engine, engine_admin, "acme/pdf", "--lock", str(lock_file)],
                           check=True, capture_output=True, text=True).stdout
    assert int(count) >= 1, count
    subprocess.run([*tool, "withdraw", engine, str(admin), "acme/pdf"], check=True, capture_output=True)
    p = subprocess.run([*tool, "uninstall", engine, str(admin), engine_admin, "acme/pdf"], capture_output=True, text=True)
    got = json.loads(p.stdout)
    assert p.returncode == 1 and got["executors"] == int(count) and got["answer"] == {"refused": "in_use"}, (p.stdout, p.stderr)
    assert d.export_lock()["acme/pdf"]["withdrawn"] is True  # still locked, still served by its executor
    subprocess.run([*tool, "allow", engine, str(admin), "acme/pdf"], check=True, capture_output=True)


def test_withdraw_allow_and_uninstall_are_separate_decisions():
    """Directive F.2 #8, the Configurator's decisions: withdrawal changes provisioning only; an
    uninstall needs the withdrawal first, no executor and no plan step; an upgrade keeps a
    withdrawal; allow undoes it."""
    from entelia_core.configurator import ConfiguratorState, lock_change
    entry = {"name": "acme/pdf", "version": "0.1.0", "digest": "d", "types": {"acme.pdf": 1}, "ops": {}}
    s = ConfiguratorState(lock={"acme/pdf": entry}, plan=[])
    assert lock_change(s, {"op": "uninstall", "package": "acme/pdf", "executors": 0}) == ({"refused": "not_withdrawn"}, entry)
    out, withdrawn = lock_change(s, {"op": "withdraw", "package": "acme/pdf"})
    assert out == {"ok": {"withdrawn": "acme/pdf"}} and withdrawn == {**entry, "withdrawn": True}
    s.lock = {"acme/pdf": withdrawn}
    assert lock_change(s, {"op": "uninstall", "package": "acme/pdf", "executors": 1})[0] == {"refused": "in_use"}
    assert lock_change(s, {"op": "uninstall", "package": "acme/pdf", "executors": 0}) == ({"ok": {"uninstalled": "acme/pdf"}}, None)
    assert lock_change(s, {"op": "allow", "package": "acme/pdf"}) == ({"ok": {"allowed": "acme/pdf"}}, {**entry, "withdrawn": False})
    assert lock_change(s, {"op": "withdraw", "package": "nope"})[0] == {"refused": "not_locked"}


def test_a_provider_refuses_a_withdrawn_type_and_provisions_it_again_when_allowed(tmp_path):
    """Directive F.2 #8: a provider reads the lock its Worker follows; a withdrawn package's
    types are refused ``withdrawn`` (existing executors are not touched: nothing here ends them)."""
    from types import SimpleNamespace

    from entelia_core.provider import ConfiguredProvider, ProviderState
    from entelia_std import runtime
    lock = tmp_path / "lock.json"
    entry = {"name": "entelia/sandbox", "version": "0.1.0", "types": {"std.sandbox": 1}}
    lock.write_text(json.dumps({"entelia/sandbox": {**entry, "withdrawn": True}}))
    saved = runtime.config()
    runtime.configure({**saved, "package_lock": str(lock)})
    try:
        c = SimpleNamespace(state=ProviderState(policies={"std.sandbox": {"init": {}, "overrides": {}}}))
        req = {"op": "prov", "type": "std.sandbox", "def": {}}
        assert ConfiguredProvider.refusal(c, req) == "withdrawn"
        time.sleep(0.01)
        lock.write_text(json.dumps({"entelia/sandbox": {**entry, "withdrawn": False}}))
        import os
        os.utime(lock, ns=(time.time_ns(), time.time_ns()))
        assert ConfiguredProvider.refusal(c, req) != "withdrawn"
    finally:
        runtime.configure(saved)


@pytest.mark.artifacts
def test_prune_deletes_only_wheels_no_kept_lock_names(tmp_path):
    """Directive F.2 #8: deleting an artifact is apart from uninstalling. A wheel named by the
    current lock or a retained backup's lock is kept; the SDK and entelia-std are never pruned;
    without a lock nothing is deleted."""
    import os
    artifacts = Path(os.environ["ENTELIA_ARTIFACTS"])
    out = tmp_path / "a"
    shutil.copytree(artifacts / "wheels", out / "wheels")
    lock = json.loads((artifacts / "lock.json").read_text())
    script = [sys.executable, str(REPO / "scripts" / "artifacts.py"), "prune", str(out)]
    assert subprocess.run(script, capture_output=True).returncode != 0  # no lock given: refused
    current, backup = tmp_path / "current.json", tmp_path / "backup.json"
    current.write_text(json.dumps({k: v for k, v in lock.items() if k != "acme/pdf"}))
    backup.write_text(json.dumps({"acme/pdf": lock["acme/pdf"]}))
    before = sorted(p.name for p in (out / "wheels").iterdir())
    subprocess.run([*script, str(current), str(backup)], check=True)
    assert sorted(p.name for p in (out / "wheels").iterdir()) == before  # every one named by a kept lock
    got = subprocess.run([*script, str(current)], check=True, capture_output=True, text=True).stdout
    left = sorted(p.name for p in (out / "wheels").iterdir())
    assert [line.split()[1] for line in got.splitlines()] == sorted(set(before) - set(left))
    assert not any(n.startswith("acme_pdf") for n in left) and any(n.startswith("acme_pdf") for n in before)
    assert any(n.startswith("entelia-") or n.startswith("entelia_std") for n in left)
