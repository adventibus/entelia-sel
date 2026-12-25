"""MCP (SEL15): an MCP server's tools as Tool operations. The state names the ``server`` (its
identity); the Worker's configuration says how it is reached, by transport (``backend``)."""

from __future__ import annotations

from entelia_std import bounds, credentials, decimals, effects, oauth
from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std.keyed import Job
from entelia_std.tool import CLASSES, ToolService, ToolState

from typing import Any
from urllib.parse import urlsplit

from .backend import McpClient, Unresolvable


def connect(server: str, cfg: dict[str, Any]) -> tuple[McpClient, str | None]:
    """The client for ``server`` under this Worker's configuration, and the connection's own secret."""
    conf = (cfg.get("mcp_servers") or {}).get(server)
    if not conf:
        raise Unresolvable(f"this Worker has no MCP server {server!r}")
    trusted(server, cfg)
    transport = conf.get("transport", "stdio")
    secret = None
    if conf.get("secret"):
        secret = credentials.secret(conf["secret"], cfg)
        if secret is None:
            raise Unresolvable(f"this Worker cannot resolve the secret {conf['secret']!r}")
    if transport == "stdio":
        from .client import StdioClient
        return StdioClient(cfg), secret
    if transport == "http":
        from .http import HttpClient
        return HttpClient(cfg, conf), secret
    raise Unresolvable(f"MCP transport {transport!r} is not known here")


def trusted(server: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """The trust domain whose credential references this server's calls accept
    (``mcp_servers.<server>.trust_domain``; none named: the Worker's own)."""
    name = ((cfg.get("mcp_servers") or {}).get(server) or {}).get("trust_domain", "")
    try:
        return credentials.domain(name, cfg)
    except credentials.UnknownDomain:
        raise Unresolvable(f"this Worker has no trust domain {name!r}") from None


def listing(tools: list[dict]) -> dict:
    """The answer to ``list``. A tool no state can hold (its schema is nested too deep, or has a
    ``NaN``) is left out and named, with why, in ``left_out``: the server's others can be used."""
    kept, left_out = [], {}
    for t in tools:
        if decimals.deeper(P.ok({"tools": [t]}), bounds.DEPTH):
            left_out[str(t["name"])[:64]] = f"nested more than {bounds.DEPTH} levels"
        elif not bounds.representable(t):
            left_out[str(t["name"])[:64]] = "not representable"
        else:
            kept.append(t)
    return P.ok({"tools": kept, **({"left_out": left_out} if left_out else {})})


class McpState(ToolState):
    format: int = 4
    server: str = ""  # the MCP server, reached as the Worker's configuration says
    resource: str = "mcp"
    # The server's effect class (SEL4), fixed at initialization: nonrepeatable unless the definition
    # names a weaker one for a server known to honour it (deduplicated: it honours
    # ``_meta.idempotencyKey``; idempotent or read: its tools are safe to repeat). H_F_T is the
    # server's: the class is the configuration's claim about it, not checked here.
    effect: str = "nonrepeatable"


class Mcp(ToolService[McpState]):
    """An MCP server's tools as Tool operations (SEL15): ``list`` from ``tools/list``; ``invoke``
    maps one-to-one to ``tools/call`` with the secret a credential reference resolves to, under the
    server's configured effect class (``effect``). The call's identity, its ``call_id``, travels in
    ``_meta.idempotencyKey`` for every class but ``read``, which has none."""

    type = "std.mcp"
    effect = "nonrepeatable"  # of the type: the most a server may need. An executor's is its server's, in its state
    OPS = frozenset({"list", "invoke"})
    INIT = ("server", "resource", "effect")
    PARAM_SCHEMAS = {"effect": {"type": "string", "enum": list(CLASSES)}}  # fixed: no rule writes it

    def class_of(self, s: McpState) -> str:
        return s.effect

    def check(self, before: McpState | None, after: McpState) -> bool:
        return super().check(before, after) and after.effect in CLASSES and (before is None or after.effect == before.effect)

    # Its effects (external-effects.md). MCP has no operation that tells what became of a call, so there
    # is no ``reconcile``. ``dedup_ttl_ms`` and ``effect_deadline_ms`` are the server's own guarantees,
    # stated by the operator who knows them (``mcp_servers.<server>``); not stated, there is none.

    @staticmethod
    def _server(s: McpState) -> dict:
        return (runtime.config().get("mcp_servers") or {}).get(s.server) or {}

    @staticmethod
    def client_wait_ms(s: McpState) -> int:
        return int(float(runtime.config().get("mcp_timeout_s", 30)) * 1000)

    def effect_deadline_ms(self, s: McpState) -> int | None:
        return self._server(s).get("effect_deadline_ms")

    def dedup_ttl_ms(self, s: McpState) -> int | None:
        return self._server(s).get("dedup_ttl_ms")

    def target(self, s: McpState, job: Job) -> dict:
        """The server, where it is, and the account used there: as the connection states it
        (``account``), else the name of its own secret, else the resource the call's credential is for. Never a secret, so never a URL's user or query."""
        conf = self._server(s)
        url = urlsplit(str(conf.get("url") or ""))
        where = f"{url.scheme}://{url.hostname}{f':{url.port}' if url.port else ''}{url.path}" if url.hostname else None
        return {"server": s.server, "url": where, "account": conf.get("account") or conf.get("secret") or s.resource}

    def identified(self, req: dict) -> dict:
        return {k: v for k, v in req.items() if k != "cred"}

    def reachable(self, s: McpState, job: Job) -> None:
        connect(s.server, runtime.config())  # Unresolvable: no intent, no answer

    def invoke(self, s: McpState, job: Job) -> dict:
        req = job.req
        try:
            client, own = connect(s.server, runtime.config())
        except credentials.StoreUnavailable:  # before anything was sent: a refusal, not an uncertainty
            return P.refused("store_unavailable")
        if req["op"] == "list":  # each tool with its description and schemas (SEL15)
            [r] = client.session(s.server, [{"method": "tools/list", "params": {}}], own)
            if "error" in r:
                return P.refused("unauthorized" if r["error"].get("message") == "unauthorized" else "server_error")
            return listing([{"name": t.get("name"), "description": t.get("description", ""),
                             "input_schema": t.get("inputSchema", {"type": "object"}),
                             **({"output_schema": t["outputSchema"]} if "outputSchema" in t else {})}
                            for t in r.get("result", {}).get("tools", [])])
        try:
            secret = credentials.resolve(req.get("cred"), s.resource, trusted(s.server, runtime.config()))
        except credentials.StoreUnavailable:
            return P.refused("store_unavailable")
        except oauth.OAuthError:
            return P.refused("bad_credential")
        if secret is None:
            return P.refused("bad_credential")
        [r] = client.session(s.server, [{"method": "tools/call", "params": {
            "name": req.get("operation"), "arguments": req.get("input", {}),
            **({"_meta": {"idempotencyKey": call_id}} if (call_id := effects.current_call_id()) else {})}}], secret)
        if r.get("error", {}).get("message") == "unauthorized":
            return P.refused("unauthorized")
        if "error" in r or r.get("result", {}).get("isError"):
            return P.refused("tool_error")
        texts = [c.get("text") for c in r["result"].get("content", [])]
        structured = r["result"].get("structuredContent")  # shown if the server did not say it in text too
        return P.ok({"content": texts, **({"structured": structured} if structured is not None and not any(texts) else {})})
