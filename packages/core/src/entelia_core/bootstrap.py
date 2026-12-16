"""Bootstrapping a system (docs/spec/programs.md §14; docs/plans/sel-target.md §8): the minimal
initial configuration ``M0 = {Admin User, Root}``, and the Admin User's calls that start the
configurator on a plan compiled from a system definition (``entelia_core.definitions``;
``definitions/standard-agent-system.yaml``). Programs are referred to by type; they come from the
installed packages.
"""

from __future__ import annotations

import base64
from typing import Any

from entelia.packages import program
from entelia_std.effects import new_namespace


def init_ref(k: int, sign: str) -> dict:
    return {"chan": {"init": k}, "sign": sign}


def m0() -> dict[str, Any]:
    """``M0 = {u, Root}`` (programs.md §4): the administrator's User executor (exposed as ``admin``)
    holding Root's only admin end; everything else is built by the configurator (``bootstrap``)."""
    u, root = program("std.admin")(), program("std.registry")()
    states = [(u, {"ends": {"root": init_ref(1, "+")}}), (root, {"admins": [init_ref(1, "-")]})]
    executors = []
    for k, (p, params) in enumerate(states):
        b = p.initial_state(p.initial(**params))[1]
        executors.append({"id": k, "data": [{"msg": base64.b64encode(m).decode(), "count": c} for m, c in b.items()]})
    return {"executors": executors,
            "channels": [{"id": 1, "plus": {"owner": 0, "payload": []}, "minus": {"owner": 1, "payload": []}}],
            "exposure": {"admin": 0}}


DEFINITION = "standard-agent-system.yaml"  # in the repository's definitions/


def bootstrap(plan: list[dict], lock: dict | None = None, namespace: str | None = None) -> list[list[dict]]:
    """The Admin User's calls that start the configurator on ``plan`` (docs/plans/sel-target.md
    §8.1), in stages, each stage's answers awaited before the next (a channel's messages are a
    multiset with no order): a new admin end of Root (``grantAdmin``, SEL-14) and the configurator
    created in Root; an end to the configurator; ``run(plan)``, giving it the admin end. The last
    answer comes when the plan has finished or failed. Every call is keyed: the Admin User never
    sends a key twice, so a bootstrap repeated by the operator does nothing new. ``lock``: the
    system's package lock, committed with the run (``entelia_std.lock``). ``namespace``: the system's
    (``entelia_std.effects.new_namespace``), which its Workers' configuration and its effect ledgers
    name too; made here if not given."""
    namespace = namespace or new_namespace()

    def call(key: str, to: str, req: dict, give: str | None = None) -> dict:
        c = {"op": "call", "key": key, "to": to, "req": req}
        return {**c, "give": give} if give else c

    return [
        [call("bootstrap:admin", "root", {"op": "grantAdmin"}),
         call("bootstrap:create", "root", {"op": "create", "name": "configurator", "type": "std.configurator",
                                           "init": {}})],
        [call("bootstrap:lookup", "root", {"op": "lookup", "name": "configurator"})],
        [call("bootstrap:run", "bootstrap:lookup", {"op": "run", "plan": plan, "namespace": namespace,
                                                      **({"lock": lock} if lock else {})},
              give="bootstrap:admin")],
    ]
