"""The registry's contract (SEL5.2–SEL5.5, SEL8) where its clauses bite: many requests read in one
commit, two levels of forwarding, a name registered while it is asked upstream, and a member
migrated with forwards and work of its own outstanding. The registry's Worker starts only once the
calls wait in its channels, so that one commit reads them together. The histories go to the Engine
oracle and to every contract checker (``retained``)."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import retained
from deployment import until
from entelia_agent import Agent
from entelia_conformance import checks
from entelia_conformance.contracts import checked
from entelia_core.admin import AdminUser
from entelia_core.bootstrap import init_ref
from entelia_core.registry import Registry
from entelia_model import Model
from entelia_std.protocol import state_of
from inprocess import data


def m0():
    """0 admin, 1 root, 2 middle (its environment is root), 3 leaf (its environment is middle), 4 model,
    5 R2, 6 an Agent whose environment is leaf. Channels: 1–4 the admin's ends (to root, middle and
    leaf, and to R2), 5 middle–root, 6 leaf–middle, 7 root–model, 8 leaf–R2 (a migration end on both
    sides), 9 agent–leaf, 10 admin–leaf (no admin end), 11 admin–agent."""
    ex = [
        (AdminUser(), {"ends": {"root": init_ref(1, "+"), "middle": init_ref(2, "+"), "leaf": init_ref(3, "+"),
                                "r2": init_ref(4, "+"), "user": init_ref(10, "+"), "agent": init_ref(11, "+")}}),
        (Registry(), {"admins": [init_ref(1, "-")], "table": {"model": {"end": init_ref(7, "+"),
                                                                           "desc": {"kind": "model", "tier": "small"}}}}),
        (Registry(), {"admins": [init_ref(2, "-")], "environment": init_ref(5, "+")}),
        (Registry(), {"admins": [init_ref(3, "-")], "environment": init_ref(6, "+"), "migration": [init_ref(8, "+")],
                      "table": {"r2": {"end": init_ref(8, "+"), "desc": None}}}),
        (Model(), {"model": "echo"}),
        (Registry(), {"admins": [init_ref(4, "-")], "migration": [init_ref(8, "-")]}),
        (Agent(), {"env": {"endpoint": init_ref(9, "+")}}),
    ]
    owners = {1: (0, 1), 2: (0, 2), 3: (0, 3), 4: (0, 5), 5: (2, 1), 6: (3, 2), 7: (1, 4), 8: (3, 5), 9: (6, 3),
              10: (0, 3), 11: (0, 6)}
    return {"executors": [{"id": k, "data": data(p, **kw)} for k, (p, kw) in enumerate(ex)],
            "channels": [{"id": c, "plus": {"owner": a, "payload": []}, "minus": {"owner": b, "payload": []}}
                         for c, (a, b) in owners.items()],
            "exposure": {"admin": 0}}


class System:
    def __init__(self, server, tmp: Path) -> None:
        self.server, self.tmp, self.procs = server, tmp, {}
        (tmp / "worker.json").write_text(json.dumps({"lease_ms": 2000}))
        (server.dir / "aliases" / "admin").write_text("admin-alias")
        self.auth = {"Authorization": "Bearer admin-alias"}

    def start(self, name: str, *types: str) -> None:
        self.procs[name] = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("type_worker.py")), self.server.url,
             str(self.server.dir / "worker.token"), str(self.tmp / "worker.json"), name, *types],
            stdout=open(self.tmp / f"{name}.log", "ab"), stderr=subprocess.STDOUT)

    def stop(self, name: str) -> None:
        p = self.procs.pop(name)
        p.terminate()
        p.wait(timeout=20)

    def call(self, key: str, to: str, req: dict, give: str | None = None) -> None:
        body = {"op": "call", "key": key, "to": to, "req": req, **({"give": give} if give else {})}
        r = httpx.post(f"{self.server.url}/v1/external/admin/inputs", headers=self.auth,
                       json={"input": base64.b64encode(json.dumps(body).encode()).decode()})
        assert r.status_code == 202

    def admin(self) -> dict:
        return state_of(httpx.get(f"{self.server.url}/v1/external/admin/data", headers=self.auth).json()["data"])[1]

    def sent(self, *keys: str) -> None:
        until(lambda: all(k in {c["about"] for c in self.admin()["calls"].values()} for k in keys), 60, keys)

    def result(self, key: str) -> dict:
        return until(lambda: self.admin()["results"].get(key), 60, key)

    def registry(self, admin: int) -> dict:
        s = retained.history(self.server)[-1]
        return next(x for x in s.of("std.registry").values() if init_ref(admin, "-") in x["admins"])


@pytest.fixture
def system(start_server, tmp_path):
    s = System(start_server(m0(), {"lease.reaper_interval_ms": 200}), tmp_path)
    s.start("admin", "std.admin")
    yield s
    for name in list(s.procs):
        s.stop(name)
    logs = "".join(p.read_text() for p in tmp_path.glob("*.log"))
    assert "Traceback" not in logs, logs[-4000:]
    assert retained.violations(s.server) == []


def situations(server) -> dict:
    snapshot, journal = retained.reader(server)
    records = checks.journal(journal, journal(1, 1)["journal_length"])
    return checked(retained.history(server), records, lambda p, a: False)[1]


def test_requests_read_together_are_served_by_their_contracts(system):
    """Forwards, admin ends and listings waiting together: each forward in the commit that reads its
    resolve, non-branching, with its own key; answers passed down two levels; a budget ending
    the chain; a listing with a filter over the table its commit leaves."""
    asked = {f"a{i}": ("user", {"op": "resolve", "name": "model", "budget": 2 + i}) for i in range(4)}
    asked |= {"b0": ("user", {"op": "resolve", "name": "model", "budget": 1}),  # ends at middle
              "b1": ("user", {"op": "resolve", "name": "nothing", "budget": 5}),
              "g0": ("leaf", {"op": "grantAdmin"}), "g1": ("leaf", {"op": "grantAdmin"}),
              "x0": ("user", {"op": "frobnicate"}), "l0": ("user", {"op": "list"})}
    # ten together: the Admin User reserves a result's room for each call outstanding (admin.md C1), and its state has
    # room for ten; ``members`` is asked after them
    for k, (to, req) in asked.items():
        system.call(k, to, req)
    system.sent(*asked)
    system.start("rest", "std.registry", "std.model")
    out = {k: system.result(k) for k in asked}
    assert all("ok" in out[k] for k in ("a0", "a1", "a2", "a3", "g0", "g1"))
    assert out["b0"] == out["b1"] == {"refused": "not_found"}
    assert out["x0"] == {"refused": "unknown_op"} and out["l0"] == {"ok": {"entries": [["r2", None]]}}
    system.call("m0", "leaf", {"op": "members"})
    assert system.result("m0") == {"ok": {"members": []}}
    system.call("i0", "a3", {"op": "infer", "messages": [{"role": "user", "text": "hello"}]})
    assert "ok" in system.result("i0")
    system.call("l1", "root", {"op": "list", "filter": {"kind": "model", "tier": "small"}})
    system.call("l2", "root", {"op": "list", "filter": {"kind": "mcp"}})
    assert [e[0] for e in system.result("l1")["ok"]["entries"]] == ["model"]
    assert system.result("l2") == {"ok": {"entries": []}}
    met = situations(system.server)
    assert met["registry: commit with several forwards"] >= 1 and met["registry: resolved upstream"] >= 8
    assert met["registry: admin end added"] >= 2 and met["registry: listing with a filter"] >= 2


def test_a_name_registered_while_it_is_asked_upstream(system):
    """``not_found`` from upstream for a name registered here meanwhile: the requester gets this
    registry's entry (``ResolveResult``), in the commit that reads the upstream answer."""
    system.start("rest", "std.registry", "std.model")
    system.call("m", "root", {"op": "lookup", "name": "model"})
    assert "ok" in system.result("m")
    system.stop("rest")
    system.call("r", "user", {"op": "resolve", "name": "mine", "budget": 1})
    system.sent("r")
    # read in one commit with the resolve: the forward goes out in that commit, the name is registered
    # in the next one, and the upstream's not_found comes after both
    system.call("reg", "leaf", {"op": "register", "name": "mine"}, give="m")
    system.sent("reg")
    system.start("rest2", "std.registry", "std.model")
    assert "ok" in system.result("r") and system.result("reg") == {"ok": {}}
    system.call("i", "r", {"op": "infer", "messages": [{"role": "user", "text": "again"}]})
    assert "ok" in system.result("i")


def test_a_member_migrates_with_everything_of_it(system):
    """SEL5.4–5.5: an Agent joins leaf by its notice, is listed, and migrates to R2: offered,
    consented, detached with its requests answered, attached. A non-member and an end that is no
    migration end are refused."""
    system.start("rest", "std.registry", "std.model", "std.agent")
    member = init_ref(9, "-")
    until(lambda: system.registry(3)["members"] == [member], 60, "the Agent is leaf's member")
    system.call("m", "leaf", {"op": "members"})
    assert system.result("m") == {"ok": {"members": [member]}}
    system.call("n0", "leaf", {"op": "migrateOut", "ep": init_ref(10, "-"), "to": "r2"})
    system.call("n1", "leaf", {"op": "migrateOut", "ep": member, "to": "nowhere"})
    assert system.result("n0") == system.result("n1") == {"refused": "bad_migration"}
    system.call("go", "leaf", {"op": "migrateOut", "ep": member, "to": "r2"})
    system.call("m2", "leaf", {"op": "members"})
    assert system.result("go") == {"ok": {}} and "ok" in system.result("m2")
    until(lambda: system.registry(4)["members"] == [member], 60, "attached to R2")
    assert system.registry(3)["members"] == []
    system.call("m3", "r2", {"op": "members"})
    assert system.result("m3") == {"ok": {"members": [member]}}
    system.call("c", "agent", {"op": "close"})  # its leave is read by R2
    assert system.result("c") == {"ok": {}}
    until(lambda: system.registry(4)["members"] == [], 60, "the member left R2")
    met = situations(system.server)
    for what in ("offer", "consent", "moved", "member attached", "member added by its notice", "member removed", "members listed"):
        assert met[f"registry: {what}"] >= 1, what
