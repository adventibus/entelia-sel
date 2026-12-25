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

**Control.** ``idle → running → done``, or ``running → failing → failed``. A step goes ``waiting → sent → done |
failed``, ``waiting → done`` (a delivery) or ``waiting → failed`` (blocked), never back; it is ``sent`` exactly
while its call is outstanding (``check``). ``run`` enters ``running`` in the commit that reads it, so a second
one finds it taken.
"""

from __future__ import annotations

import enum
import json
from typing import Any

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, state
from entelia_std import protocol as P
from entelia_std.keyed import Job, Service, ServiceState


class Phase(enum.Enum):
    IDLE = "idle"
    RUNNING = "running"
    FAILING = "failing"                     # a step failed: no other is sent, and the sent ones are awaited
    DONE = "done"
    FAILED = "failed"


class Step(State):
    st: str = "waiting"                     # then sent, then done or failed; a step may be done or failed unsent
    out: dict | None = None


class ConfiguratorState(ServiceState):
    omit_defaults = (*ServiceState.omit_defaults, "namespace")
    format: int = 4
    phase: Phase = Phase.IDLE
    plan: list = []
    steps: dict[str, Step] = {}
    ends: dict[str, Endpoint] = {}          # by name: "root", and the ends answers gave, by step id
    run: Job | None = None                  # until it is answered
    failed: str | None = None               # the id of the step that failed the run
    lock: dict = {}                         # package -> its lock entry (entelia_std.lock), with ``switch`` while one is in progress
    changes: list = []                      # {op, package, out, entry?}: every change of the lock asked, in order
    generation: int = 0                     # raised by every change of the lock, the policy or a switch
    policy: dict = {"version": 0, "withdrawn": [], "log": [], "complete": 0, "acked": []}
    uninstalled: dict = {}                  # package -> its last entry
    namespace: str = ""                     # the system's, made at its bootstrap, fixed (external-effects.md X1)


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
        if not isinstance(v, int) or isinstance(v, bool) or not isinstance(providers, list) or not 0 <= v <= s.policy["version"]:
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
        if any(t in json.dumps(st.get("req", {})) for st in s.plan for t in types):
            return P.refused("in_plan")  # the system's own configuration needs it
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


MOVES = {"waiting": {"sent", "done", "failed"}, "sent": {"done", "failed"}}


class Configurator(Service[ConfiguratorState], StandardExecutor[ConfiguratorState]):
    type = "std.configurator"
    control_field = "phase"
    OPS = frozenset(OPS)

    def check(self, before, after):
        """A step is ``sent`` exactly while its call is outstanding, and only moves forward."""
        return super().check(before, after) and {c.about for c in after.calls.values()} == {i for i, v in after.steps.items() if v.st == "sent"} \
            and (before is None or not before.steps or before.steps.keys() == after.steps.keys() and all(
                v.st == before.steps[i].st or v.st in MOVES.get(before.steps[i].st, ()) for i, v in after.steps.items()))

    def needs(self, s):
        return super().needs(s) | set(s.ends.values()) | ({s.run.via} if s.run else set())

    # ---- what arrives -------------------------------------------------------------------------
    def asked(self, ctx: HandlerContext[ConfiguratorState], job):
        s, op = ctx.state, job.req["op"]
        if op == "run":
            return self.start(ctx, job)
        if op == "lock":
            out = P.ok({"lock": s.lock, "generation": s.generation, "policy": s.policy, "uninstalled": s.uninstalled})
        elif op == "namespace":
            out = P.ok({"namespace": s.namespace})
        elif op == "status":
            out = P.ok({"phase": s.phase.value, "steps": {i: v.to_value() for i, v in s.steps.items()}, "failed": s.failed})
        else:
            out = self.change_lock(s, job.req)
        self.answer_later(ctx, job, out)

    def start(self, ctx: HandlerContext[ConfiguratorState], job):
        s, req = ctx.state, job.req
        root = P.ep(req.get("ep"))
        why = "already_run" if s.phase != Phase.IDLE else "bad_plan" if plan_error(req.get("plan")) \
            else None if ctx.owns(root) else "no_admin_end"
        if why is not None:
            return self.answer_later(ctx, job, P.refused(why))
        assert root is not None  # owned, or why is set
        s.run, s.plan, s.ends = job, req["plan"], {"root": root}
        s.steps = {st["id"]: Step() for st in s.plan}
        s.lock = req["lock"] if isinstance(req.get("lock"), dict) else {}
        s.namespace = s.namespace or (req["namespace"] if isinstance(req.get("namespace"), str) else "")
        s.changes = [{"op": "run", "package": n, "out": P.ok(), "entry": [{"version": e.get("version"), "digest": e.get("digest")}]}
                     for n, e in sorted(s.lock.items()) if isinstance(e, dict)]     # the run's lock, for retention (C4)
        ctx.enter(Phase.RUNNING)

    def change_lock(self, s, req) -> dict:
        """A change of the lock, the policy or a switch, decided and made where it is read; every one asked is recorded."""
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
        s.changes = [*s.changes, change]
        return out

    def answered(self, ctx: HandlerContext[ConfiguratorState], key, call, out):
        s, id_ = ctx.state, call.about
        ok = P.outcome(out) == "ok"
        s.steps[id_] = Step("done" if ok else "failed", out)
        end = P.ep(P.ok_end(out))
        if ok and end is not None and ctx.owns(end):
            s.ends[id_] = end
            if next(st for st in s.plan if st["id"] == id_).get("pair") and ctx.owns(end.dual):
                s.ends[f"{id_}:peer"] = end.dual    # a channel to itself: both ends kept (C3)
        if not ok and s.failed is None:
            s.failed = id_
            ctx.enter(Phase.FAILING)

    # ---- what it does -------------------------------------------------------------------------
    @state(Phase.IDLE)
    def idle(self, ctx: TransitionContext[ConfiguratorState]):
        self.tend(ctx)

    @state(Phase.RUNNING)
    def running(self, ctx: TransitionContext[ConfiguratorState]):
        s = ctx.state
        while (step := self.ready(ctx)) is not None:    # one a commit
            self.take(ctx, step)
            ctx.commit()
        self.tend(ctx)
        left = [i for i, v in s.steps.items() if v.st == "waiting"]
        if any(v.st == "sent" for v in s.steps.values()):
            return
        if left:                            # nothing is under way, and nothing can go on
            s.failed, s.steps[left[0]] = left[0], Step("failed", P.refused("blocked"))
            return ctx.enter(Phase.FAILING)
        self.answer_run(ctx, Phase.DONE)

    @state(Phase.FAILING)
    def failing(self, ctx: TransitionContext[ConfiguratorState]):
        self.tend(ctx)
        if all(v.st != "sent" for v in ctx.state.steps.values()):
            self.answer_run(ctx, Phase.FAILED)

    @state(Phase.DONE)
    def done(self, ctx: TransitionContext[ConfiguratorState]):
        self.tend(ctx)

    @state(Phase.FAILED)
    def failed(self, ctx: TransitionContext[ConfiguratorState]):
        self.tend(ctx)

    def ready(self, ctx: TransitionContext[ConfiguratorState]) -> dict | None:
        """The first waiting step whose predecessors are done and whose ends are owned."""
        s = ctx.state
        for st in s.plan:
            names = [st["to"], *([st["registry"]] if st.get("deliver") else [st["give"]] if st.get("give") else [])]
            if s.steps[st["id"]].st == "waiting" and all(s.steps[a].st == "done" for a in st.get("after", [])) \
                    and all(ctx.owns(s.ends.get(n)) for n in names):
                return st
        return None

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
        """The run has ended: its answer, and every end held goes back with it (§8.2 (6))."""
        s = ctx.state
        assert s.run is not None  # set by start, before RUNNING
        held = {n: e for n, e in s.ends.items() if ctx.owns(e)}
        root = held.pop("root", None)
        result = {"phase": phase.value, "failed": s.failed, "steps": {i: v.st for i, v in s.steps.items()},
                  "left": {n: P.ref(e) for n, e in held.items()}, **({"ep": P.ref(root)} if root else {})}
        if self.there(ctx, s.run.via):
            for e in [*([root] if root else []), *held.values()]:
                ctx.transfer(e, via=s.run.via)
            s.ends = {}
        self.reply(ctx, s.run, P.ok(result))
        s.run = None
        ctx.enter(phase)
