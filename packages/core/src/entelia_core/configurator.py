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
carries as ``ep``. A step ``{"id", "deliver": true, "to", "registry"}`` delivers an environment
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
``namespace`` (read) answers it, and sets it in a system bootstrapped before there was one.

**The package lock** (proposals/package-lifecycle.md §1; ``entelia_std.lock``). ``run`` may carry
``lock``: one entry per package, ``{name, version, digest, types, ops}``. It is committed with the
run, and Workers given its export host only those packages. ``lock`` (read) answers it.
``upgrade {package, manifest, digest}`` replaces a package's entry only if the new manifest is
compatible (``lock.incompatible``: every type kept and its locked state version accepted, every
operation kept and its input schema not narrowed). ``withdraw {package}`` marks the entry withdrawn:
providers refuse new executors of its types (``withdrawn``), existing ones keep serving; ``allow``
undoes it (directive F.2 #8). ``uninstall {package, executors}`` removes an entry only once it is
withdrawn, no step of the plan names one of its types, and the caller found no executor of them
(``executors``: the count the operator read from the Engine after the withdrawal, when no new one
can appear; recorded as given). Every change is recorded in
``changes``, refusals included.

**Construction** (construction-review.md R3; sdk.md §7.5): the control is ``phase``, with the
graph ``idle → running → done`` and ``running → failing → failed``. Each step is a keyed machine
over ``st``, with the edges ``waiting → sent → done | failed``, ``waiting → done`` (an environment
delivery) and ``waiting → failed`` (blocked). The handlers observe: a ``run`` admitted in ``idle``
starts the run in that same step (the reservation: a second ``run`` sees ``running`` and is
refused); a step's reply is read only as the answer to its own call. The transitions act: send a
step, block, finish. Answers decided by handlers go out through ``Server`` (``Answers``); replies through
``Caller``; malformed messages are counted by ``Invalid``.
"""

from __future__ import annotations

import json
from typing import Any

from entelia import ABSENT, OWN, Endpoint, Keyed, handle, invariant, transition
from entelia_std import protocol as P
from entelia_std.base import Standard, StdState
from entelia_std.fragments import Answers, Caller, Invalid, Server

class ConfiguratorState(StdState):
    omit_defaults = (*StdState.omit_defaults, "namespace")
    phase: str = "idle"  # idle, running, failing (draining sent steps), done, failed
    plan: list = []
    steps: dict = {}  # id → {"st": waiting | sent | done | failed, "out": answer}
    ends: dict[str, Endpoint] = {}  # by name: "root", and the ends answers gave, by step id
    run: dict | None = None  # the run call, until it is answered
    failed: str | None = None  # the id of the step that failed the run
    lock: dict = {}  # package → its lock entry (entelia_std.lock)
    namespace: str = ""  # the system's namespace, made at its bootstrap, fixed (external-effects.md X1)
    changes: list = []  # {op, package, out}: every upgrade and uninstall asked, in order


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
                or not isinstance(st.get("give", ""), str):
            return True
        ids.add(st["id"])
    return not all(a in ids for st in plan for a in st.get("after", []))


def ready(g: Any) -> dict | None:
    """The first waiting step whose predecessors are done and whose ends are owned."""
    s = g.state
    for st in s.plan:
        if s.steps[st["id"]]["st"] != "waiting" or any(s.steps[a]["st"] != "done" for a in st.get("after", [])):
            continue
        names = [st["to"], st["registry"]] if st.get("deliver") else [st["to"], *([st["give"]] if st.get("give") else [])]
        if all(n in s.ends and g.owns(s.ends[n]) for n in names):
            return st
    return None


def all_done(g: Any) -> bool:
    return bool(g.state.steps) and all(v["st"] == "done" for v in g.state.steps.values())


def drained(g: Any) -> bool:
    """No sent step left unanswered."""
    return all(v["st"] != "sent" for v in g.state.steps.values())


def blocked(g: Any) -> bool:
    """Nothing sent and unanswered, nothing ready, and some step still waiting."""
    sts = [v["st"] for v in g.state.steps.values()]
    return "sent" not in sts and "waiting" in sts and ready(g) is None


def run_refusal(c: Any, req: dict) -> str | None:
    """Why ``run`` cannot start now, or ``None``."""
    if c.state.phase != "idle" or c.state.run is not None:
        return "already_run"
    if plan_error(req.get("plan")):
        return "bad_plan"
    root = P.ep(req.get("ep"))
    return None if root is not None and c.owns(root) else "no_admin_end"


def is_op(op: str) -> Any:
    return lambda c, m: P.is_call(m) and m.req["op"] == op


OPS = {"run", "status", "lock", "namespace", "upgrade", "uninstall", "withdraw", "allow"}


def lock_change(s: ConfiguratorState, req: dict) -> tuple[dict, dict | None]:
    """The answer to an ``upgrade`` or ``uninstall``, and the lock entry it sets (None: removed;
    the answer refused: nothing changes)."""
    from entelia_std import lock as L
    name = req.get("package")
    locked = s.lock.get(name) if isinstance(name, str) else None
    if locked is None:
        return P.refused("not_locked"), locked
    if req["op"] in ("withdraw", "allow"):  # F.2 #8: provisioning only; nothing is ended or removed
        return P.ok({"withdrawn" if req["op"] == "withdraw" else "allowed": name}), \
            {**locked, "withdrawn": req["op"] == "withdraw"}
    if req["op"] == "uninstall":
        if not locked.get("withdrawn"):  # withdrawn first: no new executor while the count is read
            return P.refused("not_withdrawn"), locked
        if req.get("executors") != 0:
            return P.refused("in_use"), locked
        types = set(locked["types"])
        if any(t in json.dumps(st.get("req", {})) for st in s.plan for t in types):
            return P.refused("in_plan"), locked
        return P.ok({"uninstalled": name}), None
    manifest, digest = req.get("manifest"), req.get("digest")
    if not isinstance(manifest, dict) or not isinstance(digest, str):
        return P.refused("bad_request"), locked
    try:
        why = L.incompatible(locked, manifest)
        new = L.entry(manifest, digest)
    except (KeyError, TypeError, AttributeError):
        return P.refused("bad_manifest"), locked
    if why is not None:
        return P.refused(f"incompatible: {why}"), locked
    if locked.get("withdrawn"):  # an upgrade does not allow provisioning again
        new = {**new, "withdrawn": True}
    return P.ok({"upgraded": name, "version": new["version"]}), new
STEP_EDGES = {"steps": [("waiting", "sent"), ("waiting", "done")]}


class Configurator(Standard):
    type = "std.configurator"
    State = ConfiguratorState
    uses_env = False
    INIT = ()  # one initial state: idle, no plan

    control = "phase"
    keyed = (Keyed("steps", status="st"),)
    fragments = (Server(OPS), OWN, Caller, Invalid)

    @invariant
    def sent_steps_are_outstanding(self, s: ConfiguratorState) -> bool:
        """A step is ``sent`` exactly while its call is outstanding."""
        return {k["step"] for k in s.calls if k.get("purpose") == "step"} == \
            {i for i, v in s.steps.items() if v["st"] == "sent"}

    # ---- observations -----------------------------------------------------------------------

    @handle(P.Call, source="idle", target="running", moves={"steps": [(ABSENT, "waiting")]},
            when=lambda c, m: is_op("run")(c, m) and run_refusal(c, m.req) is None)
    def start(self, c: Any, m: P.Call) -> None:
        """Admits ``run`` and reserves the run in the same step."""
        s = c.state
        s.ends = {"root": P.ep(m.req["ep"])}
        s.plan = m.req["plan"]
        s.steps = {st["id"]: {"st": "waiting", "out": None} for st in s.plan}
        s.run = {"via": P.ref(c.via), "key": m.key, "req": m.req}
        s.lock = m.req.get("lock") if isinstance(m.req.get("lock"), dict) else {}
        if not s.namespace and isinstance(m.req.get("namespace"), str):
            s.namespace = m.req["namespace"]

    @handle(P.Call, when=lambda c, m: is_op("run")(c, m) and run_refusal(c, m.req) is not None)
    def refuse_run(self, c: Any, m: P.Call) -> None:
        Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused(run_refusal(c, m.req)))

    @handle(P.Call, when=is_op("lock"))
    def read_lock(self, c: Any, m: P.Call) -> None:
        Answers.queue(c, P.ref(c.via), m.key, m.req, P.ok({"lock": c.state.lock}))

    @handle(P.Call, when=is_op("namespace"))
    def name_system(self, c: Any, m: P.Call) -> None:
        """Answers the namespace. A system bootstrapped without one is given ``set``, once."""
        s, new = c.state, m.req.get("set")
        if not s.namespace and isinstance(new, str) and new:
            s.namespace = new
        Answers.queue(c, P.ref(c.via), m.key, m.req, P.ok({"namespace": s.namespace}))

    @handle(P.Call, when=lambda c, m: any(is_op(o)(c, m) for o in ("upgrade", "uninstall", "withdraw", "allow")))
    def change_lock(self, c: Any, m: P.Call) -> None:
        """An upgrade or uninstall, decided and committed in this step (never undone)."""
        s = c.state
        out, entry = lock_change(s, m.req)
        if P.outcome(out) == "ok":
            if entry is None:
                s.lock = {k: v for k, v in s.lock.items() if k != m.req["package"]}
            else:
                s.lock = {**s.lock, m.req["package"]: entry}
        s.changes = [*s.changes, {"op": m.req["op"], "package": m.req.get("package"), "out": out}]
        Answers.queue(c, P.ref(c.via), m.key, m.req, out)

    @handle(P.Call, when=is_op("status"))
    def status(self, c: Any, m: P.Call) -> None:
        s = c.state
        Answers.queue(c, P.ref(c.via), m.key, m.req, P.ok({"phase": s.phase, "steps": s.steps, "failed": s.failed}))

    @handle(P.Reply, moves={"steps": [("sent", "done")]},
            when=Caller.replies("step", lambda c, call, m: P.outcome(m.out) == "ok"))
    def step_done(self, c: Any, m: P.Reply) -> None:
        s, sid = c.state, Caller.take(c, m)["step"]
        s.steps[sid] = {"st": "done", "out": m.out}
        end = P.ep(P.ok_end(m.out))
        if end is not None and c.owns(end):
            s.ends[sid] = end

    @handle(P.Reply, source="running", target="failing", moves={"steps": [("sent", "failed")]},
            when=Caller.replies("step", lambda c, call, m: P.outcome(m.out) != "ok"))
    def step_failed(self, c: Any, m: P.Reply) -> None:
        """The first failure: no further step is sent."""
        s, sid = c.state, Caller.take(c, m)["step"]
        s.steps[sid] = {"st": "failed", "out": m.out}
        s.failed = sid

    @handle(P.Reply, source="failing", moves={"steps": [("sent", "failed")]},
            when=Caller.replies("step", lambda c, call, m: P.outcome(m.out) != "ok"))
    def another_failed(self, c: Any, m: P.Reply) -> None:
        sid = Caller.take(c, m)["step"]
        c.state.steps[sid] = {"st": "failed", "out": m.out}

    # ---- operations -------------------------------------------------------------------------

    @transition(source="running", moves=STEP_EDGES, when=lambda g: ready(g) is not None)
    def send_step(self, tx: Any) -> None:
        s = tx.state
        st = ready(tx)
        to = s.ends[st["to"]]
        if st.get("deliver"):
            d = tx.dup(s.ends[st["registry"]])
            tx.xfer(d, to)
            tx.send(to, P.Env(P.ref(d)))
            s.steps[st["id"]] = {"st": "done", "out": P.ok({"d": P.ref(d)})}
            return
        req = st["req"]
        if st.get("give"):
            give = s.ends.pop(st["give"])
            req = {**req, "ep": P.ref(give)}
            tx.xfer(give, to)
        s.steps[st["id"]] = {"st": "sent", "out": None}
        Caller.send(tx, to, req, "step", step=st["id"])

    @transition(source="running", target="failing", moves={"steps": [("waiting", "failed")]}, when=blocked)
    def block(self, tx: Any) -> None:
        s = tx.state
        s.failed = next(i for i, v in s.steps.items() if v["st"] == "waiting")
        s.steps[s.failed] = {"st": "failed", "out": P.refused("blocked")}

    @transition(source="running", target="done", when=all_done)
    def finish(self, tx: Any) -> None:
        self.answer_run(tx)

    @transition(source="failing", target="failed", when=drained)
    def finish_failed(self, tx: Any) -> None:
        self.answer_run(tx)

    def answer_run(self, tx: Any) -> None:
        """Answers ``run`` once it has ended, returning every end held (§8.2 (6)). The phase is
        the rule's target, set by the SDK after this body."""
        s = tx.state
        phase = "done" if s.phase == "running" else "failed"
        via = P.ep(s.run["via"])
        held = {n: e for n, e in s.ends.items() if tx.owns(e)}
        root = held.pop("root", None)
        result = {"phase": phase, "failed": s.failed, "steps": {i: v["st"] for i, v in s.steps.items()},
                  "left": {n: P.ref(e) for n, e in held.items()}}
        if root is not None:
            result["ep"] = P.ref(root)
        if tx.owns(via):
            for e in ([root] if root is not None else []) + list(held.values()):
                tx.xfer(e, via)
            s.ends = {}
        Answers.reply(tx, s.run, P.ok(result))
