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
    d.post(ALICE, sid, key, {"text": "read /users/alice/report.pdf"})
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
    n = manifest["programs"][0]["state"]["version"]  # the states its code writes say the version it declares
    code, init = project / "src" / "acme_pdf" / "__init__.py", project / "src" / "acme_pdf" / "init" / "acme.pdf.json"
    code.write_text(code.read_text().replace("format: int = 2", f"format: int = {n}"))
    init.write_text(init.read_text().replace('"format": 2', f'"format": {n}'))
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
    # uninstall: refused until provisioning is withdrawn, then until every provider acknowledged the
    # withdrawal, then while the plan creates its type (package-switch.md C3, C4)
    lookup = "bootstrap:lookup"
    assert d.admin("x0", lookup, {"op": "uninstall", "package": "acme/pdf", "disabled": []}) == {"refused": "not_withdrawn"}
    assert d.admin("w1", lookup, {"op": "withdraw", "package": "acme/pdf"}) == {"ok": {"withdrawn": "acme/pdf", "policy": 1}}
    assert d.admin("x1", lookup, {"op": "uninstall", "package": "acme/pdf", "disabled": []}) == {"refused": "not_acknowledged"}
    assert d.admin("k1", lookup, {"op": "acknowledged", "version": 1, "providers": ["sandbox"]}) == {"ok": {"complete": 1}}
    assert d.admin("x2", lookup, {"op": "uninstall", "package": "acme/pdf", "disabled": []}) == {"refused": "in_plan"}
    assert d.admin("a1", lookup, {"op": "allow", "package": "acme/pdf"}) == {"ok": {"allowed": "acme/pdf", "policy": 2}}

    # compatible: a new operation, states of version 2 still read (accepts [2, 3])
    def widen(m):
        m["programs"][0]["state"] = {"version": 3, "accepts": [2, 3]}
        m["programs"][0]["description"]["operations"]["pages"] = {
            "description": "The number of pages of a PDF document.",
            "input_schema": {"type": "object", "required": ["data"], "properties": {"data": {"type": "string"}}}}
    out2, manifest = version_2(tmp_path / "v2", artifacts, widen)
    got = upgrade(d, "u2", manifest, out2)
    assert got == {"ok": {"upgraded": "acme/pdf", "version": "0.2.0"}}, got
    lock = d.export_lock()
    assert lock["acme/pdf"]["version"] == "0.2.0" and lock["acme/pdf"]["types"] == {"acme.pdf": 3}
    old = d.workers["acme-pdf-1"]
    until(lambda: old.poll() is not None, 30, "the 0.1.0 Worker leaves")  # its package left the lock
    assert old.returncode == 3
    d.envs = out2 / "envs"  # the new environment for acme-pdf from here on
    d.start_worker("acme-pdf-2", "acme-pdf")
    time.sleep(1)
    assert d.workers["acme-pdf-2"].poll() is None  # 0.2.0 is locked: it runs
    assert read_pdf(d, sid, "t2") == "docs__text: 1 pages: one page"  # the same executor, served by 0.2.0
    [c] = [x for _, t, x, _ in d.states() if t == "std.configurator"]
    # the restore check (entelia-packages check-lock): this lock needs acme/pdf 0.2.0, present among the new artifacts only
    check = [str(Path(sys.executable).parent / "entelia-packages"), "check-lock"]
    lock_file = tmp_path / "lock.json"
    lock_file.write_text(json.dumps(d.export_lock()))
    p = subprocess.run([*check[:1], "--artifacts", str(artifacts), *check[1:], str(lock_file)], capture_output=True, text=True)
    assert p.returncode != 0 and "acme/pdf 0.2.0: no wheel" in p.stderr, p.stderr
    p = subprocess.run([*check[:1], "--artifacts", str(out2), *check[1:], str(lock_file)], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert [ch["out"] for ch in c["changes"] if ch["op"] != "run"] == [
        {"refused": "incompatible: operation text of acme.pdf removed"}, {"refused": "not_withdrawn"},
        {"ok": {"withdrawn": "acme/pdf", "policy": 1}}, {"refused": "not_acknowledged"}, {"ok": {"complete": 1}},
        {"refused": "in_plan"}, {"ok": {"allowed": "acme/pdf", "policy": 2}},
        {"ok": {"upgraded": "acme/pdf", "version": "0.2.0"}}]


def test_withdraw_allow_and_uninstall_are_separate_decisions():
    """Directive F.2 #8 and package-switch.md C3/C4, the Configurator's decisions: withdrawal changes
    provisioning only, as a new policy version; an uninstall needs the withdrawal, every managed
    provider's acknowledgement of it, the supervisor's disabled credentials and no plan step; an
    upgrade keeps a withdrawal; allow undoes it. Nothing is ever deleted: the entry moves to
    ``uninstalled``."""
    from entelia_core.configurator import ConfiguratorState, lock_change
    entry = {"name": "acme/pdf", "version": "0.1.0", "digest": "d", "types": {"acme.pdf": 2}, "ops": {}}
    s = ConfiguratorState(lock={"acme/pdf": entry}, plan=[])
    gone = {"op": "uninstall", "package": "acme/pdf", "disabled": ["pkg-acme-pdf-0.1.0-d-x"]}
    assert lock_change(s, gone) == {"refused": "not_withdrawn"}
    assert lock_change(s, {"op": "withdraw", "package": "acme/pdf"}) == {"ok": {"withdrawn": "acme/pdf", "policy": 1}}
    assert s.lock["acme/pdf"] == {**entry, "withdrawn": True, "withdrawn_at": 1}
    assert s.policy["withdrawn"] == ["acme.pdf"] and s.policy["log"] == [[1, "withdraw", ["acme.pdf"]]]
    assert lock_change(s, {"op": "withdraw", "package": "acme/pdf"})["ok"]["policy"] == 1  # no new version
    assert lock_change(s, gone) == {"refused": "not_acknowledged"}  # a provider may still provision it
    assert lock_change(s, {"op": "acknowledged", "version": 2, "providers": []}) == {"refused": "bad_request"}
    assert lock_change(s, {"op": "acknowledged", "version": 1, "providers": ["sandbox"]}) == {"ok": {"complete": 1}}
    assert lock_change(s, {**gone, "disabled": None}) == {"refused": "not_disabled"}  # every other premise holds
    s.plan = [{"id": "create:docs", "to": "root", "req": {"op": "create", "type": "acme.pdf"}}]
    assert lock_change(s, gone) == lock_change(s, {**gone, "disabled": None}) == {"refused": "in_plan"}
    s.plan = []
    assert lock_change(s, gone) == {"ok": {"uninstalled": "acme/pdf", "types": ["acme.pdf"]}}
    assert "acme/pdf" not in s.lock and s.uninstalled["acme/pdf"]["disabled"] == gone["disabled"]
    s.lock = {"acme/pdf": {**entry, "withdrawn": True, "withdrawn_at": 1}}
    assert lock_change(s, {"op": "allow", "package": "acme/pdf"}) == {"ok": {"allowed": "acme/pdf", "policy": 2}}
    assert s.lock["acme/pdf"]["withdrawn"] is False and s.policy["withdrawn"] == []
    assert lock_change(s, {"op": "withdraw", "package": "nope"}) == {"refused": "not_locked"}


def test_a_switch_keeps_a_withdrawal_made_before_it_or_during_it():
    """C2 with C3: a new version never allows provisioning again by itself. A withdrawal made before
    the switch, or while it is ``prepared``, is on the entry the switch makes current; a type the
    version adds is withdrawn with it, as a policy version the providers must acknowledge; a
    package installed again after a withdrawn uninstall is withdrawn still."""
    from entelia_core.configurator import ConfiguratorState, lock_change
    from entelia_std import lock as L

    def manifest(version: str, *types: str) -> dict:
        return {"metadata": {"name": "acme/pdf", "version": version},
                "programs": [{"type": t, "description": {"operations": {}}} for t in types]}

    def switched(s: ConfiguratorState, m: dict, during=None) -> dict:
        sw = lock_change(s, {"op": "prepare", "package": "acme/pdf", "manifest": m, "digest": "d2",
                             "generation": s.generation})["ok"]["switch"]
        if during:
            during()
        for phase in ("fencing", "activating", "active"):
            out = lock_change(s, {"op": "advance", "package": "acme/pdf", "id": sw["id"], "phase": phase, "evidence": {}})
            assert "ok" in out, out
        return s.lock["acme/pdf"]
    v1, v2 = manifest("0.1.0", "acme.pdf"), manifest("0.2.0", "acme.pdf", "acme.new")
    withdraw = {"op": "withdraw", "package": "acme/pdf"}

    for when in ("before", "during"):
        s = ConfiguratorState(lock={"acme/pdf": L.entry(v1, "d1")}, plan=[])
        if when == "before":
            lock_change(s, withdraw)
        e = switched(s, v2, None if when == "before" else lambda: lock_change(s, withdraw))
        assert (e["version"], e["withdrawn"], e["withdrawn_at"]) == ("0.2.0", True, 2), (when, e)
        assert s.policy["withdrawn"] == ["acme.new", "acme.pdf"] and s.policy["version"] == 2
        assert lock_change(s, {"op": "uninstall", "package": "acme/pdf", "disabled": []}) == {"refused": "not_acknowledged"}
    lock_change(s, {"op": "acknowledged", "version": 2, "providers": ["p"]})
    assert "ok" in lock_change(s, {"op": "uninstall", "package": "acme/pdf", "disabled": []})
    e = switched(s, v2)  # installed again
    assert e["withdrawn"] is True and s.policy["version"] == 2
    assert "ok" in lock_change(s, {"op": "allow", "package": "acme/pdf"}) and s.policy["withdrawn"] == []
    s = ConfiguratorState(lock={"acme/pdf": L.entry(v1, "d1")}, plan=[])
    assert not switched(s, v2).get("withdrawn") and s.policy["version"] == 0  # nothing withdrawn: nothing added


def test_a_provider_refuses_a_withdrawn_type_from_its_committed_policy(tmp_path):
    """C3: a provider refuses a withdrawn type from its own committed state, whatever any file
    says (a Worker with no lock file, or a stale one, changes nothing). Only its administrative end
    changes the policy, one version at a time; a repeat is acknowledged unchanged."""
    from entelia.testing.system import System
    from entelia_core.provider import ConfiguredProvider, ProviderState
    from entelia_core.registry import Registry
    from entelia_std import protocol as P
    from entelia_std import runtime
    s = System([ConfiguredProvider, Registry])
    (a, admin), (b, service) = s.channel(), s.channel()
    s.add("p", ConfiguredProvider, ProviderState(policies={"std.registry": {"init": {}, "overrides": {}}}, admin=admin), [admin, service])
    u, keys = s.outside("u", [a, b]), iter(range(100))

    def ask(end, op, **fields) -> dict:
        u.send(end, P.Call(next(keys), {"op": op, **fields}))
        s.run()
        [m] = u.read(P.Reply)
        return m.out

    prov = lambda: P.outcome(out := ask(b, "prov", type="std.registry", **{"def": {}})) == "ok" or out["refused"]  # noqa: E731
    lock = tmp_path / "lock.json"  # a lock file saying the opposite: never read
    lock.write_text(json.dumps({"entelia/core": {"types": {"std.registry": 1}, "withdrawn": False}}))
    saved = runtime.config()
    runtime.configure({**saved, "package_lock": str(lock)})
    try:
        assert prov() is True
        w = {"types": ["std.registry"], "version": 1}
        assert ask(b, "withdraw", **w) == {"refused": "not_permitted"} and s.state("p").policy_version == 0
        assert ask(a, "withdraw", **{**w, "version": 2}) == {"refused": "version_gap"}
        for _ in range(2):  # the second: a repeat, acknowledged as it stands
            assert ask(a, "withdraw", **w) == {"ok": {"version": 1, "withdrawn": ["std.registry"], "complete": True}}
        assert prov() == "withdrawn"
        lock.unlink()  # no file at all: still refused
        assert prov() == "withdrawn"
        assert ask(a, "allow", **{**w, "version": 2}) == {"ok": {"version": 2, "withdrawn": [], "complete": True}}
        assert prov() is True and ask(a, "policy") == {"ok": {"version": 2, "withdrawn": [], "complete": 2, "subs": []}}
        assert s.state("p").changes == []       # no provider below lacks one (P8)
    finally:
        runtime.configure(saved)
