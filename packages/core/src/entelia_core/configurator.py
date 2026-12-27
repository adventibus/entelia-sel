"""The configurator (docs/plans/sel-target.md §8): runs a system definition, compiled into a plan
(``entelia_core.definitions``), by ordinary keyed calls. Nothing here knows what the calls build.

``run(plan)`` with an end given in the same commit (C3.3, ``ep``): the administrator's admin end of
Root (§8.1, obtained by ``grantAdmin``), kept as the end ``root``. Accepted once; answered once the
run has ended — every step done, or a step failed and every sent step settled — with
``ok {"phase": "done" | "failed", "failed": id | None, "steps": {id: status}, "ep": root,
"left": {name: end}}``. The answer reports the plan's outcome; ``ok`` means the run has ended.

**Authority is returned** (§8.2 (6)): the answer transfers ``root`` and every end still held back
to the caller in the same commit. Afterwards the configurator holds no end but the one it was
reached through: it stays as the record of what it did (``status``), with no authority.

**Partial failure** (§8.2 (3)): steps without dependencies between them are outstanding together.
When one fails, no further step is sent; the run is answered only after every sent step has been
answered, and the answer gives every step's final status — ``done``, ``failed``, or ``waiting``
(never sent). Configuration is not a transaction: steps done before or alongside the failure stay
done; nothing is undone.

A **plan** is a list of steps ``{"id", "to", "req", "give"?, "after"?}``: a call ``req`` through
the end named ``to`` — ``root``, or the id of an earlier step whose answer gave an end — after the
steps ``after``; ``give`` names an end transferred with the call, whose reference the request
carries as ``ep``. A step with ``"pair": true`` whose answer gives an end ``e`` whose dual this
configurator also holds (a ``lookup`` of its own registry entry) keeps both: ``e`` under the step's
id and its dual under ``<id>:peer`` — a channel whose two ends the plan can give to two holders
(a provider's administrative end, C3). A step ``{"id", "deliver": true, "to", "registry"}`` delivers an environment
(C6.1 E3) to the child behind the handover end ``to``: a new end across ``registry``, transferred
over ``to`` with ``env(d)``.

**Recovery** (§8.2): each step's status is committed state — ``waiting``, ``sent`` in the commit
that writes its call, ``done`` or ``failed`` in the commit that reads its reply. A step is sent at
most once; a configurator whose Worker fails resumes from its last commit, and the replies of
sent steps are read on their channels. An end an answer names is owned under the step's id until
a later step gives it. A step answered ``refused`` or ``uncertain`` fails the run: no automatic
retry. A plan whose waiting steps can no longer become ready (an end it names is not owned) fails
as ``blocked``. A sent step that is never answered keeps the run open: ``status`` shows it.

``status`` (read) answers the run's phase and every step's status.

**The system's namespace** (proposals/external-effects.md X1): ``run`` carries ``namespace``, a random
id made at bootstrap. It is committed here once and never changed; every Worker's configuration
names it (``system_namespace``), and it is part of the identity of every external call.
``namespace`` (read) answers it.

**The package lock** (proposals/package-lifecycle.md §1, package-switch.md C2–C5;
``entelia_std.lock``). ``run`` may carry ``lock``: one entry per package, ``{name, version, digest,
types, ops}``. It is committed with the run. ``lock`` (read) answers it with its ``generation`` (a
number every change of the lock, the policy or a switch increases), the withdrawal ``policy`` and
the ``uninstalled`` entries. Every change is recorded in ``changes`` with the entry it sets (the
artifacts a restore to that point needs), refusals included.

- **Withdrawal policy** (C3). ``withdraw {package}`` and ``allow {package}`` change the system's
  withdrawn types, as a new policy ``version`` (``policy.log``: ``[version, op, types]``). The
  platform tool hands each change to every managed provider through the Admin User's
  administrative ends, in version order, and reports the providers' acknowledgements with
  ``acknowledged {version, providers}``: the withdrawal is complete (``policy.complete``) when every
  managed provider acknowledged it. Existing executors keep serving.
- **Version switch** (C2), one per package at a time, recorded in its entry as ``switch: {id, from,
  to, phase}``. ``prepare {package, manifest, digest, generation}`` starts it, only at the
  ``generation`` the supervisor read and with no switch of the package in progress, and only if the
  new manifest is compatible (``lock.incompatible``, against the locked entry or, for a package
  installed again, its last entry: every state version its executors may hold, the entry's ``states``) and
  brings no type of another package, locked or uninstalled (their executors stay). The new entry keeps
  those ``states`` (``lock.successor``). ``advance {package, id, phase, evidence?}`` moves it ``prepared
  → fencing`` (the entry becomes ``to``), ``fencing → activating`` (``evidence``: the ``from``
  credentials the Engine shows disabled) and ``activating → active`` (the switch ends). Advancing
  to the phase already reached answers it again (the supervisor is idempotent per phase).
  ``abandon {package, id}`` ends a switch still ``prepared``. A withdrawal, made before the switch
  or during it, stays on the new version. ``upgrade`` (no fencing: for a
  deployment without per-version credentials) is refused while a switch is in progress.
- **Uninstall** (C4) ``uninstall {package, disabled}`` ends hosting: only once the package is
  withdrawn, its withdrawal acknowledged by every managed provider, no switch in progress, no plan
  step names its types, and the supervisor reports its credentials ``disabled``. The entry moves
  to ``uninstalled`` (the ``unhostable`` report and a later install read it). Nothing is deleted
  and no executor is ended.

**Authority** (admin.md §2.2, §3.2). Changes of the lock and the policy only through the run end (the end ``run``
came through; through any other, ``not_permitted``; before ``run``, ``not_configured``). They and the ``run`` are
recorded by ``(end, key)`` until released (at most 32: a further change waits unread until one is released): the
same key and request gets the recorded answer, another request ``conflict``. Reads through any end, paged
(``status`` by plan order, or one ``step`` whole; ``lock`` walking the lock, the uninstalled entries, the withdrawn
types and the log, its cursor stale once ``generation`` rises).

**Unknown steps.** A step answered ``uncertain`` is ``uncertain``, never ``failed``: the run fails, and before it is
answered the Configurator asks the step's Tool for a ``resolver`` of its ``call_id``, handed back with the run's answer
(``unknown``, ``resolvers``, ``more?``), as is every resolver a composite step's ``ok`` carried.

**Ending** (A5, A6). The ``Stop`` notice through the run end or the management end ``manage`` (named by the creator,
or none), or ``manage``'s other end given back, stops it: a run sends no further step (its first waiting step fails
``refused(ending)``) and is answered; every new change is refused ``ending`` except ``advance`` of a switch past
``prepared`` to its next phase and ``acknowledged``; a switch still ``prepared`` is abandoned. Once no step is sent and
no switch is between ``fencing`` and ``active``, every end goes back and it terminates. From any other end ``Stop`` is
read and means nothing.

**Control** (admin.md B.5). The control state is ``step``, one responsibility each: ``IDLE`` accepts the run;
``SELECT`` only chooses the state that has work; ``CHANGE`` decides the queued lifecycle changes; ``SEND_STEPS``,
``FAIL_STEP``, ``ASK_RESOLVERS``, ``ANSWER_RUN`` carry the run; ``ABANDON``, ``ENDING``, ``ENDED`` end it. Handlers
only record (a change is queued, decided by ``CHANGE``). ``phase`` is the published stage: ``idle → running → done``,
or ``running → failing → failed``; any of them ``→ ended``. A step goes ``waiting → sent → done | failed``,
``waiting → done`` (a delivery) or ``waiting → failed`` (blocked), never back; it is ``sent`` exactly while its call
is outstanding (``check``). ``run`` is recorded (``run``) by the handler that reads it, so a second one finds it
taken; ``IDLE`` then accepts it, or refuses it ``ending`` if a ``Stop`` was read.
"""

from __future__ import annotations

import enum
from typing import Any

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Answer, Job, Service, ServiceState

from entelia_core import definitions
from entelia_core import requests as Q


ENTRY_MOST, ACKED_MOST, SUMMARY_MOST = 64 << 10, 16 << 10, 512     # C2: an Entry, ``acked``'s providers, a step summary
RECORD, CHANGES_KEPT, LOG_KEPT = 32, 256, 256                       # policy defaults (README §8a; admin.md §9)


class Phase(enum.Enum):                     # the published stage (``status``, the run's answer); not the control state
    IDLE = "idle"
    RUNNING = "running"
    FAILING = "failing"                     # a step failed: no other is sent, and the sent ones are awaited
    DONE = "done"
    FAILED = "failed"
    ENDED = "ended"                         # stopped: every end given back


class Control(enum.Enum):                   # the control state ``step`` (admin.md B.5): one responsibility each
    IDLE = "idle"                           # accept the run, or end if stopped first
    SELECT = "select"                       # selector: enter the state that has work; starts no request
    CHANGE = "change"                       # decide and answer each queued lifecycle change
    SEND_STEPS = "send_steps"               # send every ready plan step
    FAIL_STEP = "fail_step"                 # the run cannot go on: its first waiting step fails
    ASK_RESOLVERS = "ask_resolvers"         # a resolver for each uncertain step, asked together
    ANSWER_RUN = "answer_run"               # answer the run and hand every end back
    ABANDON = "abandon"                     # while stopping, abandon each switch still prepared
    ENDING = "ending"                       # give every end back
    ENDED = "ended"


class Step(State):
    st: str = "waiting"                     # then sent, then done, failed or uncertain; a step may be done or failed unsent
    out: dict | None = None
    call_id: str | None = None              # of an uncertain step's answer, while a resolver may be had for it
    resolver: str = "unasked"               # then asked, got or none: only forward


class Returning(State):                     # an end received with a refused ``run``: back with the refusal
    job: Job
    ep: Endpoint
    why: str


class Unknown(State):                       # an unknown effect of the run (README §5)
    step: str
    call_id: str | None
    what: dict


class Resolver(State):                      # a resolver end to hand back with the run's answer
    ep: Endpoint
    calls: list[str]


class ConfiguratorState(ServiceState):
    omit_defaults = (*ServiceState.omit_defaults, "namespace", "run_end", "stopping", "record", "returning", "unknown", "resolvers",
                     "queued")
    format: int = 6
    step: Control = Control.IDLE
    phase: Phase = Phase.IDLE
    queued: list[Job] = []                  # lifecycle changes read through the run end, decided by CHANGE
    plan: list = []
    steps: dict[str, Step] = {}
    ends: dict[str, Endpoint] = {}          # by name: "root", and the ends answers gave, by step id
    run: Job | None = None                  # until it is answered
    run_end: Endpoint | None = None         # the end ``run`` came through: changes and ``Stop`` are accepted through it
    manage: Endpoint | None = None          # the management end, named by the creator: ``Stop`` only (A6)
    stopping: bool = False
    record: list[Answer] = []               # the run end's changes and the run, answered, until released (at most RECORD)
    returning: list[Returning] = []
    unknown: list[Unknown] = []
    resolvers: list[Resolver] = []
    failed: str | None = None               # the id of the step that failed the run
    lock: dict = {}                         # package -> its lock entry (entelia_std.lock), with ``switch`` while one is in progress
    changes: list = []                      # {op, package, out, entry?}: every change of the lock asked, in order
    generation: int = 0                     # raised by every change of the lock, the policy or a switch
    policy: dict = {"version": 0, "withdrawn": [], "log": [], "complete": 0, "acked": []}
    uninstalled: dict = {}                  # package -> its last entry
    namespace: str = ""                     # the system's, made at its bootstrap, fixed (external-effects.md X1)


def summary(step: Step) -> dict:
    """A step in ``status``: its status, the outcome of its answer and the answer's size (at most SUMMARY_MOST)."""
    out = step.out
    if out is None or not P.is_answer(out):
        outcome = None
    elif P.outcome(out) == "refused":
        why = out["refused"]
        outcome = "refused: " + (why if isinstance(why, str) else str(why.get("why")) if isinstance(why, dict) else "?")[:SUMMARY_MOST // 2]
    else:
        outcome = P.outcome(out)
    return {"st": step.st, "outcome": outcome, "bytes": 0 if out is None else bounds.size(out)}


def plan_error(plan: Any) -> bool:
    if not isinstance(plan, list) or not plan:
        return True
    ids: set[str] = set()
    for st in plan:
        if not isinstance(st, dict) or not isinstance(st.get("id"), str) or st["id"] in ids or st["id"] == "root" \
                or not isinstance(st.get("to"), str) or not all(isinstance(a, str) for a in st.get("after", [])):
            return True
        if st.get("deliver"):
            if not isinstance(st.get("registry"), str):
                return True
        elif not isinstance(st.get("req"), dict) or not isinstance(st["req"].get("op"), str) \
                or not isinstance(st.get("give", ""), str) or not isinstance(st.get("pair", False), bool):
            return True
        ids.add(st["id"])
    return not all(a in ids for st in plan for a in st.get("after", []))


LOCK_OPS = ("upgrade", "uninstall", "withdraw", "allow", "acknowledged", "prepare", "advance", "abandon")
OPS = {"run", "status", "lock", "namespace", *LOCK_OPS}
PHASES = ("prepared", "fencing", "activating", "active")


def _others_types(s: ConfiguratorState, name: str) -> set[str]:
    """The types of every other package the system has recorded, locked (and switching to) or uninstalled: their
    executors stay, so none of these may become another package's (one type, one implementation)."""
    entries = [e for n, e in s.lock.items() if n != name] + [e for n, e in s.uninstalled.items() if n != name]
    entries += [e["switch"]["to"] for e in entries if isinstance(e.get("switch"), dict) and e["switch"].get("to")]
    return {t for e in entries for t in e.get("types") or {}}


def _compatible(s: ConfiguratorState, locked: dict | None, req: dict) -> tuple[dict | None, dict | None]:
    """``(refusal, new entry)`` for ``req``'s manifest and digest over ``locked`` (None: nothing to
    keep compatible with). The new entry keeps every state version ``locked``'s executors may hold."""
    from entelia_std import lock as L
    manifest, digest = req.get("manifest"), req.get("digest")
    if not isinstance(manifest, dict) or not isinstance(digest, str):
        return P.refused("bad_request"), None
    try:
        why = L.incompatible(locked, manifest) if locked is not None else None
        new = L.entry(manifest, digest)
    except (KeyError, TypeError, AttributeError):
        return P.refused("bad_manifest"), None
    if bounds.size(new) > ENTRY_MOST:   # C2: the head and one entry always fit one answer
        return P.refused("bad_manifest"), None
    if new["name"] != req.get("package"):
        return P.refused("incompatible: another package"), None
    if clash := sorted(set(new["types"]) & _others_types(s, new["name"])):
        return P.refused(f"incompatible: types of another package: {clash}"), None
    if why is not None:
        return P.refused(f"incompatible: {why}"), None
    return None, new if locked is None else L.successor(locked, new)


def _policy(s: ConfiguratorState, op: str, types: list[str]) -> int:
    """A new policy version: ``types`` withdrawn or allowed."""
    pol = dict(s.policy)
    now = set(pol["withdrawn"])
    pol["withdrawn"] = sorted(now | set(types) if op == "withdraw" else now - set(types))
    pol["version"] += 1
    pol["log"] = [*pol["log"], [pol["version"], op, sorted(types)]]
    s.policy = pol
    return pol["version"]


def _trim_log(s: ConfiguratorState) -> None:
    """The log's entries at or below ``complete`` go once LOG_KEPT newer ones exist; none above it ever goes."""
    log = s.policy["log"]
    if len(log) > LOG_KEPT:
        s.policy = {**s.policy, "log": [e for i, e in enumerate(log) if e[0] > s.policy["complete"] or i >= len(log) - LOG_KEPT]}


def _keep_withdrawn(s: ConfiguratorState, locked: dict, new: dict) -> dict:
    """``new`` replacing ``locked``, with its withdrawal: a new version, or an installation again,
    never allows provisioning by itself. A type the new version adds is withdrawn too (a new policy
    version, which the providers must acknowledge)."""
    gone = set(s.policy["withdrawn"])
    again = locked.get("version") is None and gone & set(new["types"])  # installed again, withdrawn before
    if not locked.get("withdrawn") and not again:
        return new
    added = sorted(set(new["types"]) - gone)
    at = _policy(s, "withdraw", added) if added else locked.get("withdrawn_at", s.policy["version"])
    return {**new, "withdrawn": True, "withdrawn_at": at}


def _hosted(entry: dict) -> dict:
    """An entry without its switch: what is hosted."""
    return {k: v for k, v in entry.items() if k != "switch"}


def lock_change(s: ConfiguratorState, req: dict) -> dict:
    """Decides a change of the lock, the policy or a switch, and makes it in ``s``: its answer
    (refused: nothing changed)."""
    op, name = req["op"], req.get("package")
    locked = s.lock.get(name) if isinstance(name, str) else None
    if op == "acknowledged":
        v, providers = req.get("version"), req.get("providers")
        if not isinstance(v, int) or isinstance(v, bool) or not isinstance(providers, list) or not 0 <= v <= s.policy["version"] \
                or bounds.size(sorted(map(str, providers))) > ACKED_MOST:
            return P.refused("bad_request")
        s.policy = {**s.policy, "complete": max(s.policy["complete"], v), "acked": [v, sorted(map(str, providers))]}
        return P.ok({"complete": s.policy["complete"]})
    if op == "prepare":
        return _prepare(s, req, name, locked)
    if locked is None:
        return P.refused("not_locked")
    assert isinstance(name, str)  # locked is only found under a text name
    sw = locked.get("switch")
    if op in ("withdraw", "allow"):  # provisioning only; nothing is ended or removed
        if bool(locked.get("withdrawn")) == (op == "withdraw"):  # already so: no new version
            return P.ok({"withdrawn" if op == "withdraw" else "allowed": name, "policy": s.policy["version"]})
        v = _policy(s, op, list(locked["types"]))
        s.lock = {**s.lock, name: {**locked, "withdrawn": op == "withdraw", "withdrawn_at": v}}
        return P.ok({"withdrawn" if op == "withdraw" else "allowed": name, "policy": v})
    if op == "uninstall":
        if not locked.get("withdrawn"):
            return P.refused("not_withdrawn")
        if s.policy["complete"] < locked.get("withdrawn_at", s.policy["version"] + 1):
            return P.refused("not_acknowledged")  # a provider may still provision it
        if sw is not None:
            return P.refused("switch_in_progress")
        types = set(locked["types"])
        if types & set(definitions.types(s.plan)):
            return P.refused("in_plan")  # the system's own configuration needs it (exact type names, C5)
        if not isinstance(req.get("disabled"), list):  # last: every other premise holds
            return P.refused("not_disabled")  # the supervisor disables its credentials, then asks again
        s.lock = {k: v for k, v in s.lock.items() if k != name}
        s.uninstalled = {**s.uninstalled, name: {**_hosted(locked), "disabled": req["disabled"]}}
        return P.ok({"uninstalled": name, "types": sorted(types)})
    if op in ("advance", "abandon"):
        return _advance(s, req, name, locked)
    # upgrade: no fencing (a deployment without per-version credentials)
    if sw is not None:
        return P.refused("switch_in_progress")
    why, new = _compatible(s, locked, req)
    if why is not None:
        return why
    assert new is not None  # _compatible gives one of the two
    new = _keep_withdrawn(s, locked, new)
    s.lock = {**s.lock, name: new}
    return P.ok({"upgraded": name, "version": new["version"]})


def _prepare(s: ConfiguratorState, req: dict, name: Any, locked: dict | None) -> dict:
    if not isinstance(name, str):
        return P.refused("bad_request")
    if req.get("generation") != s.generation:
        return P.refused("stale_generation")  # another change since the supervisor read the lock
    if locked is not None and locked.get("switch") is not None:
        return P.refused("switch_in_progress")
    why, new = _compatible(s, locked if locked is not None else s.uninstalled.get(name), req)
    if why is not None:
        return why
    sw = {"id": s.generation + 1, "phase": "prepared", "to": new,
          "from": None if locked is None else {"version": locked["version"], "digest": locked.get("digest")}}
    if locked is None:  # installed (again): hosted from fencing on
        s.lock = {**s.lock, name: {"name": name, "version": None, "digest": None, "types": {}, "ops": {}, "switch": sw}}
    else:
        s.lock = {**s.lock, name: {**locked, "switch": sw}}
    return P.ok({"switch": sw})


def _advance(s: ConfiguratorState, req: dict, name: str, locked: dict) -> dict:
    sw = locked.get("switch")
    if sw is None or req.get("id") != sw["id"]:
        return P.refused("no_such_switch")
    if req["op"] == "abandon":
        if sw["phase"] != "prepared":
            return P.refused("fenced")  # from fencing on it only goes forward
        if sw["from"] is None:
            s.lock = {k: v for k, v in s.lock.items() if k != name}
        else:
            s.lock = {**s.lock, name: _hosted(locked)}
        return P.ok({"abandoned": sw["id"]})
    phase = req.get("phase")
    if phase not in PHASES[1:]:
        return P.refused("bad_request")
    at, to = PHASES.index(sw["phase"]), PHASES.index(phase)
    if to <= at:  # reached already: answered again, nothing changes
        return P.ok({"switch": sw})
    if to != at + 1:
        return P.refused("not_next")
    if phase == "fencing":
        entry = {**_keep_withdrawn(s, locked, sw["to"]), "switch": {**sw, "phase": "fencing"}}
    elif phase == "activating":
        if not isinstance(req.get("evidence"), dict):
            return P.refused("no_evidence")  # the Engine's confirmation that from's credentials are disabled
        entry = {**locked, "switch": {**sw, "phase": "activating", "evidence": req["evidence"]}}
    else:
        entry = _hosted(locked)
    s.lock = {**s.lock, name: entry}
    return P.ok({"switch": entry.get("switch") or {**sw, "phase": "active"}})


MOVES = {"waiting": {"sent", "done", "failed"}, "sent": {"done", "failed", "uncertain"}}
READS = {"status", "lock", "namespace"}
SCHEMAS: dict[str, tuple[dict, dict]] = {
    "status": ({}, {**Q.PAGE, "step": Q.text}),
    "lock": ({}, {"limit": Q.integer(1, 64), "cursor": Q.text}),
    "namespace": ({}, {}),
}


def finishing(s: ConfiguratorState, req: dict) -> bool:
    """A change that finishes one already in progress, taken while stopping (A5): ``acknowledged``, or ``advance`` of a
    switch past ``prepared`` to its next phase."""
    if req["op"] == "acknowledged":
        return True
    sw = (s.lock.get(req.get("package")) or {}).get("switch") if isinstance(req.get("package"), str) else None
    return req["op"] == "advance" and isinstance(sw, dict) and sw.get("phase") in ("fencing", "activating") \
        and req.get("id") == sw.get("id") and req.get("phase") == PHASES[PHASES.index(sw["phase"]) + 1]


class Configurator(Service[ConfiguratorState], StandardExecutor[ConfiguratorState]):
    type = "std.configurator"
    control_field = "step"
    OPS = frozenset(OPS)
    INIT = ("manage",)
    PARAM_SCHEMAS = {"manage": {"anyOf": [{"type": "endpoint"}, {"type": "null"}]}}
    HISTORY = ("links", "record", "run_end", "manage", "steps", "plan")

    def check(self, before, after):
        """A step is ``sent`` exactly while its call is outstanding, and only moves forward; a step's call is started
        only by SEND_STEPS and a resolver's only by ASK_RESOLVERS; IDLE only while idle, ENDING and ENDED only once
        stopping."""
        steps = {c.about for c in after.calls.values() if c.purpose == "step"}
        return super().check(before, after) and steps == {i for i, v in after.steps.items() if v.st == "sent"} \
            and len(after.record) + len(after.queued) <= RECORD + 1 \
            and (before is None or after.step not in (Control.ENDING, Control.ENDED) or after.stopping) \
            and (before is None or after.step is not Control.IDLE or after.phase is Phase.IDLE) \
            and (before is None or all(before.step is {"step": Control.SEND_STEPS, "resolver": Control.ASK_RESOLVERS}[c.purpose]
                                       for k, c in after.calls.items() if k not in before.calls)) \
            and (before is None or not before.steps or before.steps.keys() == after.steps.keys() and all(
                v.st == before.steps[i].st or v.st in MOVES.get(before.steps[i].st, ()) for i, v in after.steps.items()))

    def waiting(self, s):
        return [*s.answers, *s.queued, *([s.run] if s.run else [])]

    def needs(self, s):
        return super().needs(s) | set(s.ends.values()) | ({s.run.via} if s.run else set()) | {j.via for j in s.queued} \
            | {e for r in s.returning for e in (r.job.via, r.ep)} | {r.ep for r in s.resolvers} \
            | ({s.manage} if s.manage is not None and not s.stopping else set())   # its other end back: read by a guard

    # ---- what arrives -------------------------------------------------------------------------
    def asked(self, ctx: HandlerContext[ConfiguratorState], job):
        s, op = ctx.state, job.req["op"]
        if op == "run":
            return self.start(ctx, job)
        if op in READS:
            return self.answer_later(ctx, job, self.bounded(self.read(s, job.req), ran=False))
        self.change(ctx, job)

    def recorded(self, s, job) -> dict | None:
        before = next((a for a in s.record if (a.job.via, a.job.key) == (job.via, job.key)), None)
        return None if before is None else before.out if before.job == job else P.refused("conflict")

    def start(self, ctx: HandlerContext[ConfiguratorState], job):
        """Validates ``run`` and records it with its admin end; whether a ``Stop`` came in the same turn is known only
        once every message is read, so the IDLE state function accepts it or refuses it ``ending``."""
        s, req = ctx.state, job.req
        if (out := self.recorded(s, job)) is not None:
            return self.answer_later(ctx, job, out)
        root = P.ep(req.get("ep"))
        lock = req.get("lock")
        why = "ending" if s.stopping else "already_run" if s.phase is not Phase.IDLE or s.run is not None \
            else "bad_plan" if plan_error(req.get("plan")) or lock is not None and (not isinstance(lock, dict) or any(
                bounds.size(e) > ENTRY_MOST for e in lock.values())) \
            else None if ctx.owns(root) else "no_admin_end"
        if why is not None:
            if root is not None and ctx.owns(root) and root not in s.ends.values() and root not in self.needs(s):
                s.returning.append(Returning(job, root, why))   # C-G8: back with its refusal
                return
            return self.answer_later(ctx, job, P.refused(why))
        assert root is not None  # owned, or why is set
        s.run, s.run_end, s.ends = job, job.via, {"root": root}

    def change(self, ctx: HandlerContext[ConfiguratorState], job):
        """Validates a lifecycle change and queues it for CHANGE, which decides and answers it (a repeat of a queued key
        waits unread: ``waiting``)."""
        s = ctx.state
        if s.phase is Phase.IDLE:
            return self.answer_later(ctx, job, P.refused("not_configured"))
        if job.via != s.run_end:
            return self.answer_later(ctx, job, P.refused("not_permitted"))
        if (out := self.recorded(s, job)) is not None:
            return self.answer_later(ctx, job, out)
        if len(s.record) + len(s.queued) >= RECORD:
            return ctx.defer()              # until the run end releases a key, or that end comes back
        s.queued.append(job)

    def read(self, s, req) -> dict:
        """One page of a read (C2), or ``namespace``."""
        if not Q.well_formed(req, *SCHEMAS[req["op"]]):
            return P.refused("bad_request")
        if req["op"] == "namespace":
            return P.ok({"namespace": s.namespace})
        if req["op"] == "status":
            return self.status(s, req)
        return self.lock_page(s, req)

    def status(self, s, req) -> dict:
        ids = [st["id"] for st in s.plan]
        if "step" in req:
            if req["step"] not in s.steps:
                return P.refused("no_such_step")
            step = s.steps[req["step"]]
            out = step.out if step.out is None or bounds.size(step.out) <= bounds.result() - 4 * bounds.SMALL \
                else {"cut": True, "bytes": bounds.size(step.out)}
            return P.ok({"id": req["step"], "st": step.st, "out": out})
        start = req.get("cursor", "0")
        if not start.isdigit() or int(start) > len(ids):
            return P.refused("bad_request")
        rest = [(i, summary(s.steps[i])) for i in ids[int(start):]]
        n = Q.page(rest, req.get("limit", 256), bounds.result() - 4 * bounds.SMALL) if rest else 0
        cut = n < len(rest)
        return P.ok({"phase": s.phase.value, "failed": s.failed, "steps": dict(rest[:n]),
                     **({"next": str(int(start) + n)} if cut else {})})

    def lock_page(self, s, req) -> dict:
        at = 0
        if "cursor" in req:
            generation, _, pos = req["cursor"].partition(":")
            if not generation.isdigit() or not pos.isdigit():
                return P.refused("bad_request")
            if int(generation) != s.generation:
                return P.refused("cursor_stale")
            at = int(pos)
        items = [*(("lock", n, e) for n, e in sorted(s.lock.items())), *(("uninstalled", n, e) for n, e in sorted(s.uninstalled.items())),
                 *(("withdrawn", t, None) for t in s.policy["withdrawn"]), *(("log", None, e) for e in s.policy["log"])]
        rest = items[at:]
        head = {"generation": s.generation, "policy": {k: s.policy[k] for k in ("version", "complete", "acked")}}
        n = Q.page(rest, req.get("limit", 64), bounds.result() - bounds.size(head) - 4 * bounds.SMALL) if rest else 0
        shown = rest[:n]
        return P.ok({**head, "lock": {k: e for c, k, e in shown if c == "lock"},
                     "uninstalled": {k: e for c, k, e in shown if c == "uninstalled"},
                     "withdrawn": [k for c, k, _ in shown if c == "withdrawn"], "log": [e for c, _, e in shown if c == "log"],
                     **({"next": f"{s.generation}:{at + n}"} if n < len(rest) else {})})

    def change_lock(self, s, req) -> dict:
        """A change of the lock, the policy or a switch, decided and made (pure, on ``s``); every one asked is kept in
        ``changes``."""
        before = (s.lock, s.policy)
        out = lock_change(s, req)
        name = req.get("package")
        change = {"op": req["op"], "package": name, "out": out}
        if P.outcome(out) == "ok" and (s.lock, s.policy) != before:
            s.generation += 1
            entry = s.lock.get(name) if isinstance(name, str) else None
            if entry is not None:           # what a restore to this point hosts or switches to (retention, C4)
                hosted = [entry, *([entry["switch"]["to"]] if entry.get("switch") else [])]
                change["entry"] = [{k: e[k] for k in ("version", "digest")} for e in hosted]
        s.changes = [*s.changes, change][-CHANGES_KEPT:]
        _trim_log(s)
        return out

    def answered(self, ctx: HandlerContext[ConfiguratorState], key, call, out):
        s, id_ = ctx.state, call.about
        if call.purpose == "resolver":
            return self.got_resolver(ctx, id_, out)
        outcome = P.outcome(out)
        step = next(st for st in s.plan if st["id"] == id_)
        if outcome == "uncertain":
            call_id = P.uncertain_call(out)
            s.steps[id_] = Step("uncertain", out, call_id, "unasked" if call_id else "none")
            s.unknown.append(Unknown(id_, call_id, {"tool": step["to"], "op": call.req["op"]}))
        else:
            s.steps[id_] = Step("done" if outcome == "ok" else "failed", out)
        end = P.ep(P.ok_end(out))
        if outcome == "ok" and end is not None and ctx.owns(end):
            s.ends[id_] = end
            if step.get("pair") and ctx.owns(end.dual):
                s.ends[f"{id_}:peer"] = end.dual    # a channel to itself: both ends kept (C3)
        if outcome == "ok" and isinstance(out["ok"], dict):     # a composite's own unknown effects, handed on as they came
            for u in out["ok"].get("unknown") or []:
                if isinstance(u, dict):
                    s.unknown.append(Unknown(id_, u.get("call_id") if isinstance(u.get("call_id"), str) else None,
                                             u.get("what") if isinstance(u.get("what"), dict) else {}))
            for r in out["ok"].get("resolvers") or []:
                e = P.ep(r.get("ep")) if isinstance(r, dict) else None
                if e is not None and ctx.owns(e):
                    s.resolvers.append(Resolver(e, [c for c in r.get("calls") or [] if isinstance(c, str)]))
        if outcome != "ok" and s.failed is None:
            s.failed, s.phase = id_, Phase.FAILING

    def got_resolver(self, ctx: HandlerContext[ConfiguratorState], id_, out):
        s, step = ctx.state, ctx.state.steps[id_]
        end = P.ep(P.ok_end(out))
        if P.outcome(out) == "ok" and end is not None and ctx.owns(end) and step.call_id is not None:
            s.resolvers.append(Resolver(end, [step.call_id]))
            step.resolver = "got"
        else:
            for u in s.unknown:
                if u.step == id_ and u.call_id == step.call_id:
                    u.call_id = None        # the operator settles it through the step's end, returned in ``left``
            step.call_id, step.resolver = None, "none"

    @handle(P.Release)
    def on_release(self, ctx: HandlerContext[ConfiguratorState], m):
        via = ctx.via
        ctx.state.record = [a for a in ctx.state.record if not (a.job.via == via and P.is_release(m)
                                                                and type(a.job.key) is int and a.job.key < m.below)]

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[ConfiguratorState], m):
        s = ctx.state
        if ctx.via is None or ctx.via not in (s.run_end, s.manage):
            s.strays += 1                   # from any other end it means nothing
            return
        s.stopping = True

    # ---- what it does -------------------------------------------------------------------------
    def upkeep(self, ctx: TransitionContext[ConfiguratorState]):
        """Bookkeeping K, at the top of every state function; it starts no request and decides nothing: each end
        received with a refused ``run`` goes back with the refusal; then owed answers, releases and returned channels
        (``manage``'s, once stopping)."""
        s = ctx.state
        for r in s.returning:
            if self.there(ctx, r.job.via):
                ctx.transfer(r.ep, via=r.job.via)
                self.reply(ctx, r.job, P.refused(r.why))
            else:
                ctx.transfer(r.ep, via=r.ep)
        s.returning = []
        self.tend(ctx)

    @staticmethod
    def stop_asked(ctx: TransitionContext[ConfiguratorState]) -> bool:
        """``manage``'s other end given back: a request to end (A6), read by the first guard of ``idle`` and ``select``."""
        s = ctx.state
        return s.manage is not None and ctx.owns(s.manage.dual)

    def can_end(self, ctx: TransitionContext[ConfiguratorState]) -> bool:
        """Stopping, and nothing under way or owed: no run, step out, switch, queued change or answer, unread message."""
        s = ctx.state
        return s.stopping and s.run is None and not s.calls and not s.answers and not s.returning and not s.queued \
            and not any(isinstance(e, dict) and isinstance(e.get("switch"), dict) for e in s.lock.values()) \
            and self.quiet(ctx) and not any(ctx.view.unread(e) for e in ctx.view.endpoints)

    @state(Control.IDLE)
    def idle(self, ctx: TransitionContext[ConfiguratorState]):
        """Waits for: ``run`` (its handler records it), ``Stop``. Sends: nothing but K's (a refused ``run``'s end back).
        Next: SELECT with the run accepted; ENDING if stopped first (A6); else IDLE."""
        s = ctx.state
        if self.stop_asked(ctx):
            s.stopping = True
        self.upkeep(ctx)
        if s.run is not None and not s.stopping:
            return self.accept(ctx)
        if s.run is not None:               # stopped in the same turn: refused ``ending``, its end back (by K)
            s.returning.append(Returning(s.run, s.ends["root"], "ending"))
            s.run, s.run_end, s.ends = None, None, {}
            self.upkeep(ctx)
        if self.can_end(ctx):
            ctx.enter(Control.ENDING)

    def accept(self, ctx: TransitionContext[ConfiguratorState]):
        """The recorded ``run`` taken: its plan, lock and namespace committed; running."""
        s = ctx.state
        assert s.run is not None  # recorded by start
        req = s.run.req
        lock = req.get("lock")
        s.plan = req["plan"]
        s.steps = {st["id"]: Step() for st in s.plan}
        s.lock = lock if isinstance(lock, dict) else {}
        s.namespace = s.namespace or (req["namespace"] if isinstance(req.get("namespace"), str) else "")
        s.changes = [{"op": "run", "package": n, "out": P.ok(), "entry": [{"version": e.get("version"), "digest": e.get("digest")}]}
                     for n, e in sorted(s.lock.items()) if isinstance(e, dict)]     # the run's lock, for retention (C4)
        s.phase = Phase.RUNNING
        ctx.enter(Control.SELECT)

    @state(Control.SELECT)
    def select(self, ctx: TransitionContext[ConfiguratorState]):
        """Selector: K, then enters the first state that has work. Starts no request. Rests when none has work (steps
        out and nothing else; or after the run, nothing owed; or a switch past ``prepared`` waiting for ``advance``)."""
        s = ctx.state
        if self.stop_asked(ctx):
            s.stopping = True
        self.upkeep(ctx)
        waiting = [i for i, v in s.steps.items() if v.st == "waiting"]
        sent = any(v.st == "sent" for v in s.steps.values())
        if s.queued:
            return ctx.enter(Control.CHANGE)
        if s.run is not None and s.failed is None:
            if s.stopping and waiting:
                return ctx.enter(Control.FAIL_STEP)
            if self.ready(ctx):
                return ctx.enter(Control.SEND_STEPS)
            if waiting and not sent:
                return ctx.enter(Control.FAIL_STEP)
        if s.run is not None and s.failed is not None and any(
                v.st == "uncertain" and v.call_id is not None and v.resolver == "unasked" for v in s.steps.values()):
            return ctx.enter(Control.ASK_RESOLVERS)
        if s.run is not None and not s.calls and (s.failed is not None or not waiting):
            return ctx.enter(Control.ANSWER_RUN)
        if s.run is None and s.stopping and self.prepared(s):
            return ctx.enter(Control.ABANDON)
        if self.can_end(ctx):
            return ctx.enter(Control.ENDING)

    @state(Control.CHANGE)
    def decide_changes(self, ctx: TransitionContext[ConfiguratorState]):
        """Waits for: ``queued`` (the change handler). Decides each change in the order read, on the committed lock:
        while stopping only one finishing a change in progress (A5), else ``ending``. Sends: its answer, recorded; one
        change a commit. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        while s.queued:
            job = s.queued.pop(0)
            out = P.refused("ending") if s.stopping and not finishing(s, job.req) else self.change_lock(s, job.req)
            s.record.append(Answer(job, out))
            self.reply(ctx, job, out)
            if s.queued:
                ctx.commit()
        ctx.enter(Control.SELECT)

    @state(Control.SEND_STEPS)
    def send_steps(self, ctx: TransitionContext[ConfiguratorState]):
        """Waits for: steps whose ``after`` are done and whose ends are owned. Sends: each such step's call or delivery,
        in plan order, one a commit (independent steps go out together). A step a delivery makes ready goes in the next
        SEND_STEPS. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        if s.run is not None and s.failed is None and not s.stopping:
            for i, step in enumerate(self.ready(ctx)):
                if i and not self.ready_now(ctx, step):
                    continue                # an end it names went with an earlier step
                if i:
                    ctx.commit()
                self.take(ctx, step)
        ctx.enter(Control.SELECT)

    @state(Control.FAIL_STEP)
    def fail_step(self, ctx: TransitionContext[ConfiguratorState]):
        """Waits for: stopping with a step waiting (A5), or a step waiting with none ready and none sent (``blocked``).
        Decides: the first waiting step fails ``ending`` or ``blocked``; the run is failing. Sends nothing. Next:
        SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        waiting = [i for i, v in s.steps.items() if v.st == "waiting"]
        sent = any(v.st == "sent" for v in s.steps.values())
        if s.run is not None and s.failed is None and waiting and (s.stopping or not sent and not self.ready(ctx)):
            s.failed, s.phase = waiting[0], Phase.FAILING
            s.steps[waiting[0]] = Step("failed", P.refused("ending" if s.stopping else "blocked"))
        ctx.enter(Control.SELECT)

    @state(Control.ASK_RESOLVERS)
    def ask_resolvers(self, ctx: TransitionContext[ConfiguratorState]):
        """Waits for: an uncertain step that named its call, with no resolver asked. Sends: ``resolver`` to each step's
        service, together, in one commit; a step whose end is not held gets none. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        for st in s.plan:
            step = s.steps[st["id"]]
            if step.st != "uncertain" or step.resolver != "unasked":
                continue
            to = s.ends.get(st["to"])
            if to is not None and self.there(ctx, to):
                self.call(ctx, to, {"op": "resolver", "calls": [step.call_id], "rights": ["check", "settle"]}, "resolver", st["id"])
                step.resolver = "asked"
            else:
                for u in s.unknown:
                    if u.step == st["id"]:
                        u.call_id = None
                step.call_id, step.resolver = None, "none"
        ctx.enter(Control.SELECT)

    @state(Control.ANSWER_RUN)
    def answer_run_state(self, ctx: TransitionContext[ConfiguratorState]):
        """Waits for: no call out, and every step done or the run failed (every resolver asked answered). Sends: the
        run's answer with every end held, in one commit. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        waiting = any(v.st == "waiting" for v in s.steps.values())
        if s.run is not None and not s.calls and (s.failed is not None or not waiting):
            self.answer_run(ctx, Phase.DONE if s.failed is None else Phase.FAILED)
        ctx.enter(Control.SELECT)

    @state(Control.ABANDON)
    def abandon(self, ctx: TransitionContext[ConfiguratorState]):
        """Waits for: stopping, no run, a switch still ``prepared`` (A5). Decides: each such switch abandoned, in one
        commit. Sends nothing. Next: SELECT."""
        s = ctx.state
        self.upkeep(ctx)
        if s.stopping and s.run is None:
            for name, sw in self.prepared(s):
                self.change_lock(s, {"op": "abandon", "package": name, "id": sw["id"]})
        ctx.enter(Control.SELECT)

    @state(Control.ENDING)
    def ending(self, ctx: TransitionContext[ConfiguratorState]):
        """Waits for: stopping, nothing under way or owed. Sends: every end, over itself. Next: ENDED; back to SELECT
        (IDLE before the run) if something came in meanwhile."""
        s = ctx.state
        self.upkeep(ctx)
        if not self.can_end(ctx):
            return ctx.enter(Control.IDLE if s.phase is Phase.IDLE else Control.SELECT)
        s.ends = {}
        s.phase = Phase.ENDED
        self.give_back(ctx)
        ctx.enter(Control.ENDED)

    @state(Control.ENDED)
    def ended(self, ctx: TransitionContext[ConfiguratorState]):
        """Waits for: no end in view. Then terminates."""
        if not ctx.view.endpoints:
            ctx.terminate()

    @staticmethod
    def prepared(s: ConfiguratorState) -> list[tuple[str, dict]]:
        """Each switch still ``prepared``, by package."""
        return [(name, e["switch"]) for name, e in sorted(s.lock.items()) if isinstance(e, dict)
                and isinstance(e.get("switch"), dict) and e["switch"].get("phase") == "prepared"]

    def ready(self, ctx: TransitionContext[ConfiguratorState]) -> list[dict]:
        """The waiting steps, in plan order, whose predecessors are done and whose ends are owned."""
        return [st for st in ctx.state.plan if self.ready_now(ctx, st)]

    def ready_now(self, ctx: TransitionContext[ConfiguratorState], st: dict) -> bool:
        s = ctx.state
        names = [st["to"], *([st["registry"]] if st.get("deliver") else [st["give"]] if st.get("give") else [])]
        return s.steps[st["id"]].st == "waiting" and all(s.steps[a].st == "done" for a in st.get("after", [])) \
            and all(ctx.owns(s.ends.get(n)) for n in names)

    def take(self, ctx: TransitionContext[ConfiguratorState], step):
        s, to = ctx.state, ctx.state.ends[step["to"]]
        if step.get("deliver"):
            new = ctx.duplicate(s.ends[step["registry"]])
            ctx.transfer(new, via=to)
            ctx.send(to, P.Env(P.ref(new)))
            s.steps[step["id"]] = Step("done", P.ok({"d": P.ref(new)}))
            return
        req = step["req"]
        if step.get("give"):
            gift = s.ends.pop(step["give"])
            req = {**req, "ep": P.ref(gift)}
            ctx.transfer(gift, via=to)
        s.steps[step["id"]] = Step("sent")
        self.call(ctx, to, req, "step", step["id"])

    def answer_run(self, ctx: TransitionContext[ConfiguratorState], phase):
        """The run has ended: its answer, and every end held goes back with it (§8.2 (6)), resolvers included; with its
        caller gone, each goes back to its own service (C-G9)."""
        s = ctx.state
        assert s.run is not None  # recorded by start; ANSWER_RUN checked it
        held = {n: e for n, e in s.ends.items() if ctx.owns(e)}
        root = held.pop("root", None)
        resolvers = [r for r in s.resolvers if ctx.owns(r.ep)]
        unknown = [{"call_id": u.call_id, "what": {"step": u.step, **u.what}} for u in s.unknown]
        n = Q.page(unknown, len(unknown), bounds.result() // 4) if unknown else 0
        result = {"phase": phase.value, "failed": s.failed, "steps": {i: v.st for i, v in s.steps.items()},
                  "left": {k: P.ref(e) for k, e in held.items()}, **({"ep": P.ref(root)} if root else {}),
                  **({"unknown": unknown[:n]} if unknown else {}),
                  **({"resolvers": [{"ep": P.ref(r.ep), "calls": r.calls} for r in resolvers]} if resolvers else {}),
                  **({"more": True} if n < len(unknown) else {})}
        there = self.there(ctx, s.run.via)
        for e in [*([root] if root else []), *held.values(), *(r.ep for r in resolvers)]:
            ctx.transfer(e, via=s.run.via if there else e)
        s.ends, s.resolvers, s.unknown = {}, [], []
        out = P.ok(result)
        self.reply(ctx, s.run, out)
        s.record.append(Answer(s.run, out))
        s.run = None
        s.phase = phase

    def closed(self, s, ends):
        super().closed(s, ends)
        s.record = [a for a in s.record if a.job.via not in ends]
        if s.manage in ends:
            s.manage = None
