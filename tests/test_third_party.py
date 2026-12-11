"""A third party's Tool joins the standard system with no change to any standard executor
(sel-target.md §9, the review's first acceptance criterion): its package is installed
(``tests/thirdparty``, nothing in ``packages/`` knows it), the operator's definition creates it in
Root and grants it to sessions, its Worker pool hosts it, and an Agent discovers it by name and
calls it. The Agent, the Session Provider, the User executor and the Registry are unchanged."""

from __future__ import annotations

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
    status, body = d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": "t1", "text": "hello acme"})
    assert status == 202, body
    assert d.done(ALICE, sid, "t1")["result"]["ok"]["text"] == "acme said HELLO ACME"
    [r] = [x for _, t, x, _ in d.states() if t == "std.registry" and any(e[0] == "acme" for e in x["D"])
           and "ui" in [e[0] for e in x["D"]]]  # the session's registry
    assert r["desc"]["acme"] == {"kind": "echo", "text": "echoes text in capitals"}
