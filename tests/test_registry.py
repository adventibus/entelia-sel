"""The registry protocols (SEL5; milestone-2.md 2-c, 2-e) through the administrator's User
executor: ``resolve`` upstream through two registries, two outstanding forwards, budget 0, no
environment, ``grantAdmin`` through an admin end and refused through another, ``register`` of an
endpoint transferred with the call, and a call through what a resolve gave. Histories on the oracle;
the contract checkers on the retained history."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys

import httpx
import pytest
from deployment import until
from entelia_conformance import checks
from entelia_core.admin import AdminUser
from entelia_core.bootstrap import init_ref
from entelia_core.registry import Registry
from entelia_model import Model
from entelia_std.protocol import state_of


def data(program, **params):
    b = program.initial_state(program.initial(**params))[1]
    return [{"msg": base64.b64encode(m).decode(), "count": c} for m, c in b.items()]


def m0():
    # channels: 1 u–root (admin), 2 u–child (admin), 3 child–root (child's environment),
    #           4 root–model (root's entry), 5 u–child (not admin)
    ex = [
        (AdminUser(), {"ends": {"root": init_ref(1, "+"), "child": init_ref(2, "+"), "child-user": init_ref(5, "+")}}),
        (Registry(), {"admins": [init_ref(1, "-")], "D": [["model", init_ref(4, "+"), "dup"]]}),
        (Registry(), {"admins": [init_ref(2, "-")], "env": {"endpoint": init_ref(3, "+")}}),
        (Model(), {"model": "echo"}),
    ]
    owners = {1: (0, 1), 2: (0, 2), 3: (2, 1), 4: (1, 3), 5: (0, 2)}
    return {"executors": [{"id": k, "data": data(p, **kw)} for k, (p, kw) in enumerate(ex)],
            "channels": [{"id": c, "plus": {"owner": a, "payload": []}, "minus": {"owner": b, "payload": []}}
                         for c, (a, b) in owners.items()],
            "exposure": {"admin": 0}}


@pytest.fixture
def system(start_server, tmp_path):
    server = start_server(m0(), {"lease.reaper_interval_ms": 200})
    cfg = tmp_path / "worker.json"
    cfg.write_text(json.dumps({"lease_ms": 2000}))
    workers = [subprocess.Popen([sys.executable, "-m", "entelia.worker_cli", server.url,
                                 str(server.dir / "worker.token"), str(cfg), f"w{i}"],
                                env=os.environ,
                                stdout=open(tmp_path / f"w{i}.log", "ab"), stderr=subprocess.STDOUT)
               for i in range(2)]
    (server.dir / "aliases" / "admin").write_text("admin-alias")
    yield server
    for w in workers:
        w.terminate()
        w.wait(timeout=20)
    logs = "".join((tmp_path / f"w{i}.log").read_text() for i in range(2))
    assert "Traceback" not in logs, logs[-4000:]
    headers = {"Authorization": f"Bearer {server.token('admin.token')}"}

    def get(i):
        return httpx.get(f"{server.direct_url}/v1/admin/snapshot", params={"prefix": i}, headers=headers).json()

    assert checks.all_checks(checks.history(get, get(0)["journal_length"]), lambda p, a: False) == []


def test_resolve_forwarding_and_admin_ends(system):
    url, auth = system.url, {"Authorization": "Bearer admin-alias"}

    def call(key, to, req, give=None):
        body = {"op": "call", "key": key, "to": to, "req": req, **({"give": give} if give else {})}
        r = httpx.post(f"{url}/v1/external/admin/inputs", headers=auth,
                       json={"input": base64.b64encode(json.dumps(body).encode()).decode()})
        assert r.status_code == 202

    def results():
        r = httpx.get(f"{url}/v1/external/admin/data", headers=auth).json()
        return state_of(r["data"])[1]["results"]

    def result(key):
        return until(lambda: results().get(key), 60, key)

    # two outstanding forwards from the child to the root, answered in either order
    call("r1", "child", {"op": "resolve", "name": "model", "budget": 1})
    call("r2", "child", {"op": "resolve", "name": "model", "budget": 3})
    assert "ok" in result("r1") and "ok" in result("r2")
    call("i1", "r1", {"op": "infer", "messages": [{"role": "user", "text": "hello"}]})
    assert result("i1") == {"ok": {"text": "hello", "calls": [], "stop": "end"}}
    # budget 0 is answered locally; the root has no environment (Fwd = ⊥); lookup never forwards
    call("r3", "child", {"op": "resolve", "name": "model", "budget": 0})
    call("r4", "root", {"op": "resolve", "name": "nothing", "budget": 5})
    call("r5", "child", {"op": "lookup", "name": "model"})
    assert result("r3") == {"refused": "not_found"}
    assert result("r4") == {"refused": "not_found"}
    assert result("r5") == {"refused": "not_found"}
    # the root's refusal comes back through the child's forward
    call("r6", "child", {"op": "resolve", "name": "nothing", "budget": 2})
    assert result("r6") == {"refused": "not_found"}

    # Mgmt: grantAdmin and register through admin ends only
    call("g1", "child-user", {"op": "grantAdmin"})
    assert result("g1") == {"refused": "not_admin"}
    call("g2", "child", {"op": "grantAdmin"})
    assert "ok" in result("g2")
    call("reg", "g2", {"op": "register", "name": "model2"}, give="r2")
    assert result("reg") == {"ok": {}}
    call("reg2", "child-user", {"op": "register", "name": "model3"}, give="r1")
    assert result("reg2") == {"refused": "not_admin"}
    call("l1", "child-user", {"op": "list"})
    assert result("l1") == {"ok": {"entries": [["model2", None]]}}
    call("r7", "child-user", {"op": "resolve", "name": "model2", "budget": 0})
    assert "ok" in result("r7")
    call("i2", "r7", {"op": "infer", "messages": [{"role": "user", "text": "again"}]})
    assert result("i2") == {"ok": {"text": "again", "calls": [], "stop": "end"}}
