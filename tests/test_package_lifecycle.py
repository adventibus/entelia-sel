"""The package lifecycle (proposals/package-switch.md revision 2 with its C3 correction; production.md
§8.5, §8.6).

C3, Option A, needs no Engine change: every provider a definition makes holds an administrative
end, whose dual the Admin User keeps; withdrawal is the provider's committed, versioned policy,
changed only through that end and acknowledged; a ``prov`` of a withdrawn type is refused at intake
from that state; sub-providers inherit it; a restore brings back the end and the policy together.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from deployment import until
from entelia_std.protocol import state_of
from fixtures.pdf import document
from test_extensibility import add_docs
from test_package_lock import read_pdf

HERE = Path(__file__).resolve().parent
ALICE = "tok-alice"
ADMIN_END = "bootstrap:run:admin:sandbox"
SANDBOX = ["std.sandbox"]


def admin_state(d) -> tuple[dict, int, int]:
    """The Admin User's committed state, the journal length and the generation it was read at."""
    r = httpx.get(f"{d.server.url}/v1/external/admin/data", headers={"Authorization": f"Bearer {d.admin_token}"}).json()
    return state_of(r["data"])[1], r["journal_length"], r["generation"]


def providers(d) -> dict[str, dict]:
    """Every provider's state, by executor."""
    return {e: x for e, t, x, _ in d.states() if t == "std.provider"}


def sandbox_provider(d) -> dict:
    [p] = [x for x in providers(d).values() if "std.sandbox" in x["policies"] and x.get("parent") is None
           and x.get("admin") is not None and "std.provider" not in x["policies"]]
    return p


def test_each_provider_gets_an_admin_end_and_withdrawal_is_its_committed_policy(deployment):
    """The definition's provider holds an administrative end from its creation and the Admin User
    its dual. ``withdraw``/``allow``/``policy`` are refused through a service channel, where ``prov``
    keeps working; through the admin end each change is a version, acknowledged. A ``prov`` of a
    withdrawn type is refused at intake, through any end, admin end included; allowed again, it is
    served through the admin end too."""
    d = deployment
    ends = admin_state(d)[0]["ends"]
    assert ADMIN_END in ends and "bootstrap:run:admin:sandbox:peer" not in ends
    listed = d.admin("ls", "root", {"op": "list", "filter": {}})["ok"]["entries"]
    assert not any(n.endswith(".admin") for n, _ in listed), listed  # the entry moved into the provider
    p = sandbox_provider(d)
    assert p["policy_version"] == 0 and p["withdrawn"] == [] and p["admin"] is not None

    assert "ok" in d.admin("svc", "root", {"op": "lookup", "name": "sandbox"})  # a service channel
    w1 = {"op": "withdraw", "types": SANDBOX, "version": 1}
    assert d.admin("svc-w", "svc", w1) == {"refused": "not_permitted"}
    assert d.admin("svc-p", "svc", {"op": "policy"}) == {"refused": "not_permitted"}
    assert d.admin("svc-a", "svc", {"op": "allow", "types": SANDBOX, "version": 1}) == {"refused": "not_permitted"}
    assert sandbox_provider(d)["policy_version"] == 0

    assert d.admin("p0", ADMIN_END, {"op": "policy"}) == {"ok": {"version": 0, "withdrawn": [], "complete": 0, "subs": []}}
    assert d.admin("gap", ADMIN_END, {**w1, "version": 2}) == {"refused": "version_gap"}
    assert d.admin("w1", ADMIN_END, w1) == {"ok": {"version": 1, "withdrawn": SANDBOX, "complete": True}}
    assert d.admin("w1-again", ADMIN_END, w1) == {"ok": {"version": 1, "withdrawn": SANDBOX, "complete": True}}  # as it stands
    prov = {"op": "prov", "type": "std.sandbox", "def": {}}
    assert d.admin("prov-svc", "svc", prov) == {"refused": "withdrawn"}
    assert d.admin("prov-adm", ADMIN_END, prov) == {"refused": "withdrawn"}
    made = len([x for _, t, x, _ in d.states() if t == "std.sandbox"])    # the provider keeps no count (provider.md change 1)

    assert d.admin("a2", ADMIN_END, {"op": "allow", "types": SANDBOX, "version": 2}) == {"ok": {"version": 2, "withdrawn": [], "complete": True}}
    assert "ok" in d.admin("prov-adm-2", ADMIN_END, prov)  # prov through the admin end as well
    assert "ok" in d.admin("prov-svc-2", "svc", prov)
    p = sandbox_provider(d)
    assert len([x for _, t, x, _ in d.states() if t == "std.sandbox"]) == made + 2
    assert p["changes"] == []     # no provider below lacks a change (P8)


def test_a_withdrawal_reaches_a_sessions_agents_provider_before_the_admins_ok(deployment):
    """session.md change 1: a session's ``agents`` and ``sandbox`` Providers are provisioned by ``prov`` of the managed
    ``session_agents`` and ``session_sandboxes``, so each is below one of them: it got its policies from the
    ``$template`` unresolved (provider.md change 5), its ``parent`` is the dual of its registry entry, and a withdrawal
    through the Admin User's end is acknowledged ``complete`` only once the session's Provider applied it."""
    d = deployment
    sid = d.session(ALICE)
    (agents,) = [x for x in providers(d).values() if "std.agent" in x["policies"] and x.get("parent") is not None]
    (boxes,) = [x for x in providers(d).values() if "std.sandbox" in x["policies"] and x.get("parent") is not None]
    assert boxes["policies"]["std.sandbox"]["init"]["spawn"] == {"$ref": "self"}  # the session Provider's to fill
    assert boxes["policies"]["std.sandbox"]["init"]["handover"] == {"$ref": "handover"}
    assert agents["withdrawn"] == [] and agents["admin"] is not None
    end = "bootstrap:run:admin:session_agents"
    w1 = {"op": "withdraw", "types": ["std.agent"], "version": 1}
    assert d.admin("sa-w1", end, w1) == {"ok": {"version": 1, "withdrawn": ["std.agent"], "complete": True}}
    (agents,) = [x for x in providers(d).values() if "std.agent" in x["policies"] and x.get("parent") is not None]
    assert agents["withdrawn"] == ["std.agent"] and agents["policy_version"] == 1  # applied before the ok
    page = d.admin("sa-p", end, {"op": "policy"})["ok"]
    assert page["complete"] == 1 and [b["version"] for b in page["subs"]] == [1]
    assert d.admin("sa-a2", end, {"op": "allow", "types": ["std.agent"], "version": 2})["ok"]["complete"] is True
    assert d.call("GET", f"/v1/sessions/{sid}", ALICE)[0] == 200


def test_the_admin_user_holds_auths_settlement_end_and_it_only_settles(deployment):
    """admin.md B.9 change 3: the bootstrap gives the Admin User ``bootstrap:run:settle:auth``, through which Auth's
    ``unsettled`` and ``resolve`` answer and ``session``, ``revoke`` and ``grantAdmin`` are refused ``not_permitted``."""
    d = deployment
    ends = admin_state(d)[0]["ends"]
    end = "bootstrap:run:settle:auth"
    assert end in ends and f"{end}:peer" not in ends and "bootstrap:run:admin:auth" not in ends
    assert "ok" in d.admin("st-u", end, {"op": "unsettled"})
    resolved = d.admin("st-r", end, {"op": "resolve", "call_id": "none", "resolution": "not_happened"})
    assert resolved.get("refused") != "not_permitted", resolved    # answered on its merits (no such call)
    for k, req in enumerate([{"op": "session", "principal": "alice"}, {"op": "revoke", "principal": "alice"}, {"op": "grantAdmin"}]):
        assert d.admin(f"st-x{k}", end, req) == {"refused": "not_permitted"}


SPLIT_CONTROL = {"core": ["entelia/core"], "session": ["entelia/session"],
                 "agents": ["entelia/agent", "entelia/model", "entelia/interaction"],
                 "tools": ["entelia/workspace", "entelia/sandbox", "entelia/mcp", "entelia/auth"]}


def provisioned_sandbox(doc: dict) -> None:
    """The session's Sandbox provisioned by the definition's provider (session.md, kind ``provisioned``): the
    standard definition now gives each Agent its own through a session provider, so no ``prov`` reaches the
    definition's provider from a session there; this operator's change restores the provisioned path."""
    sessions = doc["services"]["sessions"]["init"]
    sessions["grants"]["sandbox"] = "$grant:sandbox"
    sessions["services"] = [s for s in sessions["services"] if s["name"] != "sandbox"] + [{
        "name": "sandbox", "kind": "provisioned", "grant": "sandbox",
        "call": {"op": "prov", "type": "std.sandbox", "def": {}},
        "bind": {"op": "bind", "field": "ws", "grant": "workspace",
                 "call": {"op": "narrow", "prefix": "/users/{principal}", "mode": "rw"}},
        "end": {"op": "dispose"}, "lend": {"op": "narrow"}}]


@pytest.mark.pools(SPLIT_CONTROL)
@pytest.mark.definition(provisioned_sandbox, {})
def test_a_delayed_provisioning_is_refused_and_a_restore_brings_the_policy_back(deployment):
    """A session asked for before the withdrawal, whose ``prov`` reaches the provider after it, is
    refused ``withdrawn`` (the provider reads its own committed policy; no Worker has a lock file
    here at all). A restore to before the withdrawal brings back the provider's end and its policy
    of then: it provisions again; a restore to after it brings the withdrawal back."""
    d = deployment
    d.kill_worker("session-1")  # the Session Provider's Worker: the session waits
    _, before, _ = admin_state(d)

    status, body = d.call("POST", "/v1/sessions", ALICE)  # asked now, created only later
    assert status == 202, body
    sid = body["session"]
    assert d.admin("w1", ADMIN_END, {"op": "withdraw", "types": SANDBOX, "version": 1})["ok"]["version"] == 1
    _, withdrawn_at, _ = admin_state(d)
    d.start_worker("session-2", "session")

    def failed():
        [s] = [x for _, t, x, _ in d.states() if t == "std.sessions"]
        return s["sessions"].get(sid, {}).get("status") in ("failed",)
    until(failed, 60, "the session's provisioning refused")
    assert not [x for _, t, x, _ in d.states() if t == "std.sandbox"], "none made"

    admin = d.server.admin()
    admin.restore(withdrawn_at)  # just after the withdrawal: it comes back from the committed state
    p = sandbox_provider(d)
    assert p["policy_version"] == 1 and p["withdrawn"] == SANDBOX
    assert d.admin("prov-again", ADMIN_END, {"op": "prov", "type": "std.sandbox", "def": {}}) == {"refused": "withdrawn"}

    admin.restore(before)  # before it (an earlier point of the same history): the policy of then, the end with it
    p = sandbox_provider(d)
    assert p["policy_version"] == 0 and p["withdrawn"] == []
    assert ADMIN_END in admin_state(d)[0]["ends"]
    assert d.admin("p-restored", ADMIN_END, {"op": "policy"})["ok"]["version"] == 0
    assert "ok" in d.admin("prov-restored", ADMIN_END, {"op": "prov", "type": "std.sandbox", "def": {}})


def nest(doc: dict) -> None:
    """A provider of providers: each sub-provider provisions Sandboxes."""
    doc["services"]["nest"] = {"type": "std.provider", "init": {"policies": {"std.provider": {
        "init": {"policies": {"std.sandbox": {"init": {"driver": "${sandbox_driver}"}, "overrides": {}}}},
        "overrides": {}}}}}


@pytest.mark.definition(nest, {})
def test_sub_providers_inherit_the_policy_and_acknowledge_each_change(deployment):
    """A provider made by a managed provider inherits its policy and an administrative end the
    parent keeps. A change through the parent's admin end is relayed to it and acknowledged only
    once it acknowledged; one made after a withdrawal starts withdrawn."""
    d = deployment
    end = "bootstrap:run:admin:nest"
    assert "ok" in d.admin("nest", "root", {"op": "lookup", "name": "nest"})
    assert "ok" in d.admin("sub1", "nest", {"op": "prov", "type": "std.provider", "def": {}})
    prov = {"op": "prov", "type": "std.sandbox", "def": {}}
    assert "ok" in d.admin("s1", "sub1", prov)
    assert d.admin("w1", end, {"op": "withdraw", "types": SANDBOX, "version": 1}) == {"ok": {"version": 1, "withdrawn": SANDBOX, "complete": True}}
    subs = [x for x in providers(d).values() if x.get("policy_version") == 1 and "std.provider" not in x["policies"]
            and x.get("admin") is not None and "std.sandbox" in x["policies"] and not x.get("parent")]
    assert any(x["withdrawn"] == SANDBOX for x in subs), subs
    assert d.admin("s2", "sub1", prov) == {"refused": "withdrawn"}  # relayed before the parent acknowledged
    assert d.admin("pol", end, {"op": "policy"})["ok"] == {"version": 1, "withdrawn": SANDBOX, "complete": 1,
                                                           "subs": [{"id": 0, "version": 1}]}
    assert "ok" in d.admin("sub2", "nest", {"op": "prov", "type": "std.provider", "def": {}})  # made after: inherits
    assert d.admin("s3", "sub2", prov) == {"refused": "withdrawn"}
    assert d.admin("a2", end, {"op": "allow", "types": SANDBOX, "version": 2}) == {"ok": {"version": 2, "withdrawn": [], "complete": True}}
    assert d.admin("pol2", end, {"op": "policy"})["ok"]["subs"] == [{"id": 0, "version": 2}, {"id": 1, "version": 2}]
    assert "ok" in d.admin("s4", "sub2", prov) and "ok" in d.admin("s5", "sub1", prov)


# ---- C1, C2, C4, C5 with the platform tool, on E-10 (per-version credentials) ---------------------

def lock_of(d) -> dict:
    [c] = [x for _, t, x, _ in d.states() if t == "std.configurator"]
    return c


def creds(d, package: str) -> list[dict]:
    from entelia_packages import package_prefix
    return [c for c in d.supervisor.engine.credentials()["credentials"] if c["name"].startswith(package_prefix(package))]


def enabled(d, package: str) -> list[str]:
    return [c["name"] for c in creds(d, package) if c["state"] == "enabled"]


def all_enabled(d) -> list[str]:
    return [c["name"] for c in d.supervisor.engine.credentials()["credentials"] if c["state"] == "enabled"]


def worker_call(d, token: str, worker: str) -> int:
    """An acquire with ``token`` as ``worker``: the Engine's answer status."""
    r = httpx.post(f"{d.server.direct_url}/v1/engine/acquire", headers={"Authorization": f"Bearer {token}"},
                   json={"worker": worker, "lease_ms": 1000, "wait_ms": 0})
    return r.status_code


@pytest.mark.artifacts
@pytest.mark.supervised
def test_supervised_system_boots_with_one_credential_per_locked_version(deployment):
    """C1: every locked package version runs under its own credential, classes its types; the
    unrestricted token is off, so the boundary can be quiesced."""
    d = deployment
    lock = lock_of(d)["lock"]
    listed = d.supervisor.engine.credentials()
    assert listed["unrestricted_token"] is False
    for name, e in lock.items():
        [c] = enabled(d, name)
        [full] = [x for x in listed["credentials"] if x["name"] == c]
        assert sorted(full["classes"]) == sorted(e["types"]), (name, full)
    sid = d.session(ALICE)
    assert sid


KILLED = """
import json, os, signal, sys
from pathlib import Path
from entelia_packages import Config, Supervisor
a = json.load(sys.stdin)
sup = Supervisor(Config(**{**a["cfg"], "home": Path(a["cfg"]["home"]), "artifacts": Path(a["cfg"]["artifacts"])}),
                 log=lambda m: None)
sup.point = lambda name: os.kill(os.getpid(), signal.SIGKILL) if name == a["at"] else None
getattr(sup, a["method"])(*a["args"], **a["kw"])
"""


def killed(d, at: str, method: str, *args, **kw) -> None:
    """The tool in a process of its own, killed (SIGKILL) at the point ``at``. The deployment then
    follows the hand-off files as they stand."""
    import dataclasses
    cfg = {k: str(v) if isinstance(v, Path) else v for k, v in dataclasses.asdict(d.supervisor.cfg).items()}
    p = subprocess.run([sys.executable, "-c", KILLED], input=json.dumps(
        {"cfg": cfg, "at": at, "method": method, "args": args, "kw": kw}), capture_output=True, text=True, timeout=180)
    assert p.returncode == -signal.SIGKILL, (at, p.returncode, p.stdout, p.stderr)
    follow(d)


def follow(d) -> None:
    """The deployment's side of the hand-offs: each file's Worker runs; a package without one has none."""
    files = [json.loads(f.read_text()) for f in (d.dir / "packages" / "handoff").glob("*.json")]
    for h in files:
        d.handoff(h)
    for name in set(d.handed) - {f"pkg:{h['package']}" for h in files}:
        d.kill_worker(name)
        d.handed.pop(name)


def token_of(d, credential: str) -> str:
    return (d.dir / "packages" / "tokens" / f"{credential}.token").read_text()


def recorded(d) -> list[tuple[float, str, dict, int, Any]]:
    """The Engine requests the recorder saw: ``(time ms sent, path, body, status, answer)``; a
    disable's time is its answer's."""
    sends, rows = {}, []
    with open(d.server.dir / "recorded.jsonl") as f:
        for line in f:
            e = json.loads(line)
            if "send" in e:
                sends[e["id"]] = e
            elif "status" in e and e["id"] in sends:
                s = sends.pop(e["id"])
                path = s["send"]["path"]
                rows.append((e["t"] if path.endswith("/disable") else s["t"], path, s["send"].get("body") or {},
                             e["status"], e["answer"]))
    return rows


def gave_up(d, worker: str, credential: str) -> None:
    """A Worker of a machine that does not follow the hand-offs, its credential disabled: refused by the Engine,
    it gives up by itself (worker.md §4.4: status 75, for a supervisor to run a replacement under an enabled
    credential), saying why."""
    until(lambda: d.workers[worker].poll() is not None, what=f"{worker} gave up")
    assert d.workers[worker].returncode == 75
    log = (d.dir / f"worker-{credential}.log").read_text()
    assert f"gives up: its credential is disabled: the Worker credential \"{credential}\" is disabled" in log


def after_the_fence(d, old: str) -> tuple[list, list]:
    """What the Engine answered Workers of the credential ``old``: the requests it accepted once the
    disable was answered, and the ones it refused because the credential is disabled. A refusal as
    ``disabled`` can only follow the disable's commit, which may come before its answer is recorded;
    a Worker refused so gives up (worker.md §4.4), so its refusals may all fall in that gap."""
    rows = recorded(d)
    [at] = [r[0] for r in rows if r[1] == f"/v1/admin/worker-credentials/{old}/disable" and r[3] == 200][:1]
    mine = [r for r in rows if str(r[2].get("worker", "")).startswith(old)]
    return ([r for r in mine if r[3] < 300 and r[0] > at],
            [r for r in mine if r[3] == 403 and isinstance(r[4], dict) and r[4].get("reason") == "disabled"])


def bump(d, tmp: Path, package: str) -> tuple[Path, dict, str]:
    """A standard package's next version, 0.2.0, its code unchanged: built as a wheel, installed in
    a copy of its environment (``d.version_envs``); its wheel, manifest and digest."""
    import yaml
    from entelia_packages import wheel_manifest
    short = package.split("/")[1]
    src = tmp / f"{short}-src"
    shutil.copytree(HERE.parent / "packages" / short, src, ignore=shutil.ignore_patterns("*.egg-info", "build", "__pycache__"))
    py = src / "pyproject.toml"
    assert 'version = "0.1.0"' in py.read_text()
    py.write_text(py.read_text().replace('version = "0.1.0"', 'version = "0.2.0"', 1))
    mf = src / "src" / f"entelia_{short}" / "entelia.yaml"
    m = yaml.safe_load(mf.read_text())
    m["metadata"]["version"] = "0.2.0"
    mf.write_text(yaml.safe_dump(m))
    subprocess.run(["uv", "build", "--wheel", "--quiet", "--out-dir", str(tmp / "built"), str(src)], check=True)
    [whl] = (tmp / "built").glob(f"entelia_{short}-0.2.0-*.whl")
    pool = next(env for env, pkgs in d.pools.items() if package in pkgs)
    env = tmp / f"{short}-envs" / pool
    shutil.copytree(d.envs / pool, env, symlinks=True)
    subprocess.run(["uv", "pip", "install", "--quiet", "--python", str(env / "bin" / "python"), "--no-deps", "--offline",
                    str(whl)], check=True)
    d.version_envs[(package, "0.2.0")] = env.parent
    manifest, digest = wheel_manifest(whl)
    return whl, manifest, digest

def store_with(tmp: Path, *wheels: Path) -> Path:
    """An artifact store of the tests' own: the built wheels and ``wheels`` (never the shared one)."""
    store = tmp / "store"
    shutil.copytree(Path(os.environ["ENTELIA_ARTIFACTS"]) / "wheels", store / "wheels")
    for w in wheels:
        shutil.copy(w, store / "wheels")
    return store


def acme_v2(tmp: Path) -> tuple[Path, Path, dict, str]:
    """acme-pdf 0.2.0, compatible (a new operation, version-2 states read): its artifacts, wheel,
    manifest and digest."""
    from entelia_packages import wheel_manifest
    from test_package_lock import version_2

    def widen(m):
        m["programs"][0]["state"] = {"version": 3, "accepts": [2, 3]}
        m["programs"][0]["description"]["operations"]["pages"] = {
            "description": "The number of pages of a PDF document.",
            "input_schema": {"type": "object", "required": ["data"], "properties": {"data": {"type": "string"}}}}
    out2, _ = version_2(tmp / "v2", Path(os.environ["ENTELIA_ARTIFACTS"]), widen)
    [whl] = sorted((out2 / "wheels").glob("acme_pdf-0.2.0-*.whl"))
    manifest, digest = wheel_manifest(whl)
    return out2, whl, manifest, digest


PHASE_POINTS = ["prepared", "fencing", "fenced", "issue:written", "issue:added", "handoff", "issued", "activating", "active"]


@pytest.mark.artifacts
@pytest.mark.supervised
@pytest.mark.definition(add_docs, {"model": "pdf"})
def test_a_switch_survives_a_kill_at_each_step_and_fences_the_old_version(deployment, tmp_path):
    """C2 under load: the tool is killed (SIGKILL) at every point of the switch and run again; each
    time it continues from the committed phase. The Configurator's own Worker is replaced
    mid-switch. A concurrent switch is refused by the generation check. After ``fencing`` the old
    credential commits nothing (the Engine refuses it; a Worker with a stale lock file is refused
    alike); the new one is issued only after the fence is confirmed; every task is served, by the
    new version from the fence on."""
    from entelia_packages import ToolError
    d, sup = deployment, deployment.supervisor
    (d.dir / "ws" / "users" / "alice" / "report.pdf").write_bytes(document(["one page"]))
    sid = d.session(ALICE)
    assert read_pdf(d, sid, "t1") == "docs__text: 1 pages: one page"
    out2, whl, manifest, digest = acme_v2(tmp_path)
    sup.cfg.artifacts = store_with(tmp_path, whl)
    d.version_envs[("acme/pdf", "0.2.0")] = out2 / "envs"
    [old] = enabled(d, "acme/pdf")
    old_token = (d.dir / "packages" / "tokens" / f"{old}.token").read_text()

    load, errors, stop = [], [], threading.Event()

    def busy():  # tasks throughout the switch, each read until answered
        i = 0
        while not stop.is_set():
            i += 1
            try:
                load.append(read_pdf(d, sid, f"load-{i}"))
            except Exception as e:  # noqa: BLE001 — reported below
                errors.append(repr(e))
                return
    t = threading.Thread(target=busy, daemon=True)
    t.start()

    gen = lock_of(d)["generation"]
    killed(d, "prepared", "switch", "acme/pdf", manifest, digest)
    # concurrent switches: a supervisor that read the old generation is refused, and so is a second switch
    got = d.admin("stale", "bootstrap:lookup", {"op": "prepare", "package": "acme/pdf", "manifest": manifest,
                                                 "digest": digest, "generation": gen})
    assert got == {"refused": "stale_generation"}, got
    got = d.admin("twice", "bootstrap:lookup", {"op": "prepare", "package": "acme/pdf", "manifest": manifest,
                                                 "digest": digest, "generation": lock_of(d)["generation"]})
    assert got == {"refused": "switch_in_progress"}, got
    assert enabled(d, "acme/pdf") == [old]  # prepared: nothing issued

    for point in PHASE_POINTS[1:]:
        killed(d, point, "switch", "acme/pdf")  # no version given: the switch in progress, from its committed phase
        phase = (lock_of(d)["lock"]["acme/pdf"].get("switch") or {}).get("phase", "active")
        if point == "fencing":
            assert phase == "fencing" and enabled(d, "acme/pdf") == [old]  # committed; not yet disabled
            # the Configurator's Worker is replaced mid-switch: same credential, a new process
            d.kill_worker("pkg:entelia/core")
            d.handed.pop("pkg:entelia/core")
            d.handoff(json.loads((d.dir / "packages" / "handoff" / "entelia.core.json").read_text()))
        if PHASE_POINTS.index(point) >= PHASE_POINTS.index("fenced"):
            assert old not in enabled(d, "acme/pdf")
            assert worker_call(d, old_token, f"{old}/stale") == 403  # whatever its lock file says
        if point in ("fenced", "issue:written"):
            assert enabled(d, "acme/pdf") == []  # issued only after the fence
    # the last kill came after the active commit: the switch is complete
    with pytest.raises(ToolError, match="no switch in progress"):
        sup.switch("acme/pdf")  # nothing left to continue

    entry = lock_of(d)["lock"]["acme/pdf"]
    assert entry["version"] == "0.2.0" and "switch" not in entry and entry["digest"] == digest
    [new] = enabled(d, "acme/pdf")
    listed = {c["name"]: c for c in creds(d, "acme/pdf")}
    assert listed[old]["state"] == "disabled" and not listed[old]["rights"]
    assert read_pdf(d, sid, "t2") == "docs__text: 1 pages: one page"  # the same executor, served by 0.2.0
    stop.set()
    t.join(120)
    assert not errors and load and all(x == "docs__text: 1 pages: one page" for x in load), (errors, load[-3:])

    fenced_at = listed[old]["disabled_ms"]
    accepted, refused = after_the_fence(d, old)
    assert not accepted, accepted[:3]
    assert refused  # the Engine's refusals of the old Worker, which still ran
    rows = recorded(d)
    docs = {e for e, t_, _, _ in d.states() if t_ == "acme.pdf"}
    served = {r[4]["executor"]: r[2]["worker"] for r in rows if r[1] == "/v1/engine/acquire" and r[3] == 200
              and r[0] > fenced_at and isinstance(r[4], dict) and r[4].get("executor") in docs}
    assert served and all(w.startswith(new) for w in served.values()), served


def post_admin(d, key: str, to: str, req: dict) -> None:
    """An Admin User call sent, its answer not awaited."""
    import base64
    c = {"op": "call", "key": key, "to": to, "req": req}
    httpx.post(f"{d.server.url}/v1/external/admin/inputs", headers={"Authorization": f"Bearer {d.admin_token}"},
               json={"input": base64.b64encode(json.dumps(c).encode()).decode()}).raise_for_status()


def answer(d, key: str):
    return admin_state(d)[0]["results"].get(key)


@pytest.mark.artifacts
@pytest.mark.supervised
def test_uninstall_ends_hosting_only_and_a_direct_spawn_waits_unhostable(deployment, tmp_path):
    """A switch completes with no executor of the package at all. C3 through the tool: a withdrawal
    is handed to every managed provider and complete once acknowledged. C4: uninstall needs it,
    disables the package's credentials and deletes nothing; an executor that existed, and one spawned
    directly afterwards by an executor holding a legitimate capability (Root's create), wait with
    their states and pending calls, listed ``unhostable``; installing the version again from the
    retained artifacts (a new switch, a new credential) serves them, nothing lost."""
    import base64

    from entelia_packages import ToolError
    from fixtures.pdf import document as pdf
    d, sup = deployment, deployment.supervisor
    out2, whl, manifest, digest = acme_v2(tmp_path)
    sup.cfg.artifacts = store_with(tmp_path, whl)
    d.version_envs[("acme/pdf", "0.2.0")] = out2 / "envs"
    assert not [x for _, t, x, _ in d.states() if t == "acme.pdf"]
    assert sup.switch("acme/pdf", manifest, digest)["phase"] == "active"  # no executor: it completes all the same
    [v2] = enabled(d, "acme/pdf")

    with pytest.raises(ToolError, match="not withdrawn"):
        sup.uninstall("acme/pdf")
    got = sup.withdraw("acme/pdf")
    assert got["withdrawn"] == "acme/pdf" and got["acknowledged"] == ["sandbox"], got
    c = lock_of(d)
    assert c["policy"]["complete"] == c["policy"]["version"] == got["policy"] and "acme.pdf" in c["policy"]["withdrawn"]
    [p] = [x for x in providers(d).values() if x.get("admin") is not None]
    assert p["policy_version"] == got["policy"] and "acme.pdf" in p["withdrawn"]

    assert "ok" in d.admin("docs1", "root", {"op": "create", "name": "docs1", "type": "acme.pdf", "init": {}})
    assert "ok" in d.admin("l1", "root", {"op": "lookup", "name": "docs1"})
    data = base64.b64encode(pdf(["kept"])).decode()
    assert "ok" in d.admin("x1", "l1", {"op": "text", "data": data})  # served before the uninstall

    ahead = sup.uninstall("acme/pdf", dry_run=True)["unhostable"]  # shown before: what would wait
    assert [x["type"] for x in ahead] == ["acme.pdf"] and enabled(d, "acme/pdf") == [v2]
    for point in ("uninstall:synced", "uninstall:fenced", "uninstall:committed"):  # killed at each step, run again
        killed(d, point, "uninstall", "acme/pdf")
        assert (enabled(d, "acme/pdf") == [v2]) == (point == "uninstall:synced")
    out = sup.uninstall("acme/pdf")
    assert out["uninstalled"] == "acme/pdf" and v2 in out["disabled"]
    assert enabled(d, "acme/pdf") == [] and "pkg:acme/pdf" not in d.workers
    c = lock_of(d)
    assert "acme/pdf" not in c["lock"] and c["uninstalled"]["acme/pdf"]["version"] == "0.2.0"
    assert (Path(sup.cfg.artifacts) / "wheels" / whl.name).exists()  # nothing deleted

    # a direct spawn after the uninstall, and a call to each
    assert "ok" in d.admin("docs2", "root", {"op": "create", "name": "docs2", "type": "acme.pdf", "init": {}})
    assert "ok" in d.admin("l2", "root", {"op": "lookup", "name": "docs2"})
    post_admin(d, "x2", "l2", {"op": "text", "data": data})
    post_admin(d, "x3", "l1", {"op": "text", "data": data})
    listed = until(lambda: len(r := sup.unhostable()) == 2 and r, 30, "two unhostable executors")
    assert {x["package"] for x in listed} == {"acme/pdf"} and {x["version"] for x in listed} == {"0.2.0"}
    assert all(x["type"] == "acme.pdf" for x in listed)
    assert answer(d, "x2") is None and answer(d, "x3") is None  # waiting, nothing lost

    # hosted again from the retained artifacts: a new switch, a new credential (still withdrawn)
    with pytest.raises(ToolError):
        sup.switch("acme/pdf", *acme_v1(sup))  # incompatible: 0.1.0 does not read version-2 states
    assert sup.switch("acme/pdf", manifest, digest)["phase"] == "active"
    [again] = enabled(d, "acme/pdf")
    assert again != v2 and lock_of(d)["lock"]["acme/pdf"]["withdrawn"] is True
    for key in ("x2", "x3"):
        got = until(lambda: answer(d, key), 60, f"{key} answered")
        assert got["ok"]["text"] == ["kept"], got
    assert sup.unhostable() == []
    assert sup.withdraw("acme/pdf", "allow")["allowed"] == "acme/pdf"


def acme_v1(sup) -> tuple[dict, str]:
    from entelia_packages import wheel_manifest
    [w] = sorted((Path(sup.cfg.artifacts) / "wheels").glob("acme_pdf-0.1.0-*.whl"))
    return wheel_manifest(w)


@pytest.mark.artifacts
@pytest.mark.supervised
def test_a_restore_racing_a_switch_runs_only_the_restored_versions_and_purge_needs_the_boundary(deployment, tmp_path):
    """C5: a restore to before an upgrade, during its ``activating``: quiesced first, restored, checked,
    then **new** credentials for the restored lock's versions only; every old token stays refused.
    C4: purge is refused outside a quiesced boundary; inside it, it removes only what nothing
    retains (the version only the abandoned history named), and the system then resumes with new
    credentials again."""
    from entelia_packages import ToolError
    d, sup = deployment, deployment.supervisor
    out2, whl, manifest, digest = acme_v2(tmp_path)
    sup.cfg.artifacts = store_with(tmp_path, whl)
    d.version_envs[("acme/pdf", "0.2.0")] = out2 / "envs"
    _, before, gen = admin_state(d)
    tokens = {n: (d.dir / "packages" / "tokens" / f"{n}.token").read_text()
              for c in d.supervisor.engine.credentials()["credentials"] for n in [c["name"]]}
    killed(d, "activating", "switch", "acme/pdf", manifest, digest)
    assert lock_of(d)["lock"]["acme/pdf"]["switch"]["phase"] == "activating"
    [v2] = enabled(d, "acme/pdf")
    tokens[v2] = (d.dir / "packages" / "tokens" / f"{v2}.token").read_text()

    running = [c["name"] for c in d.supervisor.engine.credentials()["credentials"] if c["state"] == "enabled"]
    got = sup.restore_reconcile(prefix=before, expected_generation=gen)
    assert sorted(got["quiesced"]) == sorted(running) and len(got["issued"]) == len(tokens) - 1
    c = lock_of(d)
    assert c["lock"]["acme/pdf"]["version"] == "0.1.0" and "switch" not in c["lock"]["acme/pdf"]
    listed = d.supervisor.engine.credentials()["credentials"]
    on = [x["name"] for x in listed if x["state"] == "enabled"]
    assert sorted(on) == sorted(got["issued"]) and not set(on) & set(tokens)  # new credentials only
    assert all(worker_call(d, tok, f"{n}/old") == 403 for n, tok in tokens.items())
    assert d.session(ALICE)  # the system runs, on the restored versions

    with pytest.raises(ToolError, match="quiesced"):
        sup.purge([])
    q = sup.quiesce()
    assert not q["problems"] and sorted(q["disabled"]) == sorted(on)
    wheels = Path(sup.cfg.artifacts) / "wheels"
    # a backup taken on the abandoned history needs 0.2.0: kept, by its references file or its lock
    for n, doc in enumerate(({"references": [["acme/pdf", digest]]}, {"acme/pdf": {"digest": digest}})):
        (tmp_path / f"backup-{n}.json").write_text(json.dumps(doc))
        assert sup.purge([tmp_path / f"backup-{n}.json"])["purged"] == []
    assert sup.purge([], dry_run=True)["would_purge"] == [whl.name] and (wheels / whl.name).exists()
    # a credential added during the purge (by anyone with the Engine's admin token): nothing is deleted
    sup.point = lambda name: name == "purge:staged" and sup.engine.add_credential("intruder", "t" * 40, None)
    with pytest.raises(ToolError, match="the boundary did not hold"):
        sup.purge([])
    assert (wheels / whl.name).exists()
    del sup.point
    with pytest.raises(ToolError, match="quiesced"):
        sup.purge([])  # it is enabled
    sup.engine.disable_credential("intruder")
    killed(d, "purge:staged", "purge", [])  # killed with the wheel set aside: the next run starts over
    assert not (wheels / whl.name).exists()
    gone = sup.purge([])["purged"]
    assert gone == [whl.name], gone  # 0.2.0: named only by the history the restore abandoned
    assert not (wheels / whl.name).exists() and not (wheels.parent / ".purging").exists()
    assert sup.restore_check(lock_of(d)["lock"]) == []  # every restorable lock's wheels kept
    resumed = sup.restore_reconcile()["issued"]
    assert len(resumed) == len(on) and not set(resumed) & set(on)

    assert d.session(ALICE)


@pytest.mark.artifacts
@pytest.mark.supervised
@pytest.mark.definition(add_docs, {"model": "pdf"})
def test_a_restore_across_a_finished_upgrade_killed_halfway_serves_the_restored_version(deployment, tmp_path):
    """C5: an upgrade completed and used, then a restore to before it. The tool is killed right after
    the Engine's restore and again while it issues the new credentials; nothing executes meanwhile
    but what it has issued, and run again it completes. The session's document service is then
    served by 0.1.0 again, under a new credential; 0.2.0's Worker, still running, is refused."""
    d, sup = deployment, deployment.supervisor
    (d.dir / "ws" / "users" / "alice" / "report.pdf").write_bytes(document(["one page"]))
    sid = d.session(ALICE)
    assert read_pdf(d, sid, "t1") == "docs__text: 1 pages: one page"
    out2, whl, manifest, digest = acme_v2(tmp_path)
    sup.cfg.artifacts = store_with(tmp_path, whl)
    d.version_envs[("acme/pdf", "0.2.0")] = out2 / "envs"
    [v1] = enabled(d, "acme/pdf")
    v1_token = token_of(d, v1)
    _, before, gen = admin_state(d)
    assert sup.switch("acme/pdf", manifest, digest)["phase"] == "active"
    assert read_pdf(d, sid, "t2") == "docs__text: 1 pages: one page"
    [v2] = enabled(d, "acme/pdf")
    v2_token = token_of(d, v2)
    d.workers["old:acme"] = d.workers.pop("pkg:acme/pdf")  # its machine does not follow the hand-offs
    d.handed.pop("pkg:acme/pdf")

    killed(d, "restored", "restore_reconcile", prefix=before, expected_generation=gen)
    assert all_enabled(d) == [] and lock_of(d)["lock"]["acme/pdf"]["version"] == "0.1.0"
    killed(d, "issue:added", "restore_reconcile")
    assert len(all_enabled(d)) == 1  # the first credential of the restored lock, no other
    got = sup.restore_reconcile()
    assert sorted(got["issued"]) == sorted(all_enabled(d))
    [again] = enabled(d, "acme/pdf")
    assert "@0.1.0@" in again and again != v1
    assert worker_call(d, v1_token, f"{v1}/old") == worker_call(d, v2_token, f"{v2}/old") == 403
    assert read_pdf(d, sid, "t3") == "docs__text: 1 pages: one page"
    gave_up(d, "old:acme", v2)  # it did nothing since, and left by itself
    accepted, refused = after_the_fence(d, v2)
    assert not accepted and refused, accepted[:3]
    docs = {e for e, t_, _, _ in d.states() if t_ == "acme.pdf"}
    by = [r[2]["worker"] for r in recorded(d) if r[1] == "/v1/engine/acquire" and r[3] == 200
          and isinstance(r[4], dict) and r[4].get("executor") in docs]
    assert by[-1].startswith(again), by[-3:]


@pytest.mark.artifacts
@pytest.mark.supervised
def test_an_effect_cut_off_by_the_cut_over_is_uncertain_and_the_old_worker_commits_nothing(deployment, tmp_path):
    """C2: the Sandbox package is switched while its Worker is inside a nonrepeatable run, and that
    old Worker keeps running through the cut-over and after it (a machine that does not follow the
    hand-offs). Its result is refused, the new version answers the call ``uncertain``, and the
    command ran once."""
    from test_e2e import answer as respond
    d, sup = deployment, deployment.supervisor
    whl, manifest, digest = bump(d, tmp_path, "entelia/sandbox")
    sup.cfg.artifacts = store_with(tmp_path, whl)
    [old] = enabled(d, "entelia/sandbox")
    hold, log = d.dir / "hold", d.dir / "sandbox.log"
    hold.write_text("")
    sid = d.session(ALICE)
    d.post(ALICE, sid, "t1", {"text": "summarize /users/alice/notes/plan.md"})
    until(lambda: log.exists() and log.read_text().strip(), what="the run started")
    d.workers["old:sandbox"] = d.workers.pop("pkg:entelia/sandbox")
    d.handed.pop("pkg:entelia/sandbox")
    assert sup.switch("entelia/sandbox", manifest, digest)["phase"] == "active"
    hold.unlink()  # the old Worker's run ends now: it tries to commit its result
    respond(d, ALICE, sid, "r1", "no")
    ok = d.done(ALICE, sid, "t1")["result"]["ok"]
    assert [(u["tool"], u["req"]["op"]) for u in ok["uncertain"]] == [("sandbox", "run")], ok
    assert len(log.read_text().splitlines()) == 1  # started once, never again
    gave_up(d, "old:sandbox", old)
    accepted, refused = after_the_fence(d, old)
    assert not accepted and refused, accepted[:3]


@pytest.mark.artifacts
@pytest.mark.supervised
def test_the_configurators_own_package_switches_though_killed_at_each_step(deployment, tmp_path):
    """C2 for ``entelia/core``: its Worker runs the Configurator that commits the phases. The tool is
    killed at every point and run again; from the fence to the hand-off no Worker hosts the
    Configurator, and the switch completes on its new one."""
    d, sup = deployment, deployment.supervisor
    whl, manifest, digest = bump(d, tmp_path, "entelia/core")
    sup.cfg.artifacts = store_with(tmp_path, whl)
    [old] = enabled(d, "entelia/core")
    killed(d, PHASE_POINTS[0], "switch", "entelia/core", manifest, digest)
    for point in PHASE_POINTS[1:]:
        killed(d, point, "switch", "entelia/core")
    entry = lock_of(d)["lock"]["entelia/core"]
    assert entry["version"] == "0.2.0" and "switch" not in entry
    [new] = enabled(d, "entelia/core")
    assert "@0.2.0@" in new and after_the_fence(d, old)[0] == []
    assert d.session(ALICE)  # served by the new version


@pytest.mark.artifacts
@pytest.mark.supervised
@pytest.mark.definition(add_docs, {"model": "pdf"})
def test_an_uninstall_the_system_still_needs_is_refused_and_fences_nothing(deployment):
    """C4: a package the system's own plan creates an executor of, or one still provisioned, is not
    uninstalled; the refusal comes before anything is disabled, so it goes on serving."""
    from entelia_packages import ToolError
    d, sup = deployment, deployment.supervisor
    (d.dir / "ws" / "users" / "alice" / "report.pdf").write_bytes(document(["one page"]))
    sid = d.session(ALICE)
    before = sorted(all_enabled(d))
    with pytest.raises(ToolError, match="not withdrawn"):
        sup.uninstall("acme/pdf")
    sup.withdraw("acme/pdf")
    for pkg in ("acme/pdf", "entelia/core"):
        if pkg != "acme/pdf":
            sup.withdraw(pkg)
        with pytest.raises(ToolError, match="in_plan"):
            sup.uninstall(pkg)
    assert sorted(all_enabled(d)) == before and "acme/pdf" in lock_of(d)["lock"]
    assert read_pdf(d, sid, "t1") == "docs__text: 1 pages: one page"


@pytest.mark.artifacts
@pytest.mark.supervised
def test_the_recovery_command_disables_every_credential_then_issues_new_ones(deployment):
    """C5, ``recover`` (E10-10): every credential the store holds is disabled, the old tokens
    deleted, and the system resumes under new credentials only; every old token is refused."""
    d, sup = deployment, deployment.supervisor
    assert d.session(ALICE)
    before = all_enabled(d)
    held = {n: token_of(d, n) for n in before}
    done = sup.recover()
    assert set(before) <= set(done["disabled"]) and len(done["issued"]) == len(before)
    assert not set(done["issued"]) & set(before) and sorted(all_enabled(d)) == sorted(done["issued"])
    assert all(worker_call(d, tok, f"{n}/old") == 403 for n, tok in held.items())
    assert not any((d.dir / "packages" / "tokens" / f"{n}.token").exists() for n in before)
    assert d.session(ALICE)


@pytest.mark.artifacts
@pytest.mark.supervised
@pytest.mark.store_replaced
def test_disaster_recovery_after_the_store_returns_to_a_backup_revives_no_old_token(deployment, tmp_path):
    """C5, disaster recovery for real: a backup of the store, then an upgrade (0.1.0's credential
    disabled), then the store replaced by the backup, whose table holds that credential enabled.
    ``entelia-server credentials disable-all`` runs on it before the Engine serves; then
    ``recover``. No token from before acts again, those disabled after the backup included, and
    the backup's versions are served."""
    d, sup = deployment, deployment.supervisor
    out2, whl, manifest, digest = acme_v2(tmp_path)
    sup.cfg.artifacts = store_with(tmp_path, whl)
    d.version_envs[("acme/pdf", "0.2.0")] = out2 / "envs"
    assert d.session(ALICE)
    held = {n: token_of(d, n) for n in all_enabled(d)}
    [v1] = enabled(d, "acme/pdf")

    def server(*args: str) -> str:
        p = subprocess.run([str(d.server.bin), *args, "--config", "server.toml"], cwd=d.server.dir, capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        return p.stdout
    backup = tmp_path / "backup.db"
    server("backup", str(backup))
    assert sup.switch("acme/pdf", manifest, digest)["phase"] == "active"
    held |= {n: token_of(d, n) for n in enabled(d, "acme/pdf")}
    assert worker_call(d, held[v1], f"{v1}/old") == 403

    d.server.stop()
    for f in d.server.dir.glob("state.db*"):
        f.unlink()
    shutil.copy(backup, d.server.dir / "state.db")
    listed = server("credentials", "list")
    assert v1 in listed
    server("credentials", "disable-all")
    d.server.start()
    assert all_enabled(d) == []  # nothing acted between: every Worker of before is refused already
    known = {c["name"] for c in sup.engine.credentials()["credentials"]}
    done = sup.recover()
    assert all(worker_call(d, tok, f"{n}/old") in (401, 403) for n, tok in held.items())
    assert v1 in known and worker_call(d, held[v1], f"{v1}/old") == 403
    assert not set(done["issued"]) & set(held) and sorted(all_enabled(d)) == sorted(done["issued"])
    assert lock_of(d)["lock"]["acme/pdf"]["version"] == "0.1.0"
    assert d.session("tok-bob")


def test_the_unrestricted_token_keeps_the_boundary_open(deployment, request):
    """C4: with the unrestricted ``worker_token_file`` token accepted, no boundary is quiesced: the
    supervisor says so, and purge is refused."""
    from deployment import has_e10
    from entelia_packages import Config, Supervisor, ToolError
    has_e10(request)
    d = deployment
    sup = Supervisor(Config(engine=d.server.direct_url, engine_admin_token=d.server.token("admin.token"),
                            admin_token=d.admin_token, home=d.dir / "packages", artifacts=d.dir), log=lambda m: None)
    q = sup.quiesce()
    assert any("unrestricted worker_token_file" in p for p in q["problems"]), q
    with pytest.raises(ToolError, match="unrestricted"):
        sup.purge([])
