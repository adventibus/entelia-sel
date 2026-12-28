"""MCP (SEL15; docs/spec/executors/mcp.md): one MCP server's tools as the operations of one executor.

The state names the ``server`` (its identity); the Worker's configuration says how it is reached, by
transport (``backend``). ``list`` gives the server's tools, each with its ``digest``, following the
server's pages; ``invoke`` calls one as the principal whose credential reference the caller passes.

**Ends** (``ends``, fixed at creation). ``bound``, the default: only the ends the executor recorded carry
rights (``narrowed``: those its creator named, and those it made by ``derive`` or ``narrow``); a plain
duplicate carries nothing (``unbound``). ``open``, only when the creator chooses it: every end may use every
tool. The management end (``manage``) carries ``describe`` and the ``Stop`` notice only.

**Ending.** A ``Stop`` through the management end sets ``stopping``: what was read before is answered, new
calls are ``refused(ending)``, settlement is still served; then ``ENDING`` gives back every tracked Wait, then every
end, and ``ENDED`` terminates in the next activation.

Handlers only digest into state (``asked``, ``on_stop``). Control states (``step``; mcp.md §II.5, §II.5a), its own on
the library (``entelia_std.tool``): ``SERVE``, ``RECOVER``, ``ADOPT``, ``ENDING`` and ``ENDED``.
Everything that changes what is sent or answered (the class, ``timeout_s``, ``limits``, ``fixed_tools``) is
committed at creation, never read from a Worker's configuration."""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any
from urllib.parse import urlsplit

from entelia.errors import Transient
from entelia.raw import Endpoint
from entelia.standard import HandlerContext, State, TransitionContext, handle, state
from entelia_std import bounds, credentials, decimals, effects, oauth, timing
from entelia_std import protocol as P
from entelia_std import runtime
from entelia_std.jcs import jcs, sha256
from entelia_std.keyed import Job
from entelia_std.tool import ADOPT, ADOPTION, CLASSES, RECOVER, SERVE, UNRESOLVED, ToolService, ToolState, Unknown

from .backend import McpClient, NotSent, Uncertain, Unresolvable

SETTLING = frozenset({"check_effect", "record_resolution", "unsettled"})    # served after ``Stop`` too
ENDING, ENDED = "ENDING", "ENDED"            # its own control states (mcp.md §II.5a)
PAGES = 64                  # server pages one ``list`` answer follows at most
TIMEOUT_S = 300             # the longest ``timeout_s``: one request's wait stays inside an activation (mcp.md §9)
LISTING_ROOM = 512          # what a ``list`` answer keeps free for its ``fingerprint`` and ``next``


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


def whose(server: str, resource: str, reference: Any) -> dict | None:
    """``{principal, scope}`` that a credential reference stands for at ``resource`` in the server's trust domain, read
    from the store (``credentials.grant``): never the secret. ``None`` if the store has no such grant.
    ``StoreUnavailable`` if it cannot be read."""
    cfg = trusted(server, runtime.config())
    try:
        return credentials.grant(reference, resource, cfg)
    except credentials.StoreUnavailable:
        raise
    except (RuntimeError, OSError, ValueError):     # a Worker with no store of grants: it resolves none either
        return None


# ---- what a listing and an answer carry ------------------------------------------------------------------------


def entry(t: Any) -> dict | None:
    """A ``ToolEntry`` without its ``digest``, from one tool of ``tools/list``; ``None`` if it has no name."""
    if not isinstance(t, dict) or not isinstance(t.get("name"), str):
        return None
    out = {"name": t["name"], "description": t.get("description") if isinstance(t.get("description"), str) else "",
           "input_schema": t.get("inputSchema", {"type": "object"})}
    if "outputSchema" in t:
        out["output_schema"] = t["outputSchema"]
    return out


def held(e: dict) -> str | None:
    """Why no state can hold the entry, or ``None``."""
    if decimals.deeper(P.ok({"tools": [e]}), bounds.DEPTH):
        return f"nested more than {bounds.DEPTH} levels"
    if not bounds.representable(e):
        return "not representable"
    return None


def digest(e: dict) -> str:
    """The tool's revision (mcp.md §4.1): the digest of the canonical form of its entry without ``digest``."""
    return "sha256:" + sha256(decimals.normal(e))


def fingerprint(tools: list[dict], cursor: Any) -> str:
    """What one ``list`` answer saw: its sorted ``[name, digest]`` pairs, with the ``cursor`` it was asked from."""
    return "sha256:" + sha256({"tools": sorted([t["name"], t["digest"]] for t in tools), "cursor": cursor})


def wrap(cursor: Any, index: int) -> str:
    """``next``: the server's page cursor and the place in that page to go on from."""
    return "mcp:" + base64.urlsafe_b64encode(jcs({"c": cursor, "i": index}).encode()).decode()


def unwrap(text: Any) -> tuple[Any, int] | None:
    """The ``(server cursor, place)`` of a ``next``; ``(None, 0)`` for none; ``None`` if it is no ``next`` of ours."""
    if text is None:
        return None, 0
    try:
        got = json.loads(base64.urlsafe_b64decode(text[4:].encode()).decode()) if text.startswith("mcp:") else None
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    if not isinstance(got, dict) or set(got) != {"c", "i"} or type(got["i"]) is not int or got["i"] < 0 \
            or not (got["c"] is None or isinstance(got["c"], str)):
        return None
    return got["c"], got["i"]


def parts(content: Any) -> tuple[list[dict], list[dict]]:
    """The parts carried (``text``, ``resource_link``, a text ``resource``) and those named in ``omitted``: none is
    dropped (mcp.md §4.2)."""
    shown: list[dict] = []
    omitted: list[dict] = []
    for i, c in enumerate(content if isinstance(content, list) else []):
        kind = c.get("type") if isinstance(c, dict) else None
        res = c.get("resource") if isinstance(c, dict) else None
        if kind == "text" and isinstance(c.get("text"), str):
            shown.append({"type": "text", "text": c["text"]})
        elif kind == "resource_link" and isinstance(c.get("uri"), str):
            shown.append({"type": "resource_link", "uri": c["uri"],
                          **({"name": c["name"]} if isinstance(c.get("name"), str) else {}),
                          **({"mime_type": c["mimeType"]} if isinstance(c.get("mimeType"), str) else {})})
        elif kind == "resource" and isinstance(res, dict) and isinstance(res.get("uri"), str) and isinstance(res.get("text"), str):
            shown.append({"type": "resource", "uri": res["uri"],
                          **({"mime_type": res["mimeType"]} if isinstance(res.get("mimeType"), str) else {}), "text": res["text"]})
        else:
            data = c.get("data") if isinstance(c, dict) else None
            data = res.get("blob") if isinstance(res, dict) and data is None else data
            omitted.append({"index": i, "type": kind if isinstance(kind, str) else "unknown",
                            **({"bytes": len(data) * 3 // 4} if isinstance(data, str) else {})})
    return shown, omitted


def rpc_error(r: dict) -> dict | None:
    """The answer an ``error`` response of ``tools/call`` gives (mcp.md §5), ``None`` if it is a result. A JSON-RPC
    error with no code is no answer that can be read: ``Unknown``."""
    if "error" not in r:
        return None
    e = r["error"]
    if not isinstance(e, dict):
        raise Unknown("an error that is no JSON-RPC error")
    message = e.get("message") if isinstance(e.get("message"), str) else ""
    if message == "unauthorized" or e.get("status") in (401, 403):
        return P.refused("unauthorized")
    code = e.get("code")
    if type(code) is not int:
        raise Unknown("an error with no code")
    if code == -32601:
        return P.refused("unsupported")
    if code == -32602:
        return P.refused("invalid_params", message=message[:200])
    return P.ok({"content": [{"type": "text", "text": message}], "error": True, "rpc_error": {"code": code, "message": message}})


def listed_error(r: dict) -> dict | None:
    """The refusal an ``error`` response of ``tools/list`` gives, ``None`` if it is a result."""
    if "error" not in r:
        return None
    e = r["error"] if isinstance(r["error"], dict) else {}
    if e.get("message") == "unauthorized" or e.get("status") in (401, 403):
        return P.refused("unauthorized")
    return P.refused("rejected", code=e["code"]) if type(e.get("code")) is int else P.refused("unavailable")


def page(r: dict) -> tuple[list, Any] | None:
    """The tools and the ``nextCursor`` of a ``tools/list`` result, or ``None`` if it is none."""
    result = r.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("tools", []), list):
        return None
    after = result.get("nextCursor")
    return result.get("tools", []), after if isinstance(after, str) and after else None


# ---- the state ------------------------------------------------------------------------------------------------


class Bound(State):
    omit_defaults = ("tools",)
    end: Endpoint               # ours; whoever holds the other end may use ``tools``
    tools: list[str] | None = None      # None: every tool of the server


class Limits(State):
    """The server's guarantees, as the definition states them (mcp.md §6, §9); none stated, none assumed."""
    omit_defaults = ("effect_deadline_ms", "dedup_ttl_ms", "repeat_safe_invoke", "supersedable_invoke")
    effect_deadline_ms: int | None = None   # it refuses a request older than this
    dedup_ttl_ms: int | None = None         # it knows an idempotency key this long (``deduplicated``)
    repeat_safe_invoke: bool = False        # a repeat of ``invoke`` is safe under concurrent callers
    supersedable_invoke: bool = False       # superseding an ``invoke`` is safe for this server


class McpState(ToolState):
    omit_defaults = (*ToolState.omit_defaults, "step", "stopping")
    format: int = 8
    step: str = SERVE  # the control state: SERVE, RECOVER, ADOPT, ENDING, ENDED
    server: str = ""  # the MCP server, reached as the Worker's configuration says
    resource: str = "mcp"  # what Auth must grant for a ``cred``
    # The server's effect class (SEL4), fixed at initialization: nonrepeatable unless the definition
    # names a weaker one for a server known to honour it (deduplicated: it honours
    # ``_meta.idempotencyKey``; idempotent or read: its tools are safe to repeat). H_F_T is the
    # server's: the class is the configuration's claim about it, not checked here.
    effect: str = "nonrepeatable"
    ends: str = "bound"     # "bound": only the ends in ``narrowed`` carry rights; "open": every end
    timeout_s: int = 30     # the wait for one request, past which a call is ``uncertain``; 1..TIMEOUT_S
    narrowed: list[Bound] = []      # with ``ends: bound``, the ends that carry rights (by the creator, ``narrow``, ``derive``)
    limits: Limits = Limits()
    manage: Endpoint | None = None  # the management end: ``describe`` and ``Stop`` only
    stopping: bool = False          # ``Stop`` came through ``manage`` (X12)
    fixed_tools: dict[str, str] | None = None   # ``tools_fixed``: each tool's name and digest, fixed at creation

    def bound_to(self, e: Endpoint) -> Bound | None:
        return next((b for b in self.narrowed if b.end == e), None)


CONSTANT = ("server", "resource", "effect", "ends", "timeout_s", "limits", "fixed_tools")


class Mcp(ToolService[McpState]):
    """An MCP server's tools as Tool operations (SEL15): ``list`` from ``tools/list``; ``invoke``
    maps one-to-one to ``tools/call`` with the secret a credential reference resolves to, under the
    server's configured effect class (``effect``). The call's identity, its ``call_id``, travels in
    ``_meta.idempotencyKey`` for every class but ``read``, which has none."""

    type = "std.mcp"
    control_field = "step"
    effect = "nonrepeatable"  # of the type: the most a server may need. An executor's is its server's, in its state
    LOCAL = frozenset({"narrow", "derive"})
    OPS = frozenset({"list", "invoke"}) | LOCAL
    EFFECT_FREE = frozenset({"list"})       # no outside effect: an unknown one is closed ``not_happened`` on ``no_effect``
    REPEAT_SAFE = frozenset({"list"})       # and ``invoke`` where the definition states it (``limits``)
    SUPERSEDABLE = frozenset({"invoke"})    # only where the definition states it: ``achieved`` says no otherwise
    INIT = ("server", "resource", "effect", "ends", "timeout_s", "narrowed", "limits", "manage", "fixed_tools")
    HISTORY = (*ToolService.HISTORY, "narrowed", "manage")      # each goes with its channel
    PARAM_SCHEMAS = {"effect": {"type": "string", "enum": list(CLASSES)},  # fixed: no rule writes it
                     "ends": {"type": "string", "enum": ["open", "bound"]},
                     "timeout_s": {"type": "integer", "minimum": 1, "maximum": TIMEOUT_S}}

    def class_of(self, s: McpState) -> str:
        return s.effect

    def check(self, before: McpState | None, after: McpState) -> bool:
        if not super().check(before, after) or after.effect not in CLASSES or after.ends not in ("open", "bound") \
                or type(after.timeout_s) is not int or not 1 <= after.timeout_s <= TIMEOUT_S:
            return False
        if after.ends == "open" and after.narrowed or after.manage is not None and after.bound_to(after.manage):
            return False
        if before is None:
            return True
        return all(getattr(before, f) == getattr(after, f) for f in CONSTANT) \
            and after.manage in (before.manage, None) and (not before.stopping or after.stopping) \
            and (after.stopping or after.step not in (ENDING, ENDED))

    # ---- what it declares of its effects (tool.md §4.3): committed at creation, the same on every Worker ----------

    @staticmethod
    def _server(s: McpState) -> dict:
        return (runtime.config().get("mcp_servers") or {}).get(s.server) or {}

    @staticmethod
    def client_wait_ms(s: McpState) -> int:
        return s.timeout_s * 1000

    @staticmethod
    def effect_deadline_ms(s: McpState) -> int | None:
        return s.limits.effect_deadline_ms

    @staticmethod
    def dedup_ttl_ms(s: McpState) -> int | None:
        return s.limits.dedup_ttl_ms

    def gone(self, s: McpState, row: dict) -> bool:
        """``process_gone`` (tool.md §6), for a stdio server only: its process was the only path to the effect, and the
        client ends it whenever a call's answer did not come, before that attempt is recorded as ended. An attempt
        lost with its Worker proves nothing."""
        return self._server(s).get("transport", "stdio") == "stdio" and bool(row["attempts"]) \
            and all(a["outcome"] in ("failed", "finished") for a in row["attempts"])

    def fences(self, s: McpState) -> list[str]:
        return [f for f, can in (("deadline", s.limits.effect_deadline_ms is not None),
                                 ("process_gone", self._server(s).get("transport", "stdio") == "stdio")) if can]

    def achieved(self, s: McpState, wanted: dict, req: dict, result: Any) -> bool:
        """A later ``invoke`` covers an earlier one (mcp.md §6) only where the definition states superseding is safe: the
        same ``operation`` and ``input`` (principal and scope are the target's, compared by the ledger), and a result that
        is no failure."""
        return s.limits.supersedable_invoke and wanted.get("op") == req.get("op") == "invoke" \
            and wanted.get("operation") == req.get("operation") \
            and decimals.normal(wanted.get("input", {})) == decimals.normal(req.get("input", {})) \
            and isinstance(result, dict) and result.get("error") is False and "rpc_error" not in result

    def target(self, s: McpState, job: Job) -> dict:
        """The server, where it is, and the account used there: as the connection states it
        (``account``), else the name of its own secret, else the resource the call's credential is for. Never a secret,
        so never a URL's user or query. With a credential, also the principal and scope it stands for (mcp.md §7)."""
        conf = self._server(s)
        url = urlsplit(str(conf.get("url") or ""))
        where = f"{url.scheme}://{url.hostname}{f':{url.port}' if url.port else ''}{url.path}" if url.hostname else None
        out = {"server": s.server, "url": where, "account": conf.get("account") or conf.get("secret") or s.resource}
        if job.req.get("cred") is not None:
            try:
                w = whose(s.server, s.resource, job.req["cred"])
            except credentials.StoreUnavailable as e:
                raise Transient(f"the credential store: {e}"[:300]) from e
            if w is not None:
                out |= w
        return out

    def identified(self, req: dict) -> dict:
        return {k: v for k, v in req.items() if k != "cred"}

    def answer_bytes(self, req: dict) -> int:
        return bounds.SMALL if req["op"] in self.LOCAL else super().answer_bytes(req)

    # ---- what arrives: handlers note it, and decide refusals that need nothing outside -----------------------------

    def tools_of(self, s: McpState, via: Endpoint) -> tuple[bool, list[str] | None]:
        """Whether the end carries rights, and its tools (``None``: every one)."""
        if s.ends == "open":
            return True, None
        b = s.bound_to(via)
        return (b is not None, b.tools if b is not None else None)

    def malformed(self, s: McpState, via: Endpoint, req: dict) -> str | None:
        """Why a call through an end with rights is refused before it is served (X2, X5), or ``None``."""
        op = req["op"]
        if op == "invoke":
            if not isinstance(req.get("operation"), str) or not isinstance(req.get("input", {}), dict) \
                    or not isinstance(req.get("expect", ""), str):
                return "bad_request"
            tools = self.tools_of(s, via)[1]
            return "not_permitted" if tools is not None and req["operation"] not in tools else None
        if op == "list":
            limit, cursor = req.get("limit", 1), req.get("cursor")
            return None if type(limit) is int and limit >= 1 and (cursor is None or unwrap(cursor) is not None) else "bad_request"
        if op in ("narrow", "derive") and s.ends != "bound":
            return "unsupported"
        if op == "narrow":
            tools = req.get("tools")
            if not isinstance(tools, list) or not tools or not all(isinstance(t, str) for t in tools) or len(set(tools)) != len(tools):
                return "bad_request"
        return None

    def asked(self, ctx: HandlerContext[McpState], job: Job):
        s, op, via = ctx.state, job.req["op"], job.via
        if op == "reconcile":                                       # X7: MCP cannot ask what became of a call (§4.5)
            return self.answer_later(ctx, job, P.refused("unknown_op"))
        if via == s.manage:                                         # X13: describe only
            if op != "describe":
                return self.answer_later(ctx, job, P.refused("not_permitted"))
            if s.stopping:
                return self.answer_later(ctx, job, P.refused("ending"))
        elif s.stopping:                             # X14, X15
            if self.entry(s, job) is None and not (op in SETTLING and self.class_of(s) != "read"):
                return self.answer_later(ctx, job, P.refused("ending"))
        elif via not in s.resolvers:                                # a resolver's rights are the shared Tool's (H6)
            if not self.tools_of(s, via)[0]:                        # X1
                return self.answer_later(ctx, job, P.refused("unbound"))
            if why := self.malformed(s, via, job.req):              # X2, X5
                return self.answer_later(ctx, job, P.refused(why))
        super().asked(ctx, job)                                     # X3, X4, X6: work

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[McpState], m: P.Stop):
        """X12: through the management end, once, it ends the executor; any other is read and has no effect (X10)."""
        s = ctx.state
        if s.manage is not None and ctx.via == s.manage and not s.stopping:
            s.stopping = True
        else:
            s.strays += 1

    # ---- what it does -----------------------------------------------------------------------------------------

    # ---- its own states on the library (tool.md §II.12 items 1–3): SERVE, RECOVER, ADOPT ------------------------

    @state(SERVE)
    def serving(self, ctx: TransitionContext[McpState]):
        """Serve each call in ``work``, one commit per call (tool.md §II.3.1).
        Waits for: calls, answers owed, a Wait's ``woke``. Sends: each call's reply; a resolver end with its ``ok``.
        Next: ``RECOVER`` when a lost activation left an intent; what ``select`` names; else rests."""
        s = ctx.state
        if self.lost_intents(s):            # (a) no activation of SERVE leaves one committed: a lost Worker's
            return ctx.enter(RECOVER)
        self.upkeep(ctx)                    # (b)
        self.keep_what_came(ctx)
        while (job := self.next_call(s)) is not None:      # (c) one commit per call
            s.work.remove(job)
            self.serve_call(ctx, job)
            ctx.commit()
        self.upkeep(ctx)                    # (d)
        if (then := self.select(ctx)) is not None:
            return ctx.enter(then)

    def select(self, ctx: TransitionContext[McpState]) -> str | None:
        """``SERVE`` (d), a pure lookup: with ``stopping`` and nothing left to serve, ``ENDING``; the adoption due → ``ADOPT``."""
        if ctx.state.stopping:
            return ENDING
        return ADOPT if self.adopt_wanted(ctx) else None


    @state(RECOVER)
    def recovering(self, ctx: TransitionContext[McpState]):
        """Answer ``uncertain`` once for each intent a lost activation left (tool.md §II.3.1, recovery).
        Waits for: nothing. Sends: ``uncertain {call_id}`` per intent (a local operation's answer). Next: ``SERVE``."""
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        lost = self.lost_intents(ctx.state)
        for k in lost:                      # one commit per intent; the last holds the step
            self.recover(ctx, k)
            if k is not lost[-1]:
                ctx.commit()
        ctx.enter(SERVE)

    @state(ADOPT)
    def adopting(self, ctx: TransitionContext[McpState]):
        """Adopt the operator's ledger resolutions for orphans, and keep the Wait for the next look (timing.md
        Pattern B). Waits for: ``adopt_next``. Sends: nothing to a caller; spawns a ``std.wait``, or gives a tracked
        one's end back. Next: ``SERVE``."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        if self.adopt_due(ctx, now):        # an unusable ledger: NotHere, nothing committed; another activation looks
            self.adopt_found(ctx)
            s.adopt_next = now + s.adopt_ms
        until, back, earlier = self.adopt_plan(ctx, now)
        for w in back:                      # cancelled: its end back (one already back with its ``woke`` is only dropped)
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            self.untrack(s, w)
        if until is not None:
            wid = self.next_wait_id(s, ADOPTION)
            self.track(s, wid, ctx.spawn("std.wait", timing.wait_init(until, wid)), until, now)
        if earlier is not None:             # B3: the newest tracked Wait moved to an earlier due, no new Wait
            self.retime(ctx, *earlier)
        ctx.enter(SERVE)

    @state(ENDING)
    def ending(self, ctx: TransitionContext[McpState]):
        """Give back every tracked Wait, then every end, once ``Stop`` came and nothing is owed (§II.5). Waits for:
        ``work``, ``answers`` and intents empty. Sends: each Wait's end, then every end, given back. Next: ``SERVE``
        (something to serve), ``ENDED``. Unsettled calls stay in the effect ledger, for the operator."""
        s = ctx.state
        if s.answers or s.work or self.lost_intents(s):                     # (a)
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        if s.waits:                                                         # (b) cancelled: each Wait's end back
            for w in list(s.waits):
                if self.there(ctx, w.ep):
                    ctx.transfer(w.ep, via=w.ep)
                self.untrack(s, w)
            ctx.commit()
        for e in list(ctx.view.endpoints):                                  # (c) bound, plain, resolver and ``manage``
            if not ctx.owns(e):             # closed with its other end just before
                continue
            if not ctx.owns(e.dual):
                ctx.transfer(e, via=e)
            elif e.sign == "+" and not ctx.view.unread(e) and not ctx.view.unread(e.dual):
                ctx.close(e)                # a channel given back, with nothing unread
                self.closed(s, {e, e.dual})
        ctx.enter(ENDED)

    @state(ENDED)
    def ended(self, ctx: TransitionContext[McpState]):
        """Terminate in the first commit of an activation with no end in view; else rest."""
        if not ctx.view.endpoints:
            ctx.terminate()

    def repeated(self, ctx: TransitionContext[McpState], job: Job) -> bool:
        """A renewed reference of the same principal and scope is the same call; one of another is ``conflict`` (§7)."""
        s, k = ctx.state, self.entry(ctx.state, job)
        if k is not None and k.job != job and k.out is not None and self.renewed(s, k.job.req, job.req):
            self.reply(ctx, job, k.out)
            return True
        return super().repeated(ctx, job)

    def renewed(self, s: McpState, was: dict, now: dict) -> bool:
        if self.identified(was) != self.identified(now) or was.get("cred") is None or now.get("cred") is None:
            return False
        try:
            a, b = whose(s.server, s.resource, was["cred"]), whose(s.server, s.resource, now["cred"])
        except credentials.StoreUnavailable as e:
            raise Transient(f"the credential store: {e}"[:300]) from e
        return a is not None and a == b

    def unfit(self, s: McpState, job: Job) -> str | None:
        """Before the intent, the credential's principal and scope are read for the call's identity (never the secret)."""
        if job.req.get("cred") is not None:
            try:
                whose(s.server, s.resource, job.req["cred"])
            except credentials.StoreUnavailable:
                return "store_unavailable"
        return None

    def reachable(self, s: McpState, job: Job) -> None:
        connect(s.server, runtime.config())  # Unresolvable: no intent, no answer

    def act_local(self, ctx: TransitionContext[McpState], job: Job):
        if job.req["op"] == "describe":
            return P.ok(self.describe(ctx.state, job.via))
        return super().act_local(ctx, job)

    def local(self, ctx: TransitionContext[McpState], job: Job) -> dict:
        """``narrow``, ``derive``: a new end limited to the asking end's tools, or some of them; the new end, its record
        and the answer that transfers it are one commit (II.5 step 7)."""
        s, req = ctx.state, job.req
        if s.ends != "bound":
            return P.refused("unsupported")
        found, tools = self.tools_of(s, job.via)
        if not found or not self.there(ctx, job.via):
            return P.refused("unbound")
        if req["op"] == "narrow":
            tools = sorted(t for t in req["tools"] if tools is None or t in tools)
        mine = ctx.duplicate(job.via)
        s.narrowed.append(Bound(mine, None if tools is None else list(tools)))
        return P.ok({"ep": P.ref(mine.dual)})

    def closed(self, s: McpState, ends: set) -> None:
        """A narrowed or derived end leaves with its channel; so does the management end (II.7)."""
        super().closed(s, ends)
        s.narrowed = [b for b in s.narrowed if b.end not in ends]
        if s.manage in ends:
            s.manage = None

    def describe(self, s: McpState, via: Endpoint) -> dict:
        """``describe`` (mcp.md §4.3): no ``ops`` revisions, for each tool's revision is its ``digest`` in ``list``."""
        effects_ = {"class": s.effect, "repeat_safe": sorted({"list", *(("invoke",) if s.limits.repeat_safe_invoke else ())}),
                    "effect_free": ["list"], "supersedable": ["invoke"] if s.limits.supersedable_invoke else [],
                    "fences": self.fences(s), "reconcile": False, "unresolved_limit": UNRESOLVED, "retain_results": True}
        for name in ("dedup_ttl_ms", "effect_deadline_ms"):
            if (v := getattr(s.limits, name)) is not None:
                effects_[name] = v
        found, tools = self.tools_of(s, via)
        return {"server": s.server, "resource": s.resource, "list_needs_cred": not self._server(s).get("secret"),
                "ends": s.ends, "tools_fixed": s.fixed_tools is not None, "effects": effects_,
                "listing": {"list_op": "list", "operation": "invoke", "name_field": "operation", "input_field": "input",
                            "expect_field": "expect", "answer": "content", "credential": {"resource": s.resource, "field": "cred"}},
                "timed": {"adopt_ms": s.adopt_ms},                 # mcp.md §4.1: the shared adoption setting, none of its own
                "sizes": self.sizes(),                             # tool.md §4.3
                **({"narrowed": list(tools)} if found and tools is not None and via != s.manage else {})}

    # ---- the outside call --------------------------------------------------------------------------------------

    def config(self, s: McpState) -> dict:
        """The Worker's configuration, with the wait this executor committed (``timeout_s``)."""
        return {**runtime.config(), "mcp_timeout_s": s.timeout_s}

    def invoke(self, s: McpState, job: Job) -> dict:
        req = job.req
        try:
            client, own = connect(s.server, self.config(s))
        except credentials.StoreUnavailable:  # before anything was sent: a refusal, not an uncertainty
            return P.refused("store_unavailable")
        try:
            if req["op"] == "list":
                return self.list_tools(s, client, own, req, self.tools_of(s, job.via)[1])
            return self.call_tool(s, client, req)
        except NotSent:                     # nothing reached the server (README §3)
            return P.refused("unavailable")

    def secret(self, s: McpState, reference: Any) -> str | dict:
        """The secret a reference resolves to for this executor's resource, or the refusal (nothing was sent)."""
        try:
            secret = credentials.resolve(reference, s.resource, trusted(s.server, runtime.config()))
        except credentials.StoreUnavailable:
            return P.refused("store_unavailable")
        except oauth.OAuthError:
            return P.refused("bad_credential")
        return P.refused("bad_credential") if secret is None else secret

    def list_tools(self, s: McpState, client: McpClient, own: str | None, req: dict, allowed: list[str] | None) -> dict:
        """``list`` (§4.1): from the place ``cursor`` names, the server's pages in one session, until ``limit`` or the answer's
        room; cut at a tool boundary, with ``next``. Only a narrowed end's tools are shown. It changes nothing outside, so
        an answer that does not come is ``unavailable`` (README §2 rule 4)."""
        secret = own
        if req.get("cred") is not None:
            got = self.secret(s, req["cred"])
            if isinstance(got, dict):
                return got
            secret = got
        start = unwrap(req.get("cursor"))
        if start is None:
            return P.refused("bad_request")
        limit, room = req.get("limit"), self.answer_room(req) - LISTING_ROOM
        pages: list[tuple[Any, list, Any]] = []     # (cursor asked with, tools, next cursor)

        def more(got: list) -> dict | None:
            if got:
                found = page(got[-1])
                if found is None or "error" in got[-1]:
                    return None
                pages.append((pages[-1][2] if pages else start[0], *found))
                if found[1] is None or len(got) >= PAGES or limit is not None and \
                        sum(len(t) for _, t, _ in pages) - start[1] >= limit:
                    return None
                cursor = found[1]
            else:
                cursor = start[0]
            return {"method": "tools/list", "params": {"cursor": cursor} if cursor is not None else {}}
        try:
            got = client.session(s.server, [more([]), *[more] * (PAGES - 1)], secret)
        except Uncertain:
            return P.refused("unavailable")
        for r in got:
            if (why := listed_error(r)) is not None:
                return why
            if page(r) is None:
                return P.refused("unavailable")
        if len(pages) < len(got):           # a client that did not ask again: what it answered is what was seen
            for r in got[len(pages):]:
                pages.append((pages[-1][2] if pages else start[0], *page(r)))     # type: ignore[misc]
        kept: list[dict] = []
        left_out: dict[str, str] = {}
        used, next_ = bounds.size(P.ok({"tools": [], "left_out": {}})), None
        for n, (asked_with, tools, after) in enumerate(pages):
            skip = start[1] if n == 0 else 0
            for i, t in enumerate(tools[skip:], skip):
                if limit is not None and len(kept) >= limit or used > room:
                    next_ = wrap(asked_with, i)
                    break
                e = entry(t)
                if e is None or allowed is not None and e["name"] not in allowed:
                    continue
                if why := held(e):
                    left_out[e["name"][:64]] = why
                    used += len(why) + 72
                    continue
                e["digest"] = digest(e)
                size = bounds.size(e) + 1
                if used + size > room:
                    if kept or left_out:
                        next_ = wrap(asked_with, i)
                        break
                    left_out[e["name"][:64]] = "larger than an answer"
                    continue
                kept.append(e)
                used += size
            if next_ is not None:
                break
            if after is not None and n == len(pages) - 1:
                next_ = wrap(after, 0)
        out = {"tools": kept, **({"left_out": left_out} if left_out else {}), "fingerprint": fingerprint(kept, req.get("cursor"))}
        return P.ok({**out, **({"next": next_} if next_ is not None else {})})

    def call_tool(self, s: McpState, client: McpClient, req: dict) -> dict:
        """``invoke`` (§4.2): with ``expect``, the tool's digest is checked first: against ``fixed_tools`` with nothing sent,
        or in a ``tools/list`` of the same session just before, and ``tools/call`` is sent only if it is unchanged."""
        secret = self.secret(s, req.get("cred"))
        if isinstance(secret, dict):
            return secret
        name, expect = req["operation"], req.get("expect")
        call = {"method": "tools/call", "params": {"name": name, "arguments": req.get("input", {}),
                **({"_meta": {"idempotencyKey": call_id}} if (call_id := effects.current_call_id()) else {})}}
        changed: list[str | None] = []             # the digest the listing showed, if not the one expected
        sending: list[bool] = []            # the call was let go
        if expect is not None and s.fixed_tools is not None:
            if s.fixed_tools.get(name) != expect:
                return P.refused("tool_changed", digest=s.fixed_tools.get(name))
            requests: list = [call]
        elif expect is not None:
            def checked(got: list) -> dict | None:
                """After each page of the listing: the call if the tool is there unchanged, the next page, or nothing."""
                if not got:
                    return {"method": "tools/list", "params": {}}
                last = got[-1]
                found = page(last) if "error" not in last else None
                if found is None:           # it is no listing, or the call has been answered
                    return None
                for t in found[0]:
                    e = entry(t)
                    if e is not None and e["name"] == name:
                        if digest(e) == expect:
                            sending.append(True)
                            return call
                        changed.append(digest(e))
                        return None
                if found[1] is None or len(got) >= PAGES:
                    changed.append(None)
                    return None
                return {"method": "tools/list", "params": {"cursor": found[1]}}
            requests = [checked] * (PAGES + 1)
        else:
            requests = [call]
        try:
            got = client.session(s.server, requests, secret)
        except Uncertain as e:
            if e.method == "tools/list":    # the call was not sent
                return P.refused("unavailable")
            raise
        if expect is not None and s.fixed_tools is None and not sending:     # nothing but the listing was sent
            if changed:
                return P.refused("tool_changed", digest=changed[0])
            return P.refused("unauthorized") if got and listed_error(got[-1]) == P.refused("unauthorized") else P.refused("unavailable")
        if not got:
            raise Unknown("no response")
        r = got[-1]
        if not isinstance(r, dict):
            raise Unknown("no JSON-RPC response")
        if (out := rpc_error(r)) is not None:
            return out
        result = r.get("result")
        if not isinstance(result, dict):
            raise Unknown("a response with neither result nor error")
        shown, omitted = parts(result.get("content"))
        return P.ok({"content": shown, **({"structured": result["structuredContent"]} if result.get("structuredContent") is not None else {}),
                     "error": result.get("isError") is True, **({"omitted": omitted} if omitted else {})})
