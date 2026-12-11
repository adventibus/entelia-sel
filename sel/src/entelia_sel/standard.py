"""The standard configuration (docs/spec/programs.md §14): the initial configuration ``M0`` of a
system offering Sessions, and the administrator's calls that build it (until system definitions,
M2-B). Programs are referred to by type; they come from the installed packages (``packages``).

``M0``: the Session Provider (exposed as ``sessions``) holds one end toward each standard service —
Model, Workspace, the Sandbox provider (a Sandbox per session), MCP, Auth — whose initial states
record that end as the Workspace's root scope and the Auth Service's admin end. Everything else (sessions, their registries, User
executors, User Interaction services, Agents) is created at run time.
"""

from __future__ import annotations

import base64
from typing import Any

from entelia import codec

from entelia.packages import program

SERVICES = ["model", "workspace", "sandbox", "mcp", "auth"]


def init_ref(k: int, sign: str) -> dict:
    return {"chan": {"init": k}, "sign": sign}


def m0() -> dict[str, Any]:
    """``M0 = {u, Root}`` (programs.md §4): the administrator's User executor (exposed as ``admin``)
    holding Root's only admin end; everything else is created by ``configure``'s calls."""
    u, root = program("std.admin")(), program("std.registry")()
    states = [(u, {"ends": {"root": init_ref(1, "+")}}), (root, {"admins": [init_ref(1, "-")]})]
    executors = []
    for k, (p, params) in enumerate(states):
        b = p.initial_state(p.initial(**params))[1]
        executors.append({"id": k, "data": [{"msg": base64.b64encode(m).decode(), "count": c} for m, c in b.items()]})
    return {"executors": executors,
            "channels": [{"id": 1, "plus": {"owner": 0, "payload": []}, "minus": {"owner": 1, "payload": []}}],
            "exposure": {"admin": 0}}


def configure(*, workspace_root: str, mcp_command: list[str], model_script: str = "summarize") -> list[list[dict]]:
    """The administrator's calls that build the standard configuration under Root (C11.1 Create), in
    two stages — each stage's answers awaited before the next, since a channel's messages are a
    multiset with no order: the services, then the Session Provider with a new end to each service
    and the Workspace's root scope and the Auth admin end moved to it (Root keeps neither)."""
    def create(name: str, type_: str, init: dict, move: list[str] | None = None) -> dict:
        return {"op": "call", "key": f"create-{name}", "to": "root",
                "req": {"op": "create", "name": name, "type": type_, "init": init, "move": move or []}}

    return [[
        create("model", "std.model", {"script": model_script}),
        create("workspace", "std.workspace", {"root": workspace_root, "scopes": [["$self", "/", "rw"]]}),
        create("sandbox", "std.provider", {"types": ["std.sandbox"]}),  # one Sandbox per session
        create("mcp", "std.mcp", {"command": mcp_command}),
        create("auth", "std.auth", {"admins": ["$self"]}),
    ], [
        create("sessions", "std.sessions", {"grants": {n: f"$grant:{n}" for n in SERVICES}},
               move=["workspace", "auth"]),
    ]]


def state_of(data_json: list[dict]) -> tuple[str, Any] | None:
    """``(type, state)`` of executor data as the External API returns it (``[{msg, count}]``)."""
    from entelia.wire import Payload
    return codec.decode_typed(Payload.from_json(data_json))
