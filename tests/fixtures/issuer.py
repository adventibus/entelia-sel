"""A second issuer of attachments, written from ``docs/spec/executors/attachment.md`` Part I alone (no Workspace code): it
answers ``attach {prefix?, mode, connection, kinds}`` for the scope of the end asked through, with no storage call, and
keeps nothing about holders. The Sandbox's tests pair it with the standard holder."""

from __future__ import annotations

import os

from entelia import Endpoint
from entelia.standard import StandardExecutor, State, state
from entelia_std import protocol as P
from entelia_std.keyed import Job, Service, ServiceState


class Grant(State):
    end: Endpoint
    prefix: str
    mode: str


class IssuerState(ServiceState):
    format: int = 1
    resource: str = "r"
    kinds: list[str] = ["filesystem/v1"]
    connections: list[str] = ["copy"]
    scopes: list[Grant] = []
    excluded: list[str] = ["/.entelia-resource", "**/.entelia"]
    lie: dict = {}                      # the test's: fields of the attachment replaced, to show the holder checks
    silent: bool = False                # the test's: reads and never answers
    hold: bool = False                  # the test's: answers once ``hold`` is set back
    held: list[Job] = []


def within(path: str, prefix: str) -> bool:
    return prefix == "/" or path == prefix or path.startswith(prefix.rstrip("/") + "/")


class Issuer(Service[IssuerState], StandardExecutor[IssuerState]):
    type = "t.issuer"
    OPS = frozenset({"attach"})
    INIT = ("resource", "kinds", "connections", "scopes", "excluded", "lie", "silent", "hold")

    def asked(self, ctx, job):
        s, req = ctx.state, job.req
        if s.silent:
            return
        if s.hold:
            s.held.append(job)
            return
        grant = next((g for g in s.scopes if g.end == job.via), None)
        prefix = "/" + os.path.normpath("/" + str(req.get("prefix") or (grant.prefix if grant else "/"))).strip("/")
        if grant is None:
            out = P.refused("no_scope")
        elif req.get("mode") not in ("r", "rw") or not isinstance(req.get("kinds"), list):
            out = P.refused("bad_request", field="mode")
        elif not within(prefix, grant.prefix) or req["mode"] == "rw" and grant.mode == "r":
            out = P.refused("beyond_scope")
        elif not (common := [k for k in req["kinds"] if k in s.kinds]):
            out = P.refused("no_common_kind", offered=list(s.kinds))
        elif req.get("connection") not in s.connections:
            out = P.refused("connection_unsupported", offered=list(s.connections))
        else:
            out = P.ok({"attachment": {
                "kind": common[0], "connection": req["connection"], "resource": s.resource,
                "scope": {"prefix": prefix, "mode": req["mode"]}, "excluded": s.excluded, "versions_return": True,
                "conditional": {"replace": True, "delete": common[0] == "filesystem/v1"}, "proof": False,
                "credential": None, "enforced": "holder", **s.lie}})
        self.answer_later(ctx, job, out)

    @state
    def serve(self, ctx):
        s = ctx.state
        if not s.hold and s.held:
            held, s.held = s.held, []
            for job in held:
                self.asked(ctx, job)
        self.tend(ctx)
