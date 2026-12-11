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
"""

from __future__ import annotations

from typing import Any

from entelia import Endpoint, transition
from entelia_std import protocol as P
from entelia_std.base import Std, StdState, free


class ConfiguratorState(StdState):
    phase: str = "idle"  # idle, running, failing (draining sent steps), done, failed
    plan: list = []
    steps: dict = {}  # id → {"st": waiting | sent | done | failed, "out": answer}
    ends: dict[str, Endpoint] = {}  # by name: "root", and the ends answers gave, by step id
    run: dict | None = None  # the run call, until it is answered
    failed: str | None = None  # the id of the step that failed the run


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


def ended(g: Any) -> bool:
    """Every step done, or a failure with no sent step left unanswered."""
    s = g.state
    sts = [v["st"] for v in s.steps.values()]
    return (s.phase == "running" and all(st == "done" for st in sts)) or (s.phase == "failing" and "sent" not in sts)


def blocked(g: Any) -> bool:
    """Running, nothing sent and unanswered, nothing ready, and some step still waiting."""
    s = g.state
    sts = [v["st"] for v in s.steps.values()]
    return s.phase == "running" and "sent" not in sts and "waiting" in sts and ready(g) is None


class Configurator(Std):
    type = "std.configurator"
    State = ConfiguratorState
    uses_env = False

    def accept(self, c: Any, req: dict) -> str | None:
        if req["op"] == "status":
            return None
        if req["op"] != "run":
            return "unknown_op"
        if c.state.phase != "idle" or c.state.run is not None:
            return "already_run"
        return "bad_plan" if plan_error(req.get("plan")) else None

    def serve(self, tx: Any, job: dict) -> None:
        s, req = tx.state, job["req"]
        if req["op"] == "status":
            return self.answer(tx, job, P.ok({"phase": s.phase, "steps": s.steps, "failed": s.failed}))
        root = P.ep(req.get("ep"))
        if s.phase != "idle" or root is None or not tx.owns(root):
            return self.answer(tx, job, P.refused("no_admin_end"))
        s.ends = {"root": root}
        s.plan = req["plan"]
        s.steps = {st["id"]: {"st": "waiting", "out": None} for st in s.plan}
        s.phase, s.run = "running", job

    @transition(when=lambda g: free(g) and g.state.phase == "running" and ready(g) is not None)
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
        self.send_call(tx, to, req, step=st["id"])

    def on_reply(self, c: Any, call: dict, m: P.Reply) -> None:
        s, sid = c.state, call.get("step")
        if sid not in s.steps or s.steps[sid]["st"] != "sent":
            return
        if P.outcome(m.out) != "ok":
            s.steps[sid] = {"st": "failed", "out": m.out}
            if s.phase == "running":
                s.phase, s.failed = "failing", sid
            return
        s.steps[sid] = {"st": "done", "out": m.out}
        end = P.ep(P.ok_end(m.out))
        if end is not None and c.owns(end):
            s.ends[sid] = end

    @transition(when=lambda g: free(g) and blocked(g))
    def block(self, tx: Any) -> None:
        s = tx.state
        s.phase, s.failed = "failing", next(i for i, v in s.steps.items() if v["st"] == "waiting")
        s.steps[s.failed] = {"st": "failed", "out": P.refused("blocked")}

    @transition(when=lambda g: free(g) and g.state.run is not None and ended(g))
    def finish(self, tx: Any) -> None:
        """Answers ``run`` once it has ended, returning every end held (§8.2 (6))."""
        s = tx.state
        s.phase = "done" if s.phase == "running" else "failed"
        via = P.ep(s.run["via"])
        held = {n: e for n, e in s.ends.items() if tx.owns(e)}
        root = held.pop("root", None)
        result = {"phase": s.phase, "failed": s.failed, "steps": {i: v["st"] for i, v in s.steps.items()},
                  "left": {n: P.ref(e) for n, e in held.items()}}
        if root is not None:
            result["ep"] = P.ref(root)
        if tx.owns(via):
            for e in ([root] if root is not None else []) + list(held.values()):
                tx.xfer(e, via)
            s.ends = {}
        self.answer(tx, s.run, P.ok(result))
        s.run = None
