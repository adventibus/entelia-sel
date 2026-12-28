"""Workspace (SEL11; docs/spec/executors/workspace.md): scoped access to the files of one storage resource; new scoped
ends only by the service; attachments for executors that reach the storage themselves (attachment.md). The state
names the storage ``driver`` and ``resource`` (``targets``): the executor selects its backend, the Worker connects to
it.

**Ends** (Part I §2, §3). A *scoped* end is in ``scopes`` (``{prefix, mode}``); the *management* end, ``manage``, is
the creator's and touches no file; a *resolver* end is in ``resolvers``; any *other* end (a duplicate made by anyone
else) carries nothing: every call through it is ``refused(no_scope)``.

**Effect class** (Part I §6.1): fixed at creation in ``effect_class``. ``idempotent`` only where the creator states
that no two writers share a path; ``nonrepeatable`` otherwise, and always where conditional changes are offered.

**Control states** (``step``; Part II §5), one responsibility each, its own on the library (``entelia_std.tool``):
``SERVE`` (file, scope, management and settlement calls), ``RECOVER``, ``ADOPT``; ``UPLOAD`` (the multi-part upload
calls); ``ISSUE`` (attachments); ``SWEEP`` (abandoned uploads removed at most every ``sweep_ms`` while one may be
staged, woken by a ``std.wait`` it keeps: timing.md Pattern B); ``CLOSING`` (the accepted ``close`` answered, handing
the unsettled entries over); ``HANDING`` (when that answer said ``more``: the rest kept until handed over or settled); ``ENDED``
(every end given back, then the executor ends). ``stage`` (``open → closing → handing``) says how far ending has gone,
so that serving, one state, runs in every stage. Handlers digest into state only; each state function acts."""

from __future__ import annotations

import enum
import logging
from typing import Any

from entelia import Endpoint
from entelia.standard import HandlerContext, State, TransitionContext, state
from entelia_std import bounds, effects, runtime, timing
from entelia_std import protocol as P
from entelia_std import scope as S
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from entelia_std.tool import ADOPT, ADOPTION, EFFECT_OPS, PAGE, RECOVER, RESOLVERS, RIGHTS, SERVE, Resolver, ToolService, ToolState

from . import attachment, files, parts, targets
from .backend import Conflict, Done, Exists, NotSent, OutOfScope, Rejected, StorageBackend
from .requests import CHANGES, DESCRIPTIONS, FILES, MANAGE, PATHS, SCHEMAS, SCOPED, changes, conditional, decoded, fault, refuse

__all__ = ["Limits", "Scope", "Workspace", "WorkspaceState", "operate"]

log = logging.getLogger("entelia_workspace")

EXCLUDED = ("**/.entelia",)         # what no attachment gives, whatever the creator adds
SWEEP_MS = 3_600_000                # the sweep setting's default: at most one sweep of abandoned uploads per hour (§8)
SWEEPING = "sweep"                  # the duty a Wait of the sweep is for: its ``id`` is ``sweep:<n>``
HANDED = 64                         # unsettled calls in one ``close`` answer, and in one hand-over ``resolver``
SETTLEMENT = frozenset(EFFECT_OPS)  # check_effect, record_resolution, resolver, reconcile, unsettled
READS = frozenset({"stat", "read", "list", "glob", "search", "write_status", "uploads"})
UPLOADS = frozenset({*parts.OPS, "uploads", "cancel_upload"})   # the calls ``UPLOAD`` serves


class EffectClass(str, enum.Enum):
    """The executor's one Formal class (Part I §6.1); ``idempotent`` only with the creator's one-writer statement."""
    NONREPEATABLE = "nonrepeatable"
    IDEMPOTENT = "idempotent"


UPLOAD, ISSUE, SWEEP, CLOSING, HANDING, ENDED = "UPLOAD", "ISSUE", "SWEEP", "CLOSING", "HANDING", "ENDED"   # its own (Part II §5)
STAGES = ["open", "closing", "handing"]     # how far ending has gone: only advances


class Scope(State):
    end: Endpoint  # ours; whoever has the other end may use the storage below ``prefix``
    prefix: str
    mode: str  # "r" or "rw"


class Limits(State):
    """Part I §4.2 ``describe.limits``: fixed at creation, so that every Worker answers one request alike (F1)."""
    read_bytes: int = 1_000_000         # of one read, by bytes or by lines; within the deployment's content bound
    list_page: int = 1000               # names in one ``list`` answer
    glob_limit: int = 1000              # paths in one ``glob`` answer
    search_limit: int = 200             # matches in one ``search`` answer
    search_bytes: int = 16 << 20        # read by one ``search`` page
    max_file_bytes: int = 256 << 20     # of one file written in parts
    upload_bytes: int = 512 << 20       # staged in one scope
    upload_ttl_s: int = 24 * 3600       # an upload with no new part for this long is abandoned


class WorkspaceState(ToolState):
    omit_defaults = (*ToolState.omit_defaults, "step")
    format: int = 8
    step: str = SERVE                   # the control state: SERVE, RECOVER, ADOPT, UPLOAD, ISSUE, SWEEP, CLOSING, HANDING, ENDED
    resource: str = ""                  # the storage's identity, the same for every Worker serving it (targets)
    driver: str = "filesystem"          # which backend: "filesystem", "s3", or a Worker's own (targets)
    effect_class: EffectClass = EffectClass.NONREPEATABLE   # fixed at creation
    conditional: bool = False           # conditional changes offered (``expected_version``, ``edit``): only when nonrepeatable
    limits: Limits = Limits()
    attach_excluded: list[str] = list(EXCLUDED)     # paths no attachment gives; EXCLUDED is given never, listed or not
    manage: Endpoint | None = None      # the management end; cleared when its channel closes
    sweep_ms: int | None = SWEEP_MS     # the sweep setting (README §8b): at most one sweep per sweep_ms; None: off. Fixed at creation
    stage: str = "open"                 # open, closing (a ``close`` accepted), handing (answered with ``more``)
    closer: Job | None = None           # the accepted ``close``, answered when the work before it is done
    scopes: list[Scope] = []
    swept_at: int = 0                   # the Worker clock (s) when abandoned uploads were last swept
    staged: bool = False                # an upload may be staged: set by a ``write_part``, cleared by a sweep that left none


def limited(limits: Limits) -> int:
    """The bytes one read may answer: the committed limit, within the deployment's bound for one answer."""
    return min(limits.read_bytes, bounds.content() - bounds.SMALL)


def operate(store: StorageBackend, resource: str, prefix: str, mode: str, path: str, req: dict, limits: Limits | None = None,
            offers: bool = False, tag: str = "") -> dict:
    """One file operation on a path already checked against the scope ``(prefix, mode)``. ``offers``: conditional
    changes are offered; ``tag``: the call's id, which a conditional change leaves on the file where the backend keeps
    a proof. A failure of the backend is raised as it is (``NotSent``, ``Rejected``, ``Unknown``)."""
    if targets.hidden(path) or req["op"] == "move" and isinstance(req.get("to"), str) and targets.hidden(S.norm(req["to"]) or "/"):
        raise OutOfScope(f"the deployment's own: {path!r}")     # never a user's path, also where no handler checked it
    limits = limits or Limits()
    shown = Limits(**{**limits.to_value(), "read_bytes": limited(limits)})
    op = req["op"]
    if op == "read":
        return files.read(store, resource, prefix, path, req, shown)
    if op == "list":
        return files.list_page(store, resource, prefix, path, req, shown)
    if op == "stat":
        st = store.stat(resource, prefix, path)
        return P.ok(st) if st is not None else P.refused("not_found")
    if op == "glob":
        return files.glob(store, resource, prefix, path, req, shown)
    if op == "search":
        if not getattr(store, "search", False):
            return P.refused("unsupported")
        return files.search(store, resource, prefix, path, req, shown)
    if op == "write_status":
        return parts.operate(store, resource, prefix, path, req, limits)
    if mode != "rw":
        return P.refused("read_only")
    if conditional(req) and not (offers and hasattr(store, "replace_if")):
        return P.refused("unsupported")
    if op in parts.OPS:
        return parts.operate(store, resource, prefix, path, req, limits)
    if op == "delete":
        if "expected_version" not in req:
            return P.ok({"deleted": store.delete(resource, prefix, path)})
        if not getattr(store, "conditional_delete", False):
            return P.refused("unsupported")
        return answered(store.delete_if(resource, prefix, path, req["expected_version"], tag), deleted=True)
    if op == "mkdir":
        if not hasattr(store, "mkdir"):
            return P.refused("unsupported")
        return P.ok({"created": store.mkdir(resource, prefix, path)})
    if op == "move":
        if getattr(store, "move", "none") != "atomic":
            return P.refused("unsupported")
        to = S.norm(req["to"])
        return answered(store.move_if(resource, prefix, path, to, req.get("expected_version"), req.get("to_version"), tag))
    if op == "edit":
        return edit(store, resource, prefix, path, req, shown, tag)
    data = req["text"].encode() if "text" in req else decoded(req.get("data"))
    if data is None:
        return refuse("bad_request", field="data")
    if "expected_version" in req:
        return answered(store.replace_if(resource, prefix, path, req["expected_version"], data, tag))
    if req.get("exclusive") is True:  # immutable: created once, never replaced (a retry is ok)
        return P.ok() if store.create(resource, prefix, path, data) else P.refused("exists")
    version = store.write(resource, prefix, path, data)
    return P.ok({"version": version} if version else {})


def answered(r: Done | Conflict | Exists, **ok: Any) -> dict:
    """A conditional change's answer: ``ok`` exactly when the storage made it; ``version_conflict`` exactly when it said
    that it did not write (workspace.md §6.3)."""
    if isinstance(r, Done):
        return P.ok({**ok} if r.version is None else {**ok, "version": r.version})
    if isinstance(r, Conflict):
        return refuse("version_conflict", version=r.version)
    return P.refused("exists")


def edit(store: StorageBackend, resource: str, prefix: str, path: str, req: dict, limits: Limits, tag: str) -> dict:
    """Every ``old`` matches the file as it was at ``expected_version`` exactly once, no two overlapping; the
    replacements are applied together to that original, then written on that version."""
    try:
        found = files.whole(store, resource, prefix, path, limits.read_bytes)
    except ValueError as e:
        return refuse("too_large", size=e.args[0], most=limits.read_bytes)
    if found is None:
        return P.refused("not_found")
    data, version = found
    if version != req["expected_version"]:
        return refuse("version_conflict", version=version)  # seen to differ before anything was sent
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return P.refused("not_text")
    spans = []
    for i, e in enumerate(req["edits"]):
        at, count, first = text.find(e["old"]), 0, -1
        while at >= 0:
            count, first = count + 1, first if first >= 0 else at
            at = text.find(e["old"], at + 1)
        if count == 0:
            return refuse("no_match", index=i)
        if count > 1:
            return refuse("ambiguous", index=i, count=count)
        spans.append((first, first + len(e["old"]), i))
    spans.sort()
    for (_, end, a), (start, _, b) in zip(spans, spans[1:]):
        if start < end:
            return refuse("overlap", a=min(a, b), b=max(a, b))
    out, at = [], 0
    for start, end, i in spans:
        out += [text[at:start], req["edits"][i]["new"]]
        at = end
    out.append(text[at:])
    return answered(store.replace_if(resource, prefix, path, version, "".join(out).encode(), tag))


class Workspace(ToolService[WorkspaceState]):
    """Scoped file storage (SEL11). Every end the service reads through has a recorded scope or none (fail-closed:
    nothing is done for it). New scoped ends are made only by the service itself (``narrow``, ``derive``)."""

    type = "std.workspace"
    control_field = "step"
    effect = "idempotent"   # the type's least class; each executor's own is ``effect_class`` (``class_of``)
    READS = READS
    LOCAL = frozenset({"narrow", "derive", "attach", "holders", "close"})
    OPS = READS | LOCAL | FILES | MANAGE
    EFFECT_FREE = READS | SCOPED | {"holders", "close"}
    REPEAT_SAFE = READS | SCOPED | {"holders", "close", "mkdir", "cancel_upload", *parts.OPS}
    SUPERSEDABLE = frozenset({"write", "delete", "mkdir"})      # by the same request answered ok (Part I §6.4)
    INIT = ("resource", "driver", "effect_class", "conditional", "limits", "attach_excluded", "manage", "scopes", "sweep_ms")
    HISTORY = (*ToolService.HISTORY, "scopes", "manage", "closer")  # a scope goes with its channel; manage is cleared then
    retain_results = False  # contents stay out of the ledger

    # ---- what the executor is -------------------------------------------------------------------------------

    def check(self, before: WorkspaceState | None, after: WorkspaceState) -> bool:
        """§3's invariants: the creator's fields lawful at creation and constant afterwards; ``stage`` only advances,
        ``ENDED`` is never left."""
        if not super().check(before, after):
            return False
        if before is None:
            ends = [sc.end for sc in after.scopes]
            return isinstance(after.effect_class, EffectClass) \
                and (not after.conditional or after.effect_class is EffectClass.NONREPEATABLE) \
                and len(after.attach_excluded) <= 16 \
                and all(isinstance(p, str) and 0 < len(p) <= 256 for p in after.attach_excluded) \
                and len(set(ends)) == len(ends) and after.manage not in ends \
                and all(S.norm(sc.prefix) == sc.prefix and sc.mode in ("r", "rw") for sc in after.scopes) \
                and all(v > 0 for v in after.limits.to_value().values()) \
                and (after.sweep_ms is None or type(after.sweep_ms) is int and after.sweep_ms > 0)
        constant = ("resource", "driver", "effect_class", "conditional", "limits", "attach_excluded", "sweep_ms")
        return all(getattr(before, f) == getattr(after, f) for f in constant) \
            and after.stage in STAGES and STAGES.index(after.stage) >= STAGES.index(before.stage) \
            and (after.closer is not None) == (after.stage != "open") and (before.step != ENDED or after.step == ENDED) \
            and after.swept_at >= before.swept_at \
            and (after.step != CLOSING or after.stage == "closing") and (after.step != HANDING or after.stage == "handing")

    def class_of(self, s: WorkspaceState) -> str:
        return s.effect_class.value

    def target(self, s: WorkspaceState, job: Job) -> dict:
        scope = self.scope(s, job.via)
        return {"driver": s.driver, "resource": s.resource, "prefix": scope.prefix if scope else None}

    def shown(self, req: dict) -> dict:
        return {k: v for k, v in req.items() if k not in ("text", "data", "edits")}

    def op_schema(self, op: str) -> Any:
        return SCHEMAS.get(op)

    def answer_bytes(self, req: dict) -> int:
        op = req["op"]
        if op in EFFECT_OPS:
            return super().answer_bytes(req)
        if op in ("read", "list", "glob", "search"):
            return bounds.content()
        return bounds.result() if op in ("holders", "uploads", "close", "attach") else bounds.SMALL

    @staticmethod
    def scope(s: WorkspaceState, via: Endpoint) -> Scope | None:
        return next((k for k in s.scopes if k.end == via), None)

    @staticmethod
    def operate(store: StorageBackend, resource: str, prefix: str, mode: str, path: str, req: dict, limits: Limits | None = None,
                offers: bool = False, tag: str = "") -> dict:
        return operate(store, resource, prefix, mode, path, req, limits, offers, tag)

    # ---- handlers (Part II §4) ------------------------------------------------------------------------------

    def asked(self, ctx: HandlerContext[WorkspaceState], job: Job) -> None:
        """H1–H4, H6–H9, H11, H11a: each call is taken into ``work`` or answered later with one refusal."""
        s, op, via = ctx.state, job.req["op"], job.via
        if type(job.key) is int and job.key < s.low.get(via, 0):
            return self.answer_later(ctx, job, P.refused("released"))                              # H8
        kept = self.entry(s, job)
        if kept is not None:                                                                       # H9, H11a
            if s.step == ENDED:
                return self.answer_later(ctx, job, P.refused("conflict") if kept.job != job else kept.out)
            return s.work.append(job)
        if s.step == ENDED:
            return self.answer_later(ctx, job, P.refused("ending"))                                # H11a
        r = s.resolvers.get(via)
        if r is not None:                                                                          # H4
            if why_ := self.beyond(s, r, job.req):
                return self.answer_later(ctx, job, P.refused(why_))
            return s.work.append(job)
        if via == s.manage and s.manage is not None:
            return self.managed(ctx, job)                                                          # H2, H2a
        scope = self.scope(s, via)
        if s.stage != "open" and not (scope is not None and op in SETTLEMENT):
            return self.answer_later(ctx, job, P.refused("ending"))                                # H11
        if scope is None:
            return self.answer_later(ctx, job, P.refused("no_scope"))                              # H3
        if op in MANAGE:
            return self.answer_later(ctx, job, P.refused("not_permitted"))                         # H3
        if op not in SETTLEMENT and op != "describe":
            if f := fault(op, job.req, s.limits):
                return self.answer_later(ctx, job, refuse("bad_request", field=f))
            for f in PATHS.get(op, ("path",)) if op in FILES else ():
                path = S.norm(job.req.get(f, scope.prefix))
                if path is None or not S.within(path, scope.prefix) or targets.hidden(path):
                    return self.answer_later(ctx, job, refuse("out_of_scope", prefix=scope.prefix))
            if changes(job.req) and scope.mode != "rw":
                return self.answer_later(ctx, job, P.refused("read_only"))
        s.work.append(job)                                                                         # H1

    def managed(self, ctx: HandlerContext[WorkspaceState], job: Job) -> None:
        """H2 (management operations while serving) and H2a (``unsettled`` and ``resolver`` over the rest, in
        ``HANDING``)."""
        s, op = ctx.state, job.req["op"]
        if op in ("unsettled", "resolver"):
            if s.stage != "handing":
                return self.answer_later(ctx, job, P.refused("not_permitted"))
            if op == "resolver":
                if why_ := self.unhandable(s, job.req):
                    return self.answer_later(ctx, job, P.refused(why_))
                if len(s.resolvers) >= RESOLVERS:
                    return ctx.defer()      # taken once a resolver has been given back
            return s.work.append(job)
        if s.stage != "open":
            return self.answer_later(ctx, job, P.refused("ending"))
        if op not in MANAGE and op != "describe":
            return self.answer_later(ctx, job, P.refused("not_permitted"))
        if f := fault(op, job.req, s.limits):
            return self.answer_later(ctx, job, refuse("bad_request", field=f))
        s.work.append(job)

    def unhandable(self, s: WorkspaceState, req: dict) -> str | None:
        """Why a hand-over ``resolver`` cannot be made: its calls are 1 to 64 distinct unsettled calls of any end, none
        already handed over; its rights those of the settlement contract."""
        calls, rights = req.get("calls"), req.get("rights")
        if not all(isinstance(x, list) and x and all(isinstance(y, str) for y in x) and len(set(x)) == len(x) for x in (calls, rights)) \
                or len(calls) > HANDED or not {*rights} <= {*RIGHTS.values()}:
            return "bad_request"
        return None if {*calls} <= self.rest(s) else "unknown_call"

    # ---- state functions (Part II §5) -----------------------------------------------------------------------

    def serve_call(self, ctx: TransitionContext[WorkspaceState], job: Job) -> None:
        """An accepted ``close`` sets ``closer`` and ``stage = closing`` in its commit (C2), its entry an intent answered
        at C6; ``SERVE`` goes on serving what is left. Every other call, as the shared Tool's."""
        s = ctx.state
        if job.req["op"] == "close" and self.entry(s, job) is None:
            s.closer, s.stage = job, "closing"
            s.record.append(Kept(job, made=list(runtime.current_commit())))
            return
        super().serve_call(ctx, job)

    def lost_intents(self, s: WorkspaceState) -> list[Kept]:
        """The accepted ``close`` is an intent answered by ``CLOSING``, never one a lost activation left."""
        return [k for k in super().lost_intents(s) if s.closer is None or k.job != s.closer]

    def sweeps(self, s: WorkspaceState) -> bool:
        """Whether abandoned uploads may be left to sweep (§8): the sweep is on, stage ``open``, its backend stages
        parts and one may be staged."""
        facts = targets.facts(s.driver)
        return s.sweep_ms is not None and s.stage == "open" and s.staged and facts is not None and hasattr(facts, "place")

    def sweep_due(self, s: WorkspaceState) -> int | None:
        """The sweep's due (Part II §4, derived): ``swept_at · 1000 + sweep_ms`` while ``sweeps``; else none."""
        return s.swept_at * 1000 + s.sweep_ms if self.sweeps(s) and s.sweep_ms is not None else None

    def sweep_plan(self, ctx: TransitionContext[WorkspaceState], now: int) -> timing.Plan:
        """The sweep's Wait to spawn and those to give back (``wait_plan`` over the sweep's due). Pure."""
        return self.wait_plan(ctx, SWEEPING, [self.sweep_due(ctx.state)], now)

    def sweep_wanted(self, ctx: TransitionContext[WorkspaceState]) -> bool:
        """``SWEEP``'s entry condition (stage ``open`` only): the sweep is due by the Worker clock, or its Wait is to be
        spawned or given back."""
        if ctx.state.stage != "open":
            return False
        now, due = timing.clock(), self.sweep_due(ctx.state)
        return due is not None and now >= due or self.sweep_plan(ctx, now) != timing.NOTHING

    def kind_of(self, job: Job) -> str:
        """Which state serves the call: ``UPLOAD`` the upload calls, ``ISSUE`` an ``attach``, ``SERVE`` every other."""
        op = job.req["op"]
        return UPLOAD if op in UPLOADS else ISSUE if op == "attach" else SERVE

    def next_call(self, s: WorkspaceState, kind: str = SERVE) -> Job | None:
        """The library's order (``LOCAL`` calls first; ``READS`` pass the calls that wait for an unusable ledger), over
        the calls of one state's kind only."""
        mine = [j for j in s.work if self.kind_of(j) == kind]
        if not mine:
            return None
        local = next((j for j in mine if j.req["op"] in self.LOCAL), None)
        if local is not None:
            return local
        read = next((j for j in mine if j.req["op"] in self.READS), None)
        if read is not None and read is not mine[0]:
            try:
                effects.ledger().usable(s.ledger_id, s.ledger_seq)
            except effects.Unusable:
                return read
        return mine[0]

    def keep_waits(self, ctx: TransitionContext[WorkspaceState], duty: str, until: int | None, back: list, earlier, now: int) -> None:
        """Rules B2, B6: the Waits a plan gives back (their ends back; one already back with its ``woke`` is only
        dropped), and the one it spawns, recorded in the same commit."""
        s = ctx.state
        for w in back:
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            self.untrack(s, w)
        if until is not None:
            wid = self.next_wait_id(s, duty)
            self.track(s, wid, ctx.spawn("std.wait", {"until_ms": until, "id": wid}), until, now)
        if earlier is not None:             # B3: the newest tracked Wait moved to an earlier due, no new Wait
            self.retime(ctx, *earlier)

    # ---- its own states on the library (tool.md §II.12 items 1–3): SERVE, RECOVER, ADOPT ------------------------

    def serves(self, ctx: TransitionContext[WorkspaceState], kind: str) -> None:
        """Each accepted call of one kind served once, one commit per call (tool.md §II.3.1)."""
        s = ctx.state
        while (job := self.next_call(s, kind)) is not None:
            if kind == ISSUE and self.entry(s, job) is None:
                attachment.mintable(s.resource)     # a Worker without the minting key: NotHere, nothing committed
            s.work.remove(job)
            if job.req["op"] == "write_part":
                s.staged = True             # the sweep is a timed duty from now on, in the part's commit
            self.serve_call(ctx, job)
            ctx.commit()

    @state(SERVE)
    def serving(self, ctx: TransitionContext[WorkspaceState]):
        """Serve each call of its kind in ``work``: file reads, searches, simple changes, ``narrow``, ``derive``,
        ``describe``, ``holders``, ``close``, settlement; one commit per call.
        Waits for: calls, answers owed, a Wait's ``woke``. Sends: each call's reply; a resolver end with its ``ok``.
        Next: ``RECOVER`` when a lost activation left an intent; what ``select`` names; else rests with no hint."""
        s = ctx.state
        if self.lost_intents(s):            # (a) no activation of SERVE leaves one committed: a lost Worker's
            return ctx.enter(RECOVER)
        self.upkeep(ctx)                    # (b)
        self.keep_what_came(ctx)
        self.serves(ctx, SERVE)             # (c)
        self.upkeep(ctx)                    # (d)
        if (then := self.select(ctx)) is not None:
            return ctx.enter(then)

    def select(self, ctx: TransitionContext[WorkspaceState]) -> str | None:
        """``SERVE`` (d), a pure lookup, in order: an upload call → ``UPLOAD``; an ``attach`` → ``ISSUE``; ``SWEEP``
        under its entry condition; ``CLOSING`` or ``HANDING`` by ``stage``; ``ADOPT`` under its entry condition."""
        s = ctx.state
        kinds = {self.kind_of(j) for j in s.work}
        if UPLOAD in kinds:
            return UPLOAD
        if ISSUE in kinds:
            return ISSUE
        if self.sweep_wanted(ctx):
            return SWEEP
        if s.stage == "closing":
            return CLOSING
        if s.stage == "handing":
            return HANDING
        return ADOPT if self.adopt_wanted(ctx) else None

    @state(RECOVER)
    def recovering(self, ctx: TransitionContext[WorkspaceState]):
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
    def adopting(self, ctx: TransitionContext[WorkspaceState]):
        """Adopt the operator's ledger resolutions for orphans, and keep the Wait for the next look (timing.md
        Pattern B). Waits for: ``adopt_next``. Sends: nothing to a caller; spawns a ``std.wait``, or gives a tracked
        one's end back. Next: ``SERVE``."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        if self.adopt_due(ctx, now):        # an unusable ledger: NotHere, nothing committed; another activation looks
            self.adopt_found(ctx)
            s.adopt_next = now + s.adopt_ms
        self.keep_waits(ctx, ADOPTION, *self.adopt_plan(ctx, now), now)
        ctx.enter(SERVE)

    @state(UPLOAD)
    def uploading(self, ctx: TransitionContext[WorkspaceState]) -> None:
        """Serve the multi-part upload calls (``write_part``, ``write_end``, ``write_status``, ``write_cancel``) and the
        management ``uploads``, ``cancel_upload``, one commit per call as ``SERVE``; a ``write_part``'s commit also sets
        ``staged``. Waits for: an upload call in ``work``. Sends: each call's reply. Next: ``RECOVER`` (a lost
        activation's intent), else ``SERVE``."""
        if self.lost_intents(ctx.state):
            return ctx.enter(RECOVER)
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        self.serves(ctx, UPLOAD)
        ctx.enter(SERVE)

    @state(ISSUE)
    def issuing(self, ctx: TransitionContext[WorkspaceState]) -> None:
        """Issue attachments (attachment.md §4.1), with no storage call: ``nonrepeatable`` an intent (no ledger row),
        then ``DONE`` and the reply; ``idempotent`` one commit. A credential reference is sealed from this Worker's own
        minting key: a Worker without it commits nothing (``NotHere``). Waits for: an ``attach`` in ``work``. Sends:
        each call's reply. Next: ``RECOVER`` (a lost activation's intent: issued again), else ``SERVE``."""
        if self.lost_intents(ctx.state):
            return ctx.enter(RECOVER)
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        self.serves(ctx, ISSUE)
        ctx.enter(SERVE)

    @state(SWEEP)
    def sweeping(self, ctx: TransitionContext[WorkspaceState]) -> None:
        """§8: when due by the Worker clock (a wake is never proof), remove the uploads with no new part for
        ``upload_ttl_s``; then keep the Wait for the next due (timing.md Pattern B). Waits for: ``swept_at · 1000 +
        sweep_ms`` while an upload may be staged. Sends: no call, no reply; storage ``tree`` and ``remove``; spawns a
        ``std.wait`` (``sweep:<n>``) or gives a tracked one's end back. Next: ``SERVE``. A failure stops the sweep and
        ``swept_at`` is committed all the same; a sweep that leaves nothing staged clears ``staged``, and its due with
        it; a Worker that cannot reach the storage leaves it to another (C5s)."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        due = self.sweep_due(s)
        if due is not None and now >= due:
            store = targets.resolve(s.driver, s.resource, runtime.config())     # NotHere: another Worker sweeps
            try:
                if n := parts.sweep(store, s.resource, s.limits.upload_ttl_s):
                    log.info("%d abandoned uploads removed from %s", n, s.resource)
                s.staged = bool(parts.staged(store, s.resource))
            except Exception as e:  # noqa: BLE001 — NotSent, Unknown or another failure: the next sweep, at its due
                log.warning("uploads of %s not swept: %s", s.resource, type(e).__name__)
            s.swept_at = max(s.swept_at, now // 1000)
        self.keep_waits(ctx, SWEEPING, *self.sweep_plan(ctx, now), now)
        ctx.enter(SERVE)                                                # C5s

    def left_to_serve(self, s: WorkspaceState) -> bool:
        """Guard (0) of the ending states: something read is still ``SERVE``'s."""
        return bool(s.work or s.answers or self.lost_intents(s))

    @state(CLOSING)
    def closing(self, ctx: TransitionContext[WorkspaceState]) -> None:
        """§5.2: answer ``close``, handing the unsettled entries over in its one answer. Waits for: nothing owed.
        Sends: the resolvers and the ``close`` reply. Next: ``SERVE`` (0), ``HANDING`` or ``ENDED`` (C6)."""
        s = ctx.state
        if self.left_to_serve(s):                                                # (0)
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        self.keep_what_came(ctx)
        if self.answer_closer(ctx):                                     # C6
            s.stage = "handing"
            return ctx.enter(HANDING)
        ctx.enter(ENDED)

    @state(HANDING)
    def handing(self, ctx: TransitionContext[WorkspaceState]) -> None:
        """§5.2a: keep the rest of the unsettled entries until each is settled or handed over; then end. Waits for:
        settlement calls, H2a, the operator, a Wait's ``woke``. Sends: nothing of its own. Next: ``SERVE``, ``ADOPT``,
        ``ENDED``, or rests with no hint (the orphan lookup is ``ADOPT``'s, woken by the Wait it keeps)."""
        s = ctx.state
        if self.left_to_serve(s):                                                # (0)
            return ctx.enter(SERVE)
        self.upkeep(ctx)
        if not self.rest(s):                                            # (a) C9
            return ctx.enter(ENDED)
        if self.adopt_wanted(ctx):                                      # (b) ADOPT's entry condition
            return ctx.enter(ADOPT)

    @state(ENDED)
    def ended(self, ctx: TransitionContext[WorkspaceState]) -> None:
        """§5.3: answer what is owed and give every end back (C8); an activation that finds no end left ends the
        executor, its first and only commit (the SDK's ``terminate`` is never after another commit)."""
        if not ctx.view.endpoints:                                      # (c)
            return ctx.terminate()
        had = bool(ctx.state.answers or ctx.state.waits)
        ctx.state.waits = []                # every tracked Wait's end is given back below, which cancels it
        self.send_answers(ctx)                                          # (a)
        for e in list(ctx.view.endpoints):                              # (b)
            if not ctx.owns(e):             # closed with its other end just before
                continue
            if ctx.view.unread(e) or ctx.owns(e.dual) and ctx.view.unread(e.dual):
                continue                    # a call waits on it: given back once it is read and answered
            if ctx.owns(e.dual):
                if e.sign == "+":
                    ctx.close(e)
            else:
                ctx.transfer(e, via=e)
            had = True
        if had:
            ctx.commit()                                                # C8; the next activation ends it

    def reachable(self, s: WorkspaceState, job: Job) -> None:
        """Before any intent: a Worker that cannot reach the storage records nothing (``NotHere``)."""
        targets.resolve(s.driver, s.resource, runtime.config())

    def unfit(self, s: WorkspaceState, job: Job) -> str | None:
        """A refusal decided before any intent: an operation this Workspace or its backend does not offer."""
        req, facts = job.req, targets.facts(s.driver)
        if conditional(req) and not (s.conditional and (facts is None or hasattr(facts, "replace_if"))):
            return "unsupported"
        if facts is None:
            return None
        op = req["op"]
        if op == "delete" and "expected_version" in req and not facts.conditional_delete \
                or op == "move" and facts.move != "atomic" or op == "mkdir" and not hasattr(facts, "mkdir") \
                or op == "search" and not facts.search:
            return "unsupported"
        return None

    # ---- the storage ----------------------------------------------------------------------------------------

    def invoke(self, s: WorkspaceState, job: Job) -> dict:
        req, op = job.req, job.req["op"]
        store: StorageBackend = targets.resolve(s.driver, s.resource, runtime.config())  # Unresolvable: no answer
        try:
            if op in ("uploads", "cancel_upload"):
                return self.uploads(s, store, req)
            scope = self.scope(s, job.via)
            if scope is None:
                return P.refused("no_scope")
            path = S.norm(req.get("from" if op == "move" else "path", scope.prefix))
            kept = self.entry(s, job)
            return operate(store, s.resource, scope.prefix, scope.mode, path, req, s.limits, s.conditional,
                           kept.call_id or "" if kept else "")
        except OutOfScope:
            scope = self.scope(s, job.via)
            return refuse("out_of_scope", prefix=scope.prefix if scope else None)
        except (NotSent, Rejected):
            raise                           # nothing done: the shared Tool answers it
        except Exception:
            if op in READS:                 # a read that cannot be done changed nothing (README §2, rule 4)
                log.warning("%s: a read failed", self.type, exc_info=True)
                return P.refused("unavailable")
            raise                           # a change that may have landed: ``uncertain``

    def uploads(self, s: WorkspaceState, store: StorageBackend, req: dict) -> dict:
        """``uploads`` and ``cancel_upload``, through the management end: staged parts only, never a caller's file."""
        if not hasattr(store, "place"):
            return P.refused("unsupported")
        if req["op"] == "cancel_upload":
            return P.ok({"cancelled": parts.cancel(store, s.resource, req["id"])})
        scoped = {parts.scope_dir(sc.prefix).rpartition("/")[2]: sc.prefix for sc in s.scopes}
        limit, after = req.get("limit", PAGE), req.get("cursor", "")
        found = sorted((i, n, age) for i, (n, age) in parts.staged(store, s.resource).items() if i > after)
        page = found[:limit]
        out: dict = {"uploads": [{"id": i, "prefix": scoped.get(i.split("/")[0]), "bytes": n, "age_s": int(age)}
                                 for i, n, age in page]}
        if len(found) > limit:
            out["next"] = page[-1][0]
        return P.ok(out)

    # ---- what changes only the Workspace's own state -------------------------------------------------------

    def local(self, ctx: TransitionContext[WorkspaceState], job: Job) -> dict:
        s, req, op = ctx.state, job.req, job.req["op"]
        if op == "holders":
            return self.holders(s, req)
        by = self.scope(s, job.via)
        if by is None or not self.there(ctx, job.via):
            return P.refused("no_scope")
        prefix, mode = by.prefix, by.mode
        if op == "narrow":
            asked, mode = S.norm(req.get("prefix")), req.get("mode", by.mode)
            if asked is None or not S.within(asked, by.prefix) or mode not in ("r", "rw") or (mode == "rw" and by.mode != "rw"):
                return P.refused("beyond_scope")
            prefix = asked
        mine = ctx.duplicate(job.via)
        s.scopes.append(Scope(mine, prefix, mode))
        return P.ok({"ep": P.ref(mine.dual)})

    def issue(self, ctx: TransitionContext[WorkspaceState], job: Job) -> dict:
        """``attach`` (``ISSUE``'s work): answered from the committed state alone (attachment.md, the issuer)."""
        by = self.scope(ctx.state, job.via)
        if by is None or not self.there(ctx, job.via):
            return P.refused("no_scope")
        return attachment.issue(ctx.state, by.prefix, by.mode, job.req)

    @staticmethod
    def holders(s: WorkspaceState, req: dict) -> dict:
        """The scopes held, grouped by ``(prefix, mode)`` in that order, after ``cursor``; no end is named."""
        groups: dict[tuple[str, str], int] = {}
        for sc in s.scopes:
            groups[sc.prefix, sc.mode] = groups.get((sc.prefix, sc.mode), 0) + 1
        after = files.uncursor(req["cursor"]) if "cursor" in req else None
        found = [g for g in sorted(groups) if after is None or list(g) > after]
        limit = req.get("limit", PAGE)
        page = found[:limit]
        out: dict = {"scopes": [{"prefix": p, "mode": m, "count": groups[p, m]} for p, m in page]}
        if len(found) > limit:
            out["next"] = files.cursor(*page[-1])
        return P.ok(out)

    def act_local(self, ctx: TransitionContext[WorkspaceState], job: Job) -> dict:
        """``describe`` with this executor's own parts; the settlement operations of a hand-over resolver, whose calls
        are of any end (each asked of the ledger as of its own end); the management end's ``unsettled`` and
        ``resolver`` over the rest (§5.2a)."""
        s, op = ctx.state, job.req["op"]
        r = s.resolvers.get(job.via)
        handed = r is not None and s.manage is not None and r.of == s.manage
        if op == "describe":
            return P.ok(self.described_here(s, job.via))
        if op == "attach":
            return self.issue(ctx, job)
        if op == "unsettled" and (handed or job.via == s.manage):
            return self.list_rest(s, r if handed else None, job.req)
        if op == "resolver" and job.via == s.manage:
            return self.hand_over(ctx, job.req["calls"], job.req["rights"])
        if handed and op in RIGHTS:
            k = next((k for k in s.record if k.call_id == job.req.get("call_id")), None)
            if k is None:
                return P.refused("unknown_call")
            with effects.reported():
                out, kept = effects.serve(self, s, Job(k.job.via, job.key, job.req))
            if kept is not None:
                self.adopt(s, job.req["call_id"], kept)
            return out
        return super().act_local(ctx, job)

    def described_here(self, s: WorkspaceState, via: Endpoint) -> dict:
        """Part I §4.2 ``describe``: the end's scope, the effects and revisions, the abilities, the limits, and the
        file operations this end may use as tool entries (data only)."""
        scope, facts = self.scope(s, via), targets.facts(s.driver)
        kind, connections, _ = attachment.offered(s.driver)
        can = (lambda name: facts is not None and bool(getattr(facts, name, False)))
        place = facts is not None and hasattr(facts, "place")
        abilities = {
            "versions": facts is not None, "versions_return": True if facts is None else bool(facts.versions_return),
            "conditional": s.conditional and (facts is None or hasattr(facts, "replace_if")),
            "proof": s.conditional and can("proof"), "mkdir": facts is not None and hasattr(facts, "mkdir"),
            "move": "atomic" if facts is not None and facts.move == "atomic" else "none",
            "parts": {"part_bytes": parts.part_most(), "max_bytes": s.limits.max_file_bytes} if place else None,
            "search": can("search"), "attachment": {"kinds": [kind], "connections": list(connections)}}
        offered = ["read", "list", "glob", *(["search"] if abilities["search"] else [])]
        if scope is not None and scope.mode == "rw":
            offered += ["write", *(["edit"] if abilities["conditional"] else []), "delete"]
        tools = [{"name": op, "description": DESCRIPTIONS[op], "operation": op, "input_schema": SCHEMAS[op], "answer": "result",
                  "paths": list(PATHS.get(op, ("path",))), "files": "changes" if op in CHANGES else "none",
                  "revision": self.revision(s, op)} for op in offered] if scope is not None else []
        shared = self.described(s)
        return {"scope": {"prefix": scope.prefix, "mode": scope.mode} if scope else None, **shared,
                "timed": {**shared["timed"], "sweep_ms": s.sweep_ms}, "abilities": abilities, "limits": {**s.limits.to_value(), "read_bytes": limited(s.limits)},
                "offer": {"tools": tools}}

    # ---- what happened to a call ----------------------------------------------------------------------------

    def reconcile(self, s: WorkspaceState, call_id: str, row: dict) -> str:
        """``happened`` where the file carries the call's tag (a conditional change, a backend with ``proof``);
        else ``unknown`` (a call never begun closes on ``never_started``). A read is ``unknown``
        here: it closes on ``no_effect``. Asked again, the same; nothing is written."""
        k = next((k for k in s.record if k.call_id == call_id), None)
        if k is None or k.job.req["op"] in READS or not conditional(k.job.req):
            return "unknown"
        scope = self.scope(s, k.job.via) or Scope(k.job.via, row["identity"]["target"].get("prefix") or "/", "r")
        store = targets.resolve(s.driver, s.resource, runtime.config())
        if not hasattr(store, "tag_of"):
            return "unknown"
        path = S.norm(k.job.req.get("to" if k.job.req["op"] == "move" else "path"))
        return "happened" if path and store.tag_of(s.resource, scope.prefix, path) == call_id else "unknown"

    def achieved(self, s: WorkspaceState, wanted: dict, req: dict, result: Any) -> bool:
        """Part I §6.4: the later call is the same plain or exclusive ``write``, ``delete`` or ``mkdir``, answered ok."""
        return wanted == req and not conditional(req) and isinstance(result, dict)

    # ---- the hand-over (§5.2, §5.2a) --------------------------------------------------------------------------

    def handed(self, s: WorkspaceState) -> set[str]:
        """The calls already handed over to the management end's holder."""
        return {c for r in s.resolvers.values() if s.manage is not None and r.by == s.manage for c in r.calls}

    def rest(self, s: WorkspaceState) -> set[str]:
        """The unsettled calls of every end not yet handed over."""
        handed = self.handed(s)
        return {k.call_id for k in s.record if k.st is St.UNCERTAIN and k.call_id and k.call_id not in handed}

    def answer_closer(self, ctx: TransitionContext[WorkspaceState]) -> bool:
        """C6: the ``close`` answer, with the oldest unsettled entries that fit and one resolver for them, sent to the
        management end's holder; whether some were left out (``more``)."""
        s = ctx.state
        closer = s.closer
        assert closer is not None           # set iff the stage is not open
        rest, room = self.rest(s), bounds.result() - 2 * bounds.SMALL
        unknown, calls = [], []
        for k in s.record:
            if k.call_id in rest and len(calls) < HANDED:
                what = {"call_id": k.call_id, "what": {"tool": self.type, "op": k.job.req["op"],
                                                       "request": {f: k.job.req[f] for f in ("path", "from", "to") if f in k.job.req}}}
                room -= bounds.size(what)
                if room < 0:
                    break
                unknown.append(what)
                calls.append(k.call_id)
        if not (s.manage is not None and self.there(ctx, s.manage)):
            unknown, calls = [], []         # nobody to hand them to: they stay, and the Workspace with them
        more = len(calls) < len(rest)
        out: dict = {"unknown": unknown, "resolvers": []}
        if calls:
            assert s.manage is not None     # there, above
            mine = ctx.duplicate(s.manage)
            s.resolvers[mine] = Resolver(s.manage, s.manage, calls, ["check", "settle"])
            out["resolvers"] = [{"ep": P.ref(mine.dual), "calls": calls}]
        if more:
            out["more"] = True
        k = self.entry(s, closer)
        assert k is not None and k.st is St.INTENT  # recorded at C2
        self.settle(ctx, k, P.ok(out))
        return more

    def hand_over(self, ctx: TransitionContext[WorkspaceState], calls: list[str], rights: list[str]) -> dict:
        """H2a's ``resolver``: one resolver for up to 64 calls of the rest, of any ends, to the management end's holder."""
        s = ctx.state
        if why_ := self.unhandable(s, {"calls": calls, "rights": rights}):
            return P.refused(why_)
        if len(s.resolvers) >= RESOLVERS:
            return P.refused("too_many_resolvers")
        assert s.manage is not None         # asked through it
        mine = ctx.duplicate(s.manage)
        s.resolvers[mine] = Resolver(s.manage, s.manage, calls, rights)
        return P.ok({"ep": P.ref(mine.dual)})

    def list_rest(self, s: WorkspaceState, r: Resolver | None, req: dict) -> dict:
        """``unsettled`` through the management end in ``HANDING`` (the rest, of every end) or through a hand-over
        resolver (the calls it names), oldest first by their reservation, paged as the shared ``unsettled``."""
        from entelia_std.tool import is_page
        if not is_page(req):
            return P.refused("bad_request")
        wanted = set(r.calls) if r is not None else self.rest(s)
        limit, after = req.get("limit", PAGE), int(req.get("cursor") or 0)
        held = effects.ledger()
        with effects.reported():
            held.usable(s.ledger_id, s.ledger_seq, fenced=False)
            found = []
            for k in s.record:
                if k.st is not St.DONE and k.call_id in wanted:
                    row = held.row(k.call_id)
                    if row is not None and row["seq"] > after:
                        found.append((row["seq"], row["reserved_at"], k))
        found.sort(key=lambda x: x[0])
        page = found[:limit]
        out: dict = {"calls": [{"call_id": k.call_id, "key": k.job.key, "op": k.job.req["op"], "since": at} for _, at, k in page]}
        if len(found) > limit:
            out["next"] = str(page[-1][0])
        return P.ok(out)

    # ---- channels -------------------------------------------------------------------------------------------

    def needs(self, s: WorkspaceState) -> set:
        return super().needs(s) | ({s.closer.via} if self.closing_open(s) else set())

    def closing_open(self, s: WorkspaceState) -> bool:
        """The accepted ``close`` is not answered yet."""
        k = s.closer and self.entry(s, s.closer)
        return s.closer is not None and (k is None or k.st is St.INTENT)

    def closed(self, s: WorkspaceState, ends: set) -> None:
        super().closed(s, ends)
        s.scopes = [k for k in s.scopes if k.end not in ends]
        if s.manage in ends and s.stage == "open":
            s.manage = None                 # after ``close`` it stays: the mark of the resolvers handed over (§5.2a (e))
