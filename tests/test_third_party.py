"""A third party's Tool joins the standard system with no change to any standard executor
(sel-target.md §9, the review's first acceptance criterion): its package is installed
(``tests/thirdparty``, nothing in ``packages/`` knows it), the operator's definition creates it in
Root and grants it to sessions, its Worker pool hosts it, and an Agent discovers it by name and
calls it. The Agent, the Session Provider, the User executor and the Registry are unchanged."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

ALICE = "tok-alice"


def add_acme(doc: dict) -> None:
    """The operator's change to the definition: the service in Root, granted to sessions."""
    doc["services"]["acme"] = {"type": "acme.echo", "init": {}, "description": {"kind": "echo"}}
    sessions = doc["services"]["sessions"]["init"]
    sessions["grants"]["acme"] = "$grant:acme"
    sessions["services"].append({"name": "acme", "kind": "shared", "grant": "acme"})
    sessions["descriptions"]["acme"] = {"kind": "echo", "text": "echoes text in capitals"}


@pytest.mark.definition(add_acme, {"model": "acme"})
def test_a_third_party_tool_is_discovered_and_used(deployment):
    d = deployment
    d.start_worker("acme-1", "acme")
    sid = d.session(ALICE)
    status, body = d.post(ALICE, sid, "t1", {"text": "hello acme"})
    assert status == 202, body
    assert d.done(ALICE, sid, "t1")["result"]["ok"]["text"] == "acme said HELLO ACME"
    [r] = [x for _, t, x, _ in d.states() if t == "std.registry" and {"acme", "ui"} <= set(x["table"])]  # the session's registry
    # the definition's description, over the type's own (its package's operations): the Agent's catalog
    assert r["table"]["acme"]["desc"]["text"] == "echoes text in capitals" and "echo" in r["table"]["acme"]["desc"]["operations"]


def acme_executors(d) -> dict:
    return {e: x for e, t, x, _ in d.states() if t == "acme.echo"}


def test_a_worker_package_is_composed_into_a_non_root_registry_by_ordinary_executions(deployment):
    """worker-package.md §2, §5: the acme Worker's environment alone has acme's code; every other
    Worker knows acme by its manifest and descriptor only. Starting acme's Worker creates nothing.
    The Admin User — the executor holding Root's admin end — then composes it with ordinary calls:
    Root creates a provider of registries; the provider provisions a registry and hands its admin
    end to the requester (SEL6 handover); through that end the new, non-Root registry creates the
    acme service, on a Worker without acme's code (its descriptor). The admin discovers it by name
    and calls it. Replacing acme's Worker leaves the executor as it was: the next call is served by
    the new Worker from the same committed state."""
    d = deployment
    core_env = d.worker_env("core")
    probe = "import entelia.packages as p\ntry:\n    p.program('acme.echo')\nexcept p.PackageError as e:\n    print(e)"
    out = subprocess.run([sys.executable, "-c", probe], env=core_env, capture_output=True, text=True, check=True)
    assert "only the metadata of acme/echo" in out.stdout  # no implementation where the registry runs
    assert subprocess.run([sys.executable, "-c", "import acme_echo"], env=core_env).returncode != 0

    d.start_worker("acme-1", "acme")
    time.sleep(1.0)
    assert acme_executors(d) == {}  # a running Worker creates, registers and connects nothing

    # the team's Registry may make the third party's type: its approved list is part of its init (registry.md §2, D2)
    policy = {"std.registry": {"init": {"admins": [{"$ref": "handover"}], "approved": ["acme.echo"], "approved_at": 1},
                               "overrides": {}}}
    assert "ok" in d.admin("teams", "root", {"op": "create", "name": "teams", "type": "std.provider",
                                             "init": {"policies": policy}})
    assert "ok" in d.admin("teams:end", "root", {"op": "lookup", "name": "teams"})
    assert "ep" in d.admin("team", "teams:end", {"op": "prov", "type": "std.registry", "def": {}})["ok"]
    assert "ok" in d.admin("team:acme", "team", {"op": "create", "name": "acme", "type": "acme.echo", "init": {},
                                                 "desc": {"kind": "echo"}})
    listed = d.admin("team:list", "team", {"op": "list", "filter": {"kind": "echo"}})["ok"]
    assert [e[0] for e in listed["entries"]] == ["acme"], listed  # discovered by its description
    assert "ep" in d.admin("acme", "team", {"op": "lookup", "name": "acme"})["ok"]
    assert d.admin("echo:1", "acme", {"op": "echo", "text": "one"}) == {"ok": {"echo": "ONE"}}

    [(executor, before)] = acme_executors(d).items()
    d.kill_worker("acme-1")
    d.start_worker("acme-2", "acme")
    assert d.admin("echo:2", "acme", {"op": "echo", "text": "two"}) == {"ok": {"echo": "TWO"}}
    [(again, after)] = acme_executors(d).items()
    assert again == executor  # the same logical executor, its record continued
    assert [r["job"]["req"]["text"] for r in after["record"]] == ["one", "two"]
    assert before["record"] == after["record"][:1]
