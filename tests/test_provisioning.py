"""Configured provisioning, environment delivery, member records, member migration and discovery
(SEL6, C6.1 E3, SEL5.4, SEL5.5, SEL8; milestone-2.md 1-b, 2-d, 2-f), through the administrator's
User executor. Histories on the oracle; the contract checkers (member records included) on the
retained history."""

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
from entelia_core.provider import ConfiguredProvider
from entelia_core.registry import Registry
from entelia_model import Model
from entelia_std.protocol import state_of


def data(program, **params):
    b = program.initial_state(program.initial(**params))[1]
    return [{"msg": base64.b64encode(m).decode(), "count": c} for m, c in b.items()]


def m0():
    # 0 admin, 1 root, 2 model, 3 provider, 4 registry R2
    # channels: 1 u–root (admin), 2 root–model (entry), 3 u–provider, 4 provider–model (grant),
    #           5 root–R2 (entry "r2", a migration end on both sides), 6 u–R2 (admin)
    ex = [
        (AdminUser(), {"ends": {"root": init_ref(1, "+"), "provider": init_ref(3, "+"), "r2": init_ref(6, "+")}}),
        (Registry(), {"admins": [init_ref(1, "-")], "D": [["model", init_ref(2, "+"), "dup"], ["r2", init_ref(5, "+"), "dup"]],
                      "desc": {"model": {"kind": "model", "text": "echo"}}, "mig": [init_ref(5, "+")]}),
        (Model(), {"model": "echo"}),
        (ConfiguredProvider(), {"grants": {"model": init_ref(4, "+")}, "policies": {
            "std.agent": {"init": {}, "overrides": {}},
            # InitLinked for a Workspace: its root scope on the handover end; only the mode is the caller's
            "std.workspace": {"init": {"resource": "files", "scopes": [[{"$ref": "handover"}, "/a", "r"]]},
                              "overrides": {}},
            "std.model": {"init": {"model": "summarize"},
                          "overrides": {"model": {"type": "string", "enum": ["summarize", "echo"]}}}}}),
        (Registry(), {"admins": [init_ref(6, "-")], "mig": [init_ref(5, "-")]}),
    ]
    owners = {1: (0, 1), 2: (1, 2), 3: (0, 3), 4: (3, 2), 5: (1, 4), 6: (0, 4)}
    return {"executors": [{"id": k, "data": data(p, **kw)} for k, (p, kw) in enumerate(ex)],
            "channels": [{"id": c, "plus": {"owner": a, "payload": []}, "minus": {"owner": b, "payload": []}}
                         for c, (a, b) in owners.items()],
            "exposure": {"admin": 0}}


@pytest.fixture
def system(start_server, tmp_path):
    server = start_server(m0(), {"lease.reaper_interval_ms": 200})
    cfg = tmp_path / "worker.json"
    (tmp_path / "ws").mkdir(exist_ok=True)
    (tmp_path / "ws" / ".entelia-resource").write_text('{"resource": "files"}')  # its identity, as deployed
    cfg.write_text(json.dumps({"lease_ms": 2000, "storage": {"files": str(tmp_path / "ws")}}))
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
    assert checks.all_checks(history(server), lambda p, a: False) == []


def history(server):
    headers = {"Authorization": f"Bearer {server.token('admin.token')}"}

    def get(i):
        return httpx.get(f"{server.direct_url}/v1/admin/snapshot", params={"prefix": i}, headers=headers).json()

    return checks.history(get, get(0)["journal_length"])


def test_provision_deliver_member_migrate_and_list(system, tmp_path):
    url, auth = system.url, {"Authorization": "Bearer admin-alias"}

    def submit(body):
        r = httpx.post(f"{url}/v1/external/admin/inputs", headers=auth,
                       json={"input": base64.b64encode(json.dumps(body).encode()).decode()})
        assert r.status_code == 202

    def call(key, to, req):
        submit({"op": "call", "key": key, "to": to, "req": req})

    def result(key):
        return until(lambda: state_of(httpx.get(f"{url}/v1/external/admin/data", headers=auth).json()["data"])[1]
                     ["results"].get(key), 60, key)

    def now():
        return history(system)[-1]

    # SEL6, Ok: a type the provider does not offer is refused
    call("p0", "provider", {"op": "prov", "type": "std.sandbox", "def": {}})
    assert result("p0") == {"refused": "not_allowed"}

    # an Agent under E3: Pending(h) on the handover's far end; a task waits for the environment
    call("p1", "provider", {"op": "prov", "type": "std.agent", "def": {}})
    assert "ok" in result("p1")
    s = now()
    [(agent, x)] = s.of("std.agent").items()
    g = result("p1")["ok"]["ep"]
    h = {"chan": g["chan"], "sign": "-"}
    assert x["env"] == {"pending": h} and s.owner(h) == agent  # InitLinked: the actual handover end
    call("t1", "p1", {"op": "message", "text": "hello"})  # a conversation's turn: the Agent stays
    # C6.1 E3 inheritance: the administrator delivers an end to Root; the Agent accepts it and
    # writes a member notice; Root records the member (SEL5.4 (i))
    submit({"op": "deliver", "key": "d1", "to": "p1", "registry": "root"})
    # the Agent became a member and looked up its Model through Root (EnvReady, ModelReady,
    # discovery), then refused the message: this provisioning gave it no Workspace (agent.md §4,
    # WorkspaceReady: an Agent without one never infers)
    assert result("t1") == {"refused": "init_failed: no workspace"}
    s = now()
    root = next(c for c, y in s.of("std.registry").items() if y["admins"] == [init_ref(1, "-")])
    r2 = next(c for c in s.of("std.registry") if c != root)
    [member] = s.states[root][1]["members"]
    assert s.peer(member) == agent

    # SEL8: listing sound and complete over the table, with descriptions and a filter
    call("l1", "root", {"op": "list"})
    call("l2", "root", {"op": "list", "filter": {"kind": "model"}})
    assert result("l1") == {"ok": {"entries": [["model", {"kind": "model", "text": "echo"}], ["r2", None]]}}
    assert result("l2") == {"ok": {"entries": [["model", {"kind": "model", "text": "echo"}]]}}

    # SEL5.5: migration of the member to R2 over the migration end; a non-member is refused
    call("m0", "root", {"op": "migrateOut", "ep": init_ref(2, "+"), "to": "r2"})
    assert result("m0") == {"refused": "bad_migration"}
    call("m1", "root", {"op": "migrateOut", "ep": member, "to": "r2"})
    assert result("m1") == {"ok": {}}
    s = until(lambda: (t := now()) and member in t.states[r2][1]["members"] and t, 60, "attached")
    assert s.owner(member) == r2 and member not in s.states[root][1]["members"]
    assert s.states[agent][1]["env"] == {"endpoint": {"chan": member["chan"], "sign": "+"}}  # untouched
    assert s.states[root][1]["offers"] == [] and s.states[r2][1]["consents"] == []

    # SEL6 InitLinked for a Workspace: its root scope is on the handover end the requester holds
    ws = tmp_path / "ws"
    (ws / "a").mkdir(parents=True)
    (ws / "a" / "f.txt").write_text("content")
    # the initialization policy: a caller sets no field outside the overrides and names no end
    call("w0", "provider", {"op": "prov", "type": "std.workspace", "def": {"resource": "other", "scopes": []}})
    call("w5", "provider", {"op": "prov", "type": "std.model", "def": {"model": {"$ref": "grant:model"}}})
    call("w6", "provider", {"op": "prov", "type": "std.model", "def": {"model": "$grant:model"}})
    call("w7", "provider", {"op": "prov", "type": "std.model", "def": {"model": "other"}})
    assert [result(k) for k in ("w0", "w5", "w6", "w7")] == [{"refused": "not_allowed"}] * 4
    call("w8", "provider", {"op": "prov", "type": "std.model", "def": {"model": "echo"}})  # a valid override
    assert "ok" in result("w8")
    call("w9", "w8", {"op": "infer", "messages": [{"role": "user", "text": "hi"}]})
    assert "ok" in result("w9")
    call("w1", "provider", {"op": "prov", "type": "std.workspace", "def": {}})
    assert "ok" in result("w1")
    call("w2", "w1", {"op": "read", "path": "/a/f.txt"})
    call("w3", "w1", {"op": "read", "path": "/b"})
    call("w4", "w1", {"op": "write", "path": "/a/g", "text": "x"})
    assert result("w2") == {"ok": {"text": "content"}}
    assert result("w3")["refused"].startswith("out_of_scope")
    assert result("w4") == {"refused": "read_only"}
