"""The package lifecycle (proposals/package-switch.md revision 2 with its C3 correction; production.md
§8.5, §8.6).

C3, Option A, needs no Engine change: every provider a definition makes holds an administrative
end, whose dual the Admin User keeps; withdrawal is the provider's committed, versioned policy,
changed only through that end and acknowledged; a ``prov`` of a withdrawn type is refused at intake
from that state; sub-providers inherit it; a restore brings back the end and the policy together.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from deployment import until
from entelia_std.protocol import state_of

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
    assert d.admin("svc-w", "svc", w1) == {"refused": "not_admin"}
    assert d.admin("svc-p", "svc", {"op": "policy"}) == {"refused": "not_admin"}
    assert d.admin("svc-a", "svc", {"op": "allow", "types": SANDBOX, "version": 1}) == {"refused": "not_admin"}
    assert sandbox_provider(d)["policy_version"] == 0

    assert d.admin("p0", ADMIN_END, {"op": "policy"}) == {"ok": {"version": 0, "withdrawn": [], "subs": []}}
    assert d.admin("gap", ADMIN_END, {**w1, "version": 2}) == {"refused": "version_gap"}
    assert d.admin("w1", ADMIN_END, w1) == {"ok": {"version": 1, "withdrawn": SANDBOX}}
    assert d.admin("w1-again", ADMIN_END, w1) == {"ok": {"version": 1, "withdrawn": SANDBOX}}  # acknowledged as it stands
    prov = {"op": "prov", "type": "std.sandbox", "def": {}}
    assert d.admin("prov-svc", "svc", prov) == {"refused": "withdrawn"}
    assert d.admin("prov-adm", ADMIN_END, prov) == {"refused": "withdrawn"}
    made = sandbox_provider(d)["made"]

    assert d.admin("a2", ADMIN_END, {"op": "allow", "types": SANDBOX, "version": 2}) == {"ok": {"version": 2, "withdrawn": []}}
    assert "ok" in d.admin("prov-adm-2", ADMIN_END, prov)  # prov through the admin end as well
    assert "ok" in d.admin("prov-svc-2", "svc", prov)
    p = sandbox_provider(d)
    assert p["made"] == made + 2 and p["policy_log"] == [[1, "withdraw", SANDBOX], [2, "allow", SANDBOX]]


SPLIT_CONTROL = {"core": ["entelia/core"], "session": ["entelia/session"],
                 "agents": ["entelia/agent", "entelia/model", "entelia/interaction"],
                 "tools": ["entelia/workspace", "entelia/sandbox", "entelia/mcp", "entelia/auth"]}


@pytest.mark.pools(SPLIT_CONTROL)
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
    made = sandbox_provider(d)["made"]
    d.start_worker("session-2", "session")

    def failed():
        [s] = [x for _, t, x, _ in d.states() if t == "std.sessions"]
        return s["sessions"].get(sid, {}).get("status") in ("failed",)
    until(failed, 60, "the session's provisioning refused")
    assert sandbox_provider(d)["made"] == made and not [x for _, t, x, _ in d.states() if t == "std.sandbox"]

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
    assert d.admin("w1", end, {"op": "withdraw", "types": SANDBOX, "version": 1}) == {"ok": {"version": 1, "withdrawn": SANDBOX}}
    subs = [x for x in providers(d).values() if x.get("policy_version") == 1 and "std.provider" not in x["policies"]
            and x.get("admin") is not None and "std.sandbox" in x["policies"] and not x.get("parent")]
    assert any(x["withdrawn"] == SANDBOX for x in subs), subs
    assert d.admin("s2", "sub1", prov) == {"refused": "withdrawn"}  # relayed before the parent acknowledged
    assert d.admin("pol", end, {"op": "policy"})["ok"] == {"version": 1, "withdrawn": SANDBOX, "subs": [1]}
    assert "ok" in d.admin("sub2", "nest", {"op": "prov", "type": "std.provider", "def": {}})  # made after: inherits
    assert d.admin("s3", "sub2", prov) == {"refused": "withdrawn"}
    assert d.admin("a2", end, {"op": "allow", "types": SANDBOX, "version": 2}) == {"ok": {"version": 2, "withdrawn": []}}
    assert d.admin("pol2", end, {"op": "policy"})["ok"]["subs"] == [2, 2]
    assert "ok" in d.admin("s4", "sub2", prov) and "ok" in d.admin("s5", "sub1", prov)
