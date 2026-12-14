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
    # uninstall: refused while the plan creates its type
    assert d.admin("x1", "bootstrap:lookup", {"op": "uninstall", "package": "acme/pdf", "executors": 0}) == {"refused": "in_plan"}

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
        {"refused": "incompatible: operation text of acme.pdf removed"}, {"refused": "in_plan"},
        {"ok": {"upgraded": "acme/pdf", "version": "0.2.0"}})]
