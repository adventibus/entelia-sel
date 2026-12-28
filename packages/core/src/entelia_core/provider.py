"""The configured provider (SEL6; Core C4.1 with the E3 environment clause): it makes executors for others.

**``prov(type, def?)``**, through any end, is allowed if ``type`` has a policy here and is not withdrawn (both
committed state, so every Worker judges alike: registry.md and provider.md D2), and ``def`` sets only fields the
policy's ``overrides`` allow and the type declares public, each valid under both schemas, with no end in it
(``entelia_core.policy``; a ``def`` problem is ``bad_def: <field>``). The type's descriptor is read here: a Worker
without it raises ``NotHere`` before anything is committed, and another serves the request. One commit spawns the
child in the policy's template with those fields, hands the requester a new end ``g`` toward it, and records the
answer. The template, never the caller, names the child's initial ends:

- ``{"$ref": "self"}``: the child's end of its channel to this provider;
- ``{"$ref": "grant:<name>"}``: the child's end of a new channel to the grant ``name``;
- ``{"$ref": "handover"}``: the dual of ``g``.

A child whose type takes a management end (``manage``: a Model, an MCP executor, a Configurator) and whose template
names none gets ``self``. The other end, the management end ``m``, goes to the caller with ``g`` only when the type's
policy grants it (``manage: true``); otherwise this provider keeps it (model.md §2-3: ending a Model is its creator's
business), so ``g`` stays an ordinary calling end and no requester can stop what others share. The provider keeps a
child's spawn end only then, or when the template names ``self``; every other spawn end goes to the child at once
(provider.md II.9 change 1). A child that takes an environment starts waiting for it on the handover end (E3), and
accepts the registry its requester delivers there (C6.1). ``describe`` (any end) lists, paged, what can be made now
and what a caller may set.

**Repeats.** Every ``prov`` served is recorded by ``(end, key)`` until the key is released: the same request
again gets the recorded answer, with no second child; another request under that key, ``conflict``.

**Withdrawal** (proposals/package-switch.md C3). The withdrawn types are a policy with a version, changed only
through the administrative end ``admin`` (through any other, ``not_permitted``):

- ``withdraw {types, version}`` and ``allow {types, version}`` apply only as the next version. An older or equal
  one is acknowledged unchanged (a repeat); a later one is refused ``version_gap``; one more than 32 versions
  ahead of a provider below is refused ``lagging_below {ids}`` before anything is applied;
- ``policy``: the version, the withdrawn types, and the providers below, paged by their ids.

It is committed state, never a file: a restore brings the end and the policy back together. A ``prov`` is
judged by it when it is read, and again when it is served.

**Providers below** (D3). A ``prov`` of a ``std.provider`` makes one that inherits this policy, with an
administrative end whose dual this one keeps (``below``), and an id that is never reused. Each later change is
passed on in version order, one at a time. A change is answered once every provider below has answered it or is
being detached: ``ok {version, withdrawn, complete, not_applied?, more?}``, never ``refused`` once applied here.
``complete`` counts only providers below that applied it wholly; one that refused, is silent or is detaching keeps
it ``false``, and ``not_applied`` names each by its path of ids. A refusing provider below is sent nothing more
until ``retry {version}`` or the next change; ``detach {id}`` sends it ``Stop`` (which is not revocation: it is
``detaching`` until its end has come back, and then cut off).

**A silent provider below** (provider.md §4.5, timing.md Pattern B). Each call below gets ``due_ms`` (now +
``below_wait_ms``) in the commit that sends it; ``WAKE`` keeps a ``std.wait`` for the earliest. A provider below whose
call is still out at its ``due_ms`` is silent: ``ANSWER`` reports it ``"silent"`` in ``not_applied``, and ``DETACH``
detaches it only when the operator chose ``on_silence: "detach"``. A late answer is still read and clears it.

**Ending.** The ``Stop`` notice through the parent or the admin end, or either of them given back, ends a provider
once no change is passing; from any other end it is read and means nothing."""

from __future__ import annotations

import enum
from typing import Any

from entelia import packages
from entelia.initialization import InitError
from entelia.raw import Alloc, Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state
from entelia_std import bounds, timing
from entelia_std import protocol as P
from entelia_std.keyed import Answer, Job, Service, ServiceState
from entelia_std.runtime import NotHere
from entelia_std.timing import WaitRec

from entelia_core import policy
from entelia_core import requests as Q

POLICY_OPS = frozenset({"withdraw", "allow", "policy", "retry", "detach"})
CHANGES = frozenset({"withdraw", "allow", "retry"})             # answered once the tree below has answered
AHEAD, PASSING, NOT_APPLIED, PATH = 32, 32, 64, 16              # policy defaults (README §8a; provider.md §9)
BELOW_WAIT_MS, MAX_WAITS = 600_000, 2                           # the timed setting's default; tracked Waits (timing.md B5)
SILENCE = ("report", "detach")                                  # what a provider below's silence does (provider.md §4.5)
REVISIONS = {op: "1" for op in ("prov", "describe", "withdraw", "allow", "policy", "retry", "detach")}

SCHEMAS: dict[str, tuple[dict, dict]] = {                       # each request's fields: required, optional (P5)
    "prov": ({"type": Q.text}, {"def": Q.mapping}),
    "describe": ({}, Q.PAGE),
    "withdraw": ({"types": Q.texts(), "version": Q.integer(1)}, {}),
    "allow": ({"types": Q.texts(), "version": Q.integer(1)}, {}),
    "retry": ({"version": Q.integer(1)}, {}),
    "detach": ({"id": Q.integer(0)}, {}),
    "policy": ({}, Q.PAGE),
}


class Phase(enum.Enum):                     # the control state (provider.md II.5): one responsibility each
    SERVE = "serve"                         # make each allowed child
    DETACH = "detach"                       # Stop to each Provider below the admin detached, with its answer
    PASS_ON = "pass_on"                     # send each Provider below the change or retry it lacks, all together
    WAKE = "wake"                           # keep the Waits: one for the earliest due, the others given back
    ANSWER = "answer"                       # answer the changes the tree below has settled
    ENDING = "ending"                       # give every end back
    ENDED = "ended"


class Change(State):                        # of the withdrawal policy
    version: int
    op: str
    types: list[str]


class Passing(State):                       # a change (or a retry) taken here, answered once the tree below has answered
    job: Job
    version: int


class Below(State):                         # a provider made here, and still held (D3)
    id: int                                 # from ``next_id``: never reused
    version: int                            # the highest version it applied, as it answered
    refused: dict | None = None             # {version, reason}: it refused a change; sent nothing more until retry or the next change
    partial: dict | None = None             # {version, not_applied, more}: its answer was not complete
    retry_due: int = 0                      # a retry to send it, of this version (0: none)
    detaching: str | None = None            # None, "due" (Stop to send) or "sent"
    detach_job: Job | None = None           # the detach request, answered in the commit that sends Stop
    due_ms: int | None = None               # when the wait for its call below runs out: set by PASS_ON, cleared by its answer


class ProviderState(ServiceState):
    omit_defaults = (*ServiceState.omit_defaults, "provs", "passing", "record", "changes", "below", "next_id", "waits",
                     "wait_seq", "last_spawn_ms", "max_waits")
    format: int = 6
    phase: Phase = Phase.SERVE
    stopping: bool = False
    grants: dict[str, Endpoint] = {}
    policies: dict = {}                     # type -> {"init": template, "overrides": {field: schema}, "all"?: schema, "manage"?: bool}
    parent: Endpoint | None = None          # the end ``Stop`` is accepted from besides ``admin``
    admin: Endpoint | None = None           # the administrative end
    withdrawn: list[str] = []
    policy_version: int = 0
    changes: list[Change] = []              # the changes some provider below, not detaching, still lacks (at most AHEAD)
    below: dict[Endpoint, Below] = {}       # the providers made here, by the end this one holds toward each
    next_id: int = 0
    provs: list[Job] = []                   # allowed, and not made yet
    passing: list[Passing] = []             # at most PASSING; not among the requests waiting (keyed's 32)
    record: list[Answer] = []               # the provs served, until their key is released
    below_wait_ms: int | None = BELOW_WAIT_MS   # how long a provider below may leave a change unanswered (README §8b); None: off
    on_silence: str = "report"              # what its silence does: "report" it, or "detach" it too
    waits: list[WaitRec] = []               # the tracked Waits (timing.md §III.1)
    wait_seq: int = 0                       # the last Wait's id
    last_spawn_ms: int = 0                  # when the last Wait was spawned (rule B3)
    max_waits: int = MAX_WAITS              # the bound of tracked Waits (rule B5)


def info_of(type_: str) -> dict | None:
    """What a creator needs of a type known here: ``{"params": {field: schema}, "public": {…}, "env": bool}``. From its
    descriptor, without its code when it has one. ``None``: no descriptor here."""
    try:
        d = packages.descriptor(type_)
        if d is None:
            program = packages.program(type_)
            if issubclass(program, Service):
                d = program.descriptor()
            elif issubclass(program, StandardExecutor):
                d = {"params": program.State.field_schemas()}
            else:
                return None  # a raw program without a descriptor: nothing says what a creator gives it
    except (InitError, packages.PackageError):
        return None
    assert d is not None  # Service.descriptor always gives one (typed dict | None in entelia_std)
    return {"params": d["params"], "public": d.get("public", {}), "env": "env" in d["params"]}


def next_channel(e: Endpoint, after: int) -> Endpoint:
    """The end like ``e`` of the channel made ``after`` steps after ``e``'s, in the same commit: a child's
    initial state names the channels made right after it (K3.2 names them by their place)."""
    assert isinstance(e.chan, Alloc)
    return Endpoint(Alloc(e.chan.x, e.chan.n, e.chan.i + after), e.sign)


def reason(out: dict) -> str:
    """A refusal's reason, as text."""
    r = out.get("refused") if isinstance(out, dict) else None
    return r if isinstance(r, str) else r.get("why", "refused") if isinstance(r, dict) and isinstance(r.get("why"), str) \
        else P.outcome(out) if P.is_answer(out) else "malformed"


def cut_entries(entries: Any) -> tuple[list[dict], bool]:
    """A ``not_applied`` list from below, within the bounds kept here (64 entries, paths of 16 ids)."""
    if not isinstance(entries, list):
        return [], False
    out, more = [], False
    for x in entries:
        if not isinstance(x, dict) or not isinstance(x.get("path"), list) or not all(type(i) is int for i in x["path"]):
            continue
        if len(out) == NOT_APPLIED:
            return out, True
        more |= len(x["path"]) > PATH
        out.append({"path": x["path"][:PATH], "version": x["version"] if type(x.get("version")) is int else 0,
                    "reason": x["reason"][:256] if isinstance(x.get("reason"), str) else "refused"})
    return out, more


def trim(s) -> None:
    """``changes``: only the versions some provider below, not detaching, still lacks (a detaching one is sent nothing
    more, and a new one starts from the current ``withdrawn``)."""
    lowest = min((b.version for b in s.below.values() if b.detaching is None), default=s.policy_version)
    s.changes = [c for c in s.changes if c.version > lowest]


class ConfiguredProvider(Service[ProviderState], StandardExecutor[ProviderState]):
    type = "std.provider"
    control_field = "phase"
    OPS = frozenset({"prov", "describe"} | POLICY_OPS)
    INIT = ("grants", "policies", "parent", "admin", "withdrawn", "policy_version", "below_wait_ms", "on_silence")
    PARAM_SCHEMAS = {"below_wait_ms": {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]},
                     "on_silence": {"enum": list(SILENCE)}}
    HISTORY = ("links", "record", "below")

    def waiting(self, s):
        return [*s.answers, *s.provs]       # the changes passing have a bound of their own (P11)

    def room(self, req):                    # an end, or a version and the withdrawn names, or a page
        return bounds.SMALL + bounds.result() if req["op"] in ("describe", "policy") else 8 * bounds.SMALL

    def needs(self, s):
        return super().needs(s) | {j.via for j in self.waiting(s) if isinstance(j, Job)} | {p.job.via for p in s.passing} \
            | {b.detach_job.via for b in s.below.values() if b.detach_job} | {*s.grants.values(), s.parent, s.admin} \
            | {w.ep for w in s.waits}

    def check(self, before, after):
        lowest = min((b.version for b in after.below.values() if b.detaching is None), default=after.policy_version)
        return super().check(before, after) and len(after.passing) <= PASSING and len(after.changes) <= AHEAD \
            and [c.version for c in after.changes] == list(range(lowest + 1, after.policy_version + 1)) \
            and (before is None or after.calls.keys() <= before.calls.keys() or before.phase is Phase.PASS_ON) \
            and (before is None or after.phase not in (Phase.ENDING, Phase.ENDED) or after.stopping) \
            and (after.below_wait_ms is None or type(after.below_wait_ms) is int and after.below_wait_ms > 0) \
            and after.on_silence in SILENCE and len(after.waits) <= after.max_waits \
            and (before is None or (before.below_wait_ms, before.on_silence, before.max_waits)
                 == (after.below_wait_ms, after.on_silence, after.max_waits)) \
            and (before is None or len(after.waits) <= len(before.waits) or before.phase is Phase.WAKE)
        # a call below is started only by PASS_ON and a Wait spawned only by WAKE; ENDING and ENDED only once stopping;
        # the timed setting fixed at creation

    # ---- what arrives -------------------------------------------------------------------------
    def asked(self, ctx: HandlerContext[ProviderState], job):
        s, op = ctx.state, job.req["op"]
        if op in POLICY_OPS and (s.admin is None or ctx.via != s.admin):
            return self.answer_later(ctx, job, P.refused("not_permitted"))
        if not Q.well_formed(job.req, *SCHEMAS[op]):
            return self.answer_later(ctx, job, P.refused("bad_request"))
        if op == "prov":
            before = next((a for a in s.record if (a.job.via, a.job.key) == (job.via, job.key)), None)
            if before is not None:          # no second child
                return self.answer_later(ctx, job, before.out if before.job == job else P.refused("conflict"))
            why = self.refusal(s, job.req, here=False)
            return self.answer_later(ctx, job, P.refused(why)) if why is not None else s.provs.append(job)
        if op == "describe":
            return self.answer_later(ctx, job, self.describe(s, job.req))
        if op == "policy":
            return self.answer_later(ctx, job, self.policy_page(s, job.req, timing.clock()))
        if op == "detach":
            return self.detach(ctx, job)
        if len(s.passing) >= PASSING:       # until one is answered: once the tree below has answered it (P11)
            return ctx.defer()
        if op == "retry":
            return self.retry(ctx, job)
        self.change_policy(ctx, job)

    def refusal(self, s, req, here: bool = True) -> str | None:
        """Why ``prov`` is refused (``None``: allowed), judged by committed state. Its ``def`` is checked against the
        type's descriptor: ``here`` (serving), a Worker without it raises ``NotHere``; when read, it waits for that."""
        type_ = req["type"]
        allowed = s.policies.get(type_)
        if allowed is None:
            return "not_allowed"
        if type_ in s.withdrawn:
            return "withdrawn"
        info = info_of(type_)
        if info is None:
            if here:
                raise NotHere(f"no descriptor of {type_} here")
            return None
        return policy.refusal(req.get("def", {}), allowed, info["public"])

    def describe(self, s, req) -> dict:
        """One page of what can be made now and what a caller may set, in type order (P1)."""
        after = ""
        if "cursor" in req:
            version, _, after = req["cursor"].partition(":")
            if not version.isdigit():
                return P.refused("bad_request")
            if int(version) != s.policy_version:
                return P.refused("cursor_stale")
        found = [(t, {"overrides": (p.get("overrides") or {}) if isinstance(p, dict) else {}})
                 for t, p in sorted(s.policies.items()) if t > after and t not in s.withdrawn]
        n = Q.page(found, req.get("limit", 256), bounds.result() // 2)
        head = {"withdrawn": s.withdrawn, "version": s.policy_version, "ops": {op: {"revision": r} for op, r in REVISIONS.items()},
                "timed": {"below_wait_ms": s.below_wait_ms}}
        return P.ok({"types": dict(found[:n]), **head, **({"next": f"{s.policy_version}:{found[n - 1][0]}"} if n < len(found) else {})})

    def policy_page(self, s, req, now: int) -> dict:
        """The version, the withdrawn types, the highest version applied wholly below, and one page of the providers
        below by id, each silent one marked so (as of ``now``)."""
        mark, after = f"{s.next_id}.{len(s.below)}", -1
        if "cursor" in req:
            at, _, last = req["cursor"].rpartition(".")
            if not last.lstrip("-").isdigit() or at.count(".") != 1:
                return P.refused("bad_request")
            if at != mark:
                return P.refused("cursor_stale")
            after = int(last)
        subs = [self.sub(b, self.silent(s, e, b, now)) for e, b in sorted(s.below.items(), key=lambda eb: eb[1].id) if b.id > after]
        n = Q.page(subs, req.get("limit", 256), bounds.result() // 2)
        return P.ok({"version": s.policy_version, "withdrawn": s.withdrawn, "complete": self.complete(s), "subs": subs[:n],
                     **({"next": f"{mark}.{subs[n - 1]['id']}"} if n < len(subs) else {})})

    @staticmethod
    def sub(b: Below, silent: bool = False) -> dict:
        return {"id": b.id, "version": b.version, **({"refused": b.refused} if b.refused else {}),
                **({"partial": b.partial} if b.partial else {}), **({"detaching": True} if b.detaching else {}),
                **({"silent": True} if silent else {})}

    @staticmethod
    def silent(s, e: Endpoint, b: Below, now: int) -> bool:
        """Its call below is still out at its ``due_ms`` (derived, never stored; re-checked against the call)."""
        return b.due_ms is not None and now >= b.due_ms and any(c.to == e for c in s.calls.values())

    @staticmethod
    def complete(s) -> int:
        """The highest version every provider below (one detaching too) has applied wholly, as they last answered."""
        whole = [b.version if b.partial is None else min(b.version, b.partial["version"] - 1) for b in s.below.values()]
        return min([s.policy_version, *whole])

    def change_policy(self, ctx: HandlerContext[ProviderState], job):
        s, types, version = ctx.state, job.req["types"], job.req["version"]
        if version > s.policy_version + 1:
            return self.answer_later(ctx, job, P.refused("version_gap"))
        if version == s.policy_version + 1:
            behind = sorted(b.id for b in s.below.values() if b.detaching is None and version - b.version > AHEAD)
            if behind:                      # nothing applied: retry or detach those first
                return self.answer_later(ctx, job, {"refused": {"why": "lagging_below", "ids": behind}})
            now = set(s.withdrawn)
            s.withdrawn = sorted(now | set(types) if job.req["op"] == "withdraw" else now - set(types))
            s.policy_version = version
            s.changes.append(Change(version, job.req["op"], sorted(set(types))))
            for b in s.below.values():      # the next change resends what each lacks
                b.refused = None
            trim(s)
        s.passing.append(Passing(job, version))

    def retry(self, ctx: HandlerContext[ProviderState], job):
        s, version = ctx.state, job.req["version"]
        if version > s.policy_version:
            return self.answer_later(ctx, job, P.refused("bad_request"))
        for b in s.below.values():
            if b.detaching is not None:
                continue
            if b.refused is not None and b.refused["version"] <= version:
                b.refused = None            # its missing changes are sent again, in order
            if b.partial is not None and b.partial["version"] <= version:
                b.retry_due = min(version, b.version)
        s.passing.append(Passing(job, version))

    def detach(self, ctx: HandlerContext[ProviderState], job):
        b = next((b for b in ctx.state.below.values() if b.id == job.req["id"] and b.detaching is None), None)
        if b is None:
            return self.answer_later(ctx, job, P.refused("no_such_provider"))
        b.detaching, b.detach_job = "due", job      # Stop and the answer, in one commit of ``serve``
        trim(ctx.state)

    def answered(self, ctx: HandlerContext[ProviderState], key, call, out):
        s = ctx.state                       # only a change or a retry passed down is ever asked
        b = s.below.get(call.to)
        if b is not None:
            b.due_ms = None                 # answered, in time or late: not silent
        if b is None or out == P.refused("returned"):
            return                          # our own call came back: sent again while it is behind and there
        said = out["ok"].get("version") if P.outcome(out) == "ok" and isinstance(out["ok"], dict) else None
        if type(said) is not int:
            b.refused = {"version": call.req["version"], "reason": reason(out)}
            return
        b.version = max(b.version, min(said, s.policy_version))
        b.refused = None
        trim(s)
        if out["ok"].get("complete", True) is False:
            entries, more = cut_entries(out["ok"].get("not_applied"))
            b.partial = {"version": min(said, s.policy_version), "not_applied": entries, "more": more or out["ok"].get("more") is True}
        else:
            b.partial = None

    @handle(P.Release)
    def on_release(self, ctx: HandlerContext[ProviderState], m):
        via = ctx.via
        ctx.state.record = [a for a in ctx.state.record if not (a.job.via == via and P.is_release(m)
                                                                and type(a.job.key) is int and a.job.key < m.below)]

    @handle(P.Woke)
    def on_woke(self, ctx: HandlerContext[ProviderState], m):
        """H12: a tracked Wait's ``woke`` drops its ``WaitRec`` and decides nothing (ANSWER and DETACH re-check
        ``due_ms``: timing.md rule B4). One that matches no tracked Wait is a stray."""
        s = ctx.state
        w = next((w for w in s.waits if w.ep == ctx.via and w.id == m.id), None) if P.is_woke(m) else None
        if w is None:
            s.strays += 1
            return
        s.waits.remove(w)

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[ProviderState], m):
        s = ctx.state
        if ctx.via is None or ctx.via not in (s.parent, s.admin):  # P4: from a use end it is read and means nothing
            s.strays += 1
            return
        s.stopping = True

    # ---- what it does -------------------------------------------------------------------------
    def upkeep(self, ctx: TransitionContext[ProviderState]):
        """Bookkeeping K, at the top of every state function; it starts no request: the parent or admin end given
        back is a ``Stop`` (P4; its channel then closes), a Provider below whose end is gone with no call out is
        forgotten, then owed answers, releases and returned channels."""
        s = ctx.state
        for field in ("parent", "admin"):
            e = getattr(s, field)
            if e is not None and ctx.owns(e) and ctx.owns(e.dual):
                s.stopping = True
                setattr(s, field, None)
        asked = {c.to for c in s.calls.values()}
        s.below = {e: b for e, b in s.below.items() if self.there(ctx, e) or e in asked}
        trim(s)
        self.send_answers(ctx)
        self.release_keys(ctx)
        self.close_returned(ctx)

    def due(self, s, e: Endpoint, b: Below) -> bool:
        """Whether PASS_ON has something to send ``b``: a retry, or the next change it lacks (not while it refuses)."""
        return b.detaching is None and all(c.to != e for c in s.calls.values()) \
            and (bool(b.retry_due) or b.version < s.policy_version and b.refused is None)

    def tree_settled(self, s, now: int) -> bool:
        """Every Provider below has answered what it was sent and has nothing due, is silent, or is detaching (D3)."""
        asked = {c.to for c in s.calls.values()}
        return all(b.detaching is not None or self.silent(s, e, b, now) or e not in asked and not self.due(s, e, b)
                   for e, b in s.below.items())

    def detach_due(self, s, now: int) -> list[Endpoint]:
        """The Providers below DETACH sends ``Stop``: marked ``due`` by ``detach``, or silent under ``on_silence =
        "detach"`` (only by the operator's policy)."""
        return [e for e, b in s.below.items() if b.detaching == "due"
                or b.detaching is None and s.on_silence == "detach" and self.silent(s, e, b, now)]

    def wait_wanted(self, s, now: int) -> timing.Plan:
        """The Wait to spawn and those to give back (timing.md §III.2): over the ``due_ms`` of calls out not yet past,
        stopping too: a stopping Provider ends only once each call out is answered or silent (``quiet``), and only a
        Wait wakes it at a silent one's due. Stopping with no such due, every tracked Wait goes back (rule B7)."""
        asked = {c.to for c in s.calls.values()}
        dues = [b.due_ms for e, b in s.below.items() if e in asked and b.due_ms is not None and now < b.due_ms]
        if s.stopping and not dues:
            return None, list(s.waits), None
        return timing.wait_plan(dues, s.waits, s.max_waits, s.last_spawn_ms, now, timing.slice_ms())

    def quiet(self, ctx: TransitionContext[ProviderState]) -> bool:
        """Nothing owed, no live Wait, no channel back unclosed, and no call out but to a silent Provider below."""
        s, now = ctx.state, timing.clock()
        return not s.answers and not s.waits and not any(ctx.owns(e.dual) for e in ctx.view.endpoints) \
            and all(c.to in s.below and self.silent(s, c.to, s.below[c.to], now) for c in s.calls.values())

    def next_phase(self, ctx: TransitionContext[ProviderState]) -> Phase:
        """The state that has work, in this order (provider.md II.5); SERVE when none has. A pure lookup."""
        s, now = ctx.state, timing.clock()
        if self.detach_due(s, now):
            return Phase.DETACH
        if any(self.there(ctx, e) and self.due(s, e, b) for e, b in s.below.items()):
            return Phase.PASS_ON
        if self.wait_wanted(s, now) != timing.NOTHING:
            return Phase.WAKE
        if s.passing and self.tree_settled(s, now):
            return Phase.ANSWER
        if s.stopping and not s.passing and self.quiet(ctx):
            return Phase.ENDING
        return Phase.SERVE

    @state(Phase.SERVE)
    def serve(self, ctx: TransitionContext[ProviderState]):
        """Waits for: ``prov`` (its handler). Sends: each allowed child, its ends and ``ok {ep: g, manage?: m}``, one a
        commit. Next: ``next_phase``; rests when it is SERVE."""
        s = ctx.state
        self.upkeep(ctx)
        while s.provs:                      # one child a commit
            job = s.provs.pop(0)
            if ctx.owns(job.via):
                out = self.provide(ctx, job)
                s.record.append(Answer(job, out))
                self.reply(ctx, job, out)
            ctx.commit()
        if (then := self.next_phase(ctx)) is not Phase.SERVE:
            ctx.enter(then)

    @state(Phase.DETACH)
    def detach_below(self, ctx: TransitionContext[ProviderState]):
        """Waits for: ``detach`` (its handler marks the Provider below ``due``), or a silent one under ``on_silence =
        "detach"``. Sends: ``Stop`` to each, with the ``detach`` answer if an admin asked, in one commit. Next: SERVE."""
        s = ctx.state
        self.upkeep(ctx)
        for e in self.detach_due(s, timing.clock()):
            b = s.below[e]
            if self.there(ctx, e):
                ctx.send(e, P.Stop())
            b.detaching = "sent"
            if b.detach_job is not None:
                self.reply(ctx, b.detach_job, P.ok({"detached": b.id}))
                b.detach_job = None
        trim(s)
        ctx.enter(Phase.SERVE)

    @state(Phase.PASS_ON)
    def pass_on(self, ctx: TransitionContext[ProviderState]):
        """Waits for: an applied change, a ``retry``, an answer from below. Sends: to each Provider below with
        something due, its ``retry`` or the next change it lacks, all together in one commit. Next: SERVE."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        for e, b in s.below.items():
            if not self.there(ctx, e) or not self.due(s, e, b):
                continue
            if b.retry_due:
                self.call(ctx, e, {"op": "retry", "version": b.retry_due}, "retry")
                b.retry_due = 0
            else:
                c = next(c for c in s.changes if c.version == b.version + 1)
                self.call(ctx, e, {"op": c.op, "types": c.types, "version": c.version}, "policy")
            b.due_ms = None if s.below_wait_ms is None else now + s.below_wait_ms
        ctx.enter(Phase.SERVE)

    @state(Phase.WAKE)
    def wake_below(self, ctx: TransitionContext[ProviderState]):
        """Keep the Waits (timing.md §III.2, Pattern B): one for the earliest ``due_ms`` of a call below, the others
        given back, stopping too; every one given back once stopping with no call below left to wait for. Waits for: ``wait_wanted`` asking for a spawn or a give-back.
        Sends: the spawn of a ``std.wait {until_ms, id}``; each given-back Wait's end over itself; one commit. It
        reports and detaches nothing (ANSWER and DETACH do, from ``due_ms`` against the clock). Next: SERVE."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        until, back, earlier = self.wait_wanted(s, now)
        for w in back:                      # cancelled: its end back (one already back with its ``woke`` is only dropped)
            if self.there(ctx, w.ep):
                ctx.transfer(w.ep, via=w.ep)
            s.waits = [x for x in s.waits if x != w]
        if until is not None:
            s.wait_seq += 1
            s.waits.append(WaitRec(s.wait_seq, ctx.spawn("std.wait", timing.wait_init(until, s.wait_seq)), until))
            s.last_spawn_ms = now
        if earlier is not None:             # B3: the newest tracked Wait moved to an earlier due, no new Wait
            w, t = earlier
            ctx.send(w.ep, P.Earlier(t))
            s.waits = timing.retimed(s.waits, w, t)
        ctx.enter(Phase.SERVE)

    @state(Phase.ANSWER)
    def answer(self, ctx: TransitionContext[ProviderState]):
        """Waits for: every Provider below settled (answers from below, ``detach``, silence). Sends: each waiting change's
        answer, with ``complete`` and ``not_applied`` from the tree as it stands (a silent one ``"silent"``); ``changes``
        trimmed. Next: SERVE."""
        s, now = ctx.state, timing.clock()
        self.upkeep(ctx)
        if self.tree_settled(s, now):
            for p in s.passing:
                self.reply(ctx, p.job, P.ok({"version": s.policy_version, "withdrawn": s.withdrawn,
                                             **self.outcome(s, p.version, now)}))
            s.passing = []
            trim(s)
        ctx.enter(Phase.SERVE)

    @state(Phase.ENDING)
    def ending(self, ctx: TransitionContext[ProviderState]):
        """Waits for: stopping, no change passing, nothing outstanding. Sends: every end, over itself. Next: ENDED;
        SERVE if something came in meanwhile."""
        s = ctx.state
        self.upkeep(ctx)
        if s.provs or s.passing or not self.quiet(ctx):
            return ctx.enter(Phase.SERVE)
        self.give_back(ctx)
        ctx.enter(Phase.ENDED)

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[ProviderState]):
        """Waits for: no end in view. Then terminates."""
        if not ctx.view.endpoints:
            ctx.terminate()

    def provide(self, ctx: TransitionContext[ProviderState], job) -> dict:
        """The child, the ends it is given and the requester's end toward it (``InitLinked``), or why not."""
        s, type_ = ctx.state, job.req["type"]
        why = self.refusal(s, job.req)      # again: withdrawn since it was read, say; NotHere without its descriptor
        if why is not None:
            return P.refused(why)
        template = s.policies[type_].get("init") or {}
        named = policy.tokens(template)
        grants = sorted(t.removeprefix("grant:") for t in named if t.startswith("grant:"))
        if not named <= {"self", "handover", *(f"grant:{n}" for n in grants)} or not all(ctx.owns(s.grants.get(n)) for n in grants):
            return P.refused("not_granted")     # the provider's own configuration

        manages = type_ == self.type
        info = info_of(type_)
        assert info is not None  # refusal raised NotHere otherwise
        waits = info["env"]
        managed = "manage" in info["params"] and "manage" not in template  # its management end: ``self``
        granted = managed and s.policies[type_].get("manage") is True and "self" not in named   # m goes to the caller
        inherited = {"withdrawn": s.withdrawn, "policy_version": s.policy_version, "below_wait_ms": s.below_wait_ms,
                     "on_silence": s.on_silence}

        def initial(ends: dict[str, Any], handover: Any, admin: Any) -> dict:
            fields = {**policy.fill({**template, **job.req.get("def", {})}, {**ends, "handover": handover}),
                      **({"env": P.pending_env(handover)} if waits else {}), **({"manage": ends.get("self", policy.PROBE)} if managed else {})}
            return {**fields, **inherited, "admin": admin} if manages else fields

        try:
            packages.initial_payload(type_, initial({t: policy.PROBE for t in named}, policy.PROBE, policy.PROBE))
        except (InitError, packages.PackageError):
            return P.refused("bad_init")
        given = {n: ctx.duplicate(s.grants[n]) for n in grants}
        refs = {f"grant:{n}": P.ref(e) for n, e in given.items()}
        child = ctx.spawn(type_, lambda me: initial({**refs, "self": P.ref(me)}, P.ref(next_channel(me, 1)), P.ref(next_channel(me, 2))))
        toward = ctx.duplicate(child)       # the handover channel: the next one after the child's
        assert toward == next_channel(child, 1)
        if manages:                         # and then the administrative one
            below = ctx.duplicate(child)
            assert below == next_channel(child, 2)
            s.below[below] = Below(s.next_id, s.policy_version)
            s.next_id += 1
        for e in given.values():
            ctx.transfer(e, via=child)
        ctx.transfer(toward, via=job.via)
        if granted:                         # the management end, the operator's explicit permission: the caller's
            ctx.transfer(child, via=job.via)
            return P.ok({"ep": P.ref(toward), "manage": P.ref(child)})
        if "self" not in named and not managed:
            ctx.transfer(child, via=child)  # nothing here names it: the child's own (II.9 change 1)
        return P.ok({"ep": P.ref(toward)})

    def outcome(self, s, version: int, now: int) -> dict:
        """``complete`` and ``not_applied`` for a change of ``version``, from every provider below as it stands."""
        entries: list[dict] = []
        more = False
        for e, b in sorted(s.below.items(), key=lambda eb: eb[1].id):
            if b.detaching is not None:
                entries.append({"path": [b.id], "version": b.version, "reason": "detaching"})
            elif b.refused is not None:
                entries.append({"path": [b.id], "version": b.version, "reason": b.refused["reason"]})
            elif self.silent(s, e, b, now):
                entries.append({"path": [b.id], "version": b.version, "reason": "silent"})
            elif b.version < version:
                entries.append({"path": [b.id], "version": b.version, "reason": "behind"})
            if b.partial is not None and b.detaching is None:
                more |= b.partial["more"]
                entries += [{**x, "path": [b.id, *x["path"]][:PATH]} for x in b.partial["not_applied"]]
                more |= any(len(x["path"]) >= PATH for x in b.partial["not_applied"])
        if not entries:
            return {"complete": True}
        more |= len(entries) > NOT_APPLIED
        return {"complete": False, "not_applied": entries[:NOT_APPLIED], **({"more": True} if more else {})}

    def closed(self, s, ends):
        super().closed(s, ends)
        s.record = [a for a in s.record if a.job.via not in ends]
        s.below = {e: b for e, b in s.below.items() if e not in ends}
        trim(s)
