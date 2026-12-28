"""Which committed fact is which of the contracts'. The checkers are written from the Lean statements and read
a state in one form; a type that keeps its state in another is shown to them here, field by field. Nothing is
judged here, and nothing is left out that a contract asks about."""

from __future__ import annotations

import json
from typing import Any, Callable


def _job(j: dict, **more: Any) -> dict:
    return {"via": j["via"], "key": j["key"], "req": j["req"], **more}


def _id(j: dict) -> str:
    return json.dumps([j["via"], j["key"]], sort_keys=True)


def _calls(x: dict, **more: Any) -> list[dict]:
    """The calls of a ``keyed.Service``; ``more``: what those of one purpose say besides."""
    return [{"via": c["to"], "key": int(k), "req": c["req"], "purpose": c["purpose"], **more.get(c["purpose"], lambda k, c: {})(k, c)}
            for k, c in x["calls"].items()]


def service(x: dict) -> dict:
    """What every ``keyed.Service`` has; its own fields stay as they are."""
    out = {**x, "calls": _calls(x), "answers": [_job(a["job"], out=a["out"]) for a in x["answers"]]}
    if "record" in x:  # of what was answered; a Tool's, which has intents, is shown by its own form
        out["record"] = [[a["job"]["via"], a["job"]["key"], a["job"]["req"], a["out"]] for a in x["record"]]
    return out


def registry(x: dict) -> dict:
    env = x["environment"]
    return {"D": [[n, e["end"], "dup"] for n, e in x["table"].items()],
            "desc": {n: e["desc"] for n, e in x["table"].items() if e["desc"] is not None},
            "admins": x["admins"], "members": x["members"], "mig": x["migration"], "env": {"endpoint": env} if env else None,
            "offers": [[o["mu"], o["member"], o["to"], _id(o["job"])] for o in x["offers"]],
            "consents": [[c["mu"], c["member"], c["to"], "sent" if c["sent"] else "due"] for c in x["consents"]],
            "work": [_job(j) for j in [*x["now"], *x["later"], *x["forwards"].values()]],
            "answers": [_job(a["job"], out=a["out"]) for a in x["answers"]],
            "calls": _calls(x, forward=lambda k, c: {"job": _id(x["forwards"][k])}),
            "unserved": [_job(j) for j in [*x["now"], *(a["job"] for a in x["upstream"])]]}


def _record(x: dict) -> list[dict]:
    """A ``record.Recorded``'s entries; ``x`` and ``n``: the commit of the intent."""
    return [_job(k["job"], st=k["st"], out=k["out"], **({"call_id": k["call_id"]} if k["call_id"] else {}),
                 **dict(zip(("x", "n"), k["made"])), **({"attached": k["given"]} if k["given"] else {})) for k in x["record"]]


def _pairs(m: dict) -> list[list]:
    return [[json.loads(e), v] for e, v in m.items()]


def tool(x: dict) -> dict:
    x = {"calls": {}, "answers": [], "record": [], "low": {}, **x}      # a third party's: its defaults are not known here
    return {**x, "calls": _calls(x), "answers": [_job(a["job"], out=a["out"]) for a in x["answers"]],
            "record": _record(x), "low": _pairs(x["low"])}


def auth(x: dict) -> dict:
    return {**tool(x), "bound": [[b["end"], b["principal"], *([b["resources"]] if b["resources"] is not None else [])]
                                 for b in x["bound"]]}


def auth_grants(x: dict) -> dict:
    """Format 5: an end's ``grants`` are shown by their resources (the scopes within them are the executor's own check)."""
    return {**tool(x), "bound": [[b["end"], b["principal"], *([[g["resource"] for g in b["grants"]]] if b["grants"] is not None else [])]
                                 for b in x["bound"]]}


def workspace(x: dict) -> dict:
    return {**tool(x), "scopes": [[s["end"], s["prefix"], s["mode"]] for s in x["scopes"]]}


def workspace5(x: dict) -> dict:
    """Format 5: the executor's class is committed (``effect_class``), and it has an ending."""
    return {**workspace(x), "effect": x["effect_class"], "closing": None if x["phase"] == "serving" else x["phase"]}


def workspace6(x: dict) -> dict:
    """Format 6: ending is ``stage`` (open, closing, handing) and the control state ``ENDED``."""
    closing = "ended" if x["step"] == "ENDED" else None if x["stage"] == "open" else x["stage"]
    return {**workspace(x), "effect": x["effect_class"], "closing": closing}


def sandbox6(x: dict) -> dict:
    """Format 6: it has ended in the control state ``ENDED``."""
    return sandbox({**x, "ended": x["step"] == "ENDED"})


def interaction4(x: dict) -> dict:
    """Formats 4 to 6: ``stopping`` and the control state ``ENDED`` say how far it has ended (format 5's expiries and
    Waits are the executor's own)."""
    return interaction({**x, "phase": "ended" if x["step"] == "ENDED" else "stopping" if x["stopping"] else "open"})


def sandbox(x: dict) -> dict:
    """Formats 4 and 5: the calls waiting for an attachment, and whether it has ended."""
    asked = {a["asked"]: _id(a["job"]) for a in x.get("attaching", [])}
    return {**tool(x), "calls": _calls(x, attach=lambda k, c: {"job": asked[int(k)]}), "closing": "ended" if x.get("ended") else None}


def interaction(x: dict) -> dict:
    iota = {_id(q): json.loads(e) for e, q in x["questions"].items()}
    return {**tool(x), "record": [{**r, "iota": iota.get(_id(r))} for r in _record(x)], "ids": [json.loads(e) for e in x["questions"]],
            "notices": [{"iota": n["iota"], "request": n["request"], "st": "queued", **n["said"]} for n in x["notices"]],
            "closing": None if x["phase"] == "open" else x["phase"]}


# What a ``keyed.Service`` leaves out when it is at its default (``omit_defaults``). The state of the format a type's code
# writes is read complete (``state_of``); one of an earlier format, in a retained history, is read as it was written.
KEYED = {"next_key": 0, "calls": {}, "links": {}, "answers": [], "strays": 0}


def sessions(x: dict) -> dict:
    x = {**KEYED, "making": {}, **x}
    return {**service(x), "sessions": {k: {f: v for f, v in s.items() if v is not None} for k, s in x["sessions"].items()}}


def user(x: dict) -> dict:
    """A request being made is ``deriving``; what the call for an end is for is the service it goes to. The session's registry is its
    environment; the end of its resolver goes with an effect, and the decisions of ``U`` are shown as an Agent's are."""
    x = {**KEYED, "effects": [], "untold": [], "fresh": [], "handovers": [], "leftovers": {}, **x}
    asked = {json.dumps(e, sort_keys=True): n for n, e in x["scoped"].items()}
    calls = [{"via": c["to"], "key": int(k), "req": c["req"], "purpose": c["purpose"],
              **({"request": c["about"]} if c["purpose"] in ("derive", "settings", "task", "conv", "file") else {}),
              **({"derive": asked.get(json.dumps(c["to"], sort_keys=True))} if c["purpose"] == "derive" else {})} for k, c in x["calls"].items()]
    return {**x, "calls": calls, "answers": [_job(a["job"], out=a["out"]) for a in x["answers"]],
            "requests": {k: {**r, "status": {"making": "deriving"}.get(r["status"], r["status"])} for k, r in x["requests"].items()},
            "delegations": [[d["to"], d["scope"]] for d in x["delegations"]],
            "lanes": {n: {**{f: v for f, v in ln.items() if f != "start"}, "from": ln["start"]} for n, ln in x["lanes"].items()},
            "env": {"endpoint": x["r"]} if x["r"] else None, "ending": x["phase"] != "open",
            "member": "left" if x["phase"] not in ("open", "ending") else "sent" if x["joined"] else "due",
            "resolutions": [{"call_id": e["call_id"], "st": "refused" if e.get("unrecorded") else "decided", "resolution": e["decision"]} for e in x["effects"] if e.get("decision")]}


def user8(x: dict) -> dict:
    """Formats 8 and 9 (session.md B.5; 9 adds the control states ``INTAKE``, ``WITHDRAW``, ``DROP_LANES``, ``RECORD``, no
    field): no ``joined``; ``member`` is sent once the control state ``step`` has left ``JOIN``."""
    shown = user({**x, "joined": x["step"] != "JOIN"})
    del shown["joined"]
    return shown


def agent(x: dict) -> dict:
    """The message of the turn is the inbox's active one; work is an invocation; an effect's ``resolve`` and its decision
    are a resolution."""
    named = {"ctx.summarize": ("through", int), "effect.check": ("call_id", str),
             **dict.fromkeys(("tool.invoke", "tool.approve", "tool.authorize"), ("inv", str)), **dict.fromkeys(("dlg.task",), ("sub", str))}
    more = {p: lambda k, c, f=f, of=of: {f: of(c["about"])} for p, (f, of) in named.items()}
    turn, phase = x.get("turn"), x["phase"]
    return {**x, "calls": _calls({"calls": {}, **x}, **more),
            "answers": [_job(a["job"], out=a["out"]) for a in x.get("answers", [])],
            "inbox": [*([_job(turn["job"], st="active")] if turn else []), *(_job(j, st="queued") for j in x.get("inbox", []))],
            "turn": {k: turn[k] for k in ("seq", "end", "stopped")} if turn else None,
            "invocations": x.get("work", {}),
            "member": "sent" if x.get("joined") else "due", "closing": phase if phase in ("closing", "ended") else None,
            "resolutions": [{"call_id": u["call_id"], "st": "checking", "job": u["asked"]} if u.get("asked") else
                            {"call_id": u["call_id"], "st": "refused" if u.get("unrecorded") else "decided", "resolution": u["decision"]}
                            for u in x.get("uncertain", []) if u.get("asked") or u.get("decision")]}


AGENT5 = {"infer": "reasoning.infer", "summary": "ctx.summarize", "invoke": "tool.invoke", "approve": "tool.approve",
          "plan": "tool.approve", "authorize": "tool.authorize", "check": "effect.check", "helper": "dlg.task",
          "skill_body": "skill.load"}


def agent5(x: dict) -> dict:
    """Format 5 (agent.md Part II) read as the checkers read the Agent: a call's purpose by its ``pending`` entry, the work
    it is for as its invocation; a ``task`` answered last (B3) is the turn until its last answer."""
    pending, compaction = x.get("pending", {}), x.get("compaction") or {}

    def call(k: str, c: dict) -> dict:
        p = pending.get(k) or pending.get(int(k)) or {}
        out = {"via": c["to"], "key": int(k), "req": c["req"], "purpose": AGENT5.get(c["purpose"], c["purpose"])}
        if p.get("work") is not None:
            out["sub" if c["purpose"] == "helper" else "inv"] = p["work"]
        if c["purpose"] == "summary" and compaction.get("id") == p.get("gen"):
            out["through"] = compaction.get("through")
        if c["purpose"] == "check":
            out["call_id"] = p.get("effect")
        return out
    turn, closer, phase = x.get("turn"), x.get("closer") or {}, x["phase"]
    if turn is not None:
        shown, active = {"seq": turn["seq"], "end": None, "stopped": bool(turn.get("stopped"))}, turn["job"]
    elif closer.get("task") is not None and not x.get("last_sent"):
        result = closer.get("result") or {}
        shown, active = {"seq": closer.get("seq"), "end": closer.get("text"), "stopped": result.get("status") == "stopped"}, closer["task"]
    else:
        shown, active = None, None
    return {**x, "calls": [call(k, c) for k, c in x.get("calls", {}).items()],
            "answers": [_job(a["job"], out=a["out"]) for a in x.get("answers", [])],
            "inbox": [*([_job(active, st="active")] if active else []), *(_job(j, st="queued") for j in x.get("inbox", []))],
            "turn": shown, "invocations": x.get("work", {}),
            "member": "sent" if x.get("joined") else "due", "closing": phase if phase in ("closing", "ended") else None,
            "resolutions": [{"call_id": u["call_id"], "st": "decided", "resolution": u["decision"]} if u.get("decision") else
                            {"call_id": u["call_id"], "st": "checking", "job": u["resolving"]}
                            for u in x.get("unsettled", []) if u.get("decision") or u.get("resolving")]}


def agent6(x: dict) -> dict:
    """Format 6 (agent.md Part II, one logical step per activation): as format 5, with the helper calls of CANCEL_WORK
    and CLOSE_HELPERS under their own purposes, and closing read from ``closer`` (the duty states run while closing).
    Formats 7 (its own Waits, ``pending[].sent``), 8 (``delegation``) and 9 (``slice_ms``) are read the same: what they add is no field the
    checkers read."""
    out = agent5(x)
    for c in out["calls"]:
        if c["purpose"] in ("helper_stop", "helper_close"):
            c["purpose"] = AGENT5["helper"]
    closing = x.get("closer") is not None and x.get("turn") is None and x.get("refresh") is None
    out["closing"] = "ended" if x["phase"] == "ended" else "closing" if closing or x["phase"] == "handover" else None
    return out


# What a ``Tool`` (``record.RecordState``, ``tool.ToolState``) leaves out when it is at its default.
# (A record entry is written whole; the target and request digest its intent keeps from 2026-12-28 (std.model 9,
# std.mcp 8, std.auth 9, std.workspace 9, std.sandbox 9, std.ui 6, acme.echo 6) are read by no form: the formats before
# are read the same.)
TOOL = {**KEYED, "work": [], "record": [], "low": {}, "resolvers": {}, "ledger_id": "", "ledger_seq": 0}
# And at the formats before tool.md's library (2026-12-28: std.model 5, std.mcp 6, std.auth 6, std.workspace 6, std.sandbox 6,
# acme.echo 4): the shared control field ``step`` and the adoption's wait, left out at their defaults too.
TOOL6 = {**TOOL, "step": "SERVE", "adopt_next": 0, "adopt_wait_ms": 60_000, "tick_ms": 5_000}
# And at the formats of the library's first own states (2026-12-28: std.workspace 7, std.sandbox 7): the adoption's Waits.
TOOL7 = {**TOOL, "step": "SERVE", "adopt_ms": 60_000, "adopt_next": 0, "waits": [], "wait_seq": 0, "last_spawn_ms": 0, "max_waits": 2}


def older(form: Callable[[dict], dict], left_out: dict) -> Callable[[dict], dict]:
    """The form of a superseded format, in a retained history: the fields that format's code left out at their defaults
    (its ``omit_defaults``) read as those defaults, then shown as the current form shows them. Only reading: nothing
    converts a state for a package."""
    return lambda x: form({**left_out, **x})


# By type and state format: a retained history may hold states of an earlier one. ``state_of`` completes only the format a
# type's code writes now; an earlier one is completed here with what its code left out.
FORMS: dict[tuple[str, object], Callable[[dict], dict]] = {
    ("std.registry", 3): older(registry, KEYED), ("std.registry", 4): older(registry, KEYED), ("std.registry", 5): older(registry, KEYED),
    ("std.registry", 6): registry,
    ("std.provider", 3): older(service, {**KEYED, "provs": [], "passing": [], "record": [], "changes": [], "below": {}}),
    ("std.provider", 4): older(service, {**KEYED, "provs": [], "passing": [], "record": [], "changes": [], "below": {}, "next_id": 0}),
    ("std.provider", 5): older(service, {**KEYED, "provs": [], "passing": [], "record": [], "changes": [], "below": {}, "next_id": 0}),
    ("std.provider", 6): service,
    ("std.admin", 3): older(service, KEYED), ("std.admin", 4): older(service, KEYED), ("std.admin", 5): older(service, KEYED),
    ("std.admin", 6): service,
    ("std.configurator", 4): older(service, {**KEYED, "namespace": ""}),
    ("std.configurator", 5): older(service, {**KEYED, "namespace": "", "run_end": None, "stopping": False, "record": [],
                                             "returning": [], "unknown": [], "resolvers": []}),
    ("std.configurator", 6): service,
    ("std.model", 3): older(tool, TOOL), ("std.model", 4): older(tool, TOOL), ("std.model", 5): older(tool, TOOL6),
    ("std.model", 6): older(tool, {**TOOL, "step": "SERVE", "adopt_ms": 60_000, "adopt_next": 0, "waits": [], "wait_seq": 0,
                                   "last_spawn_ms": 0, "max_waits": 2, "retrying": [], "stopping": False}),
    ("std.model", 7): tool, ("std.model", 8): tool, ("std.model", 9): tool,
    ("std.mcp", 4): older(tool, TOOL), ("std.mcp", 5): older(tool, TOOL), ("std.mcp", 6): older(tool, TOOL6), ("std.mcp", 7): tool, ("std.mcp", 8): tool,
    ("std.auth", 4): older(auth, TOOL), ("std.auth", 5): older(auth_grants, TOOL), ("std.auth", 6): older(auth_grants, TOOL6),
    ("std.auth", 7): older(auth_grants, TOOL), ("std.auth", 8): auth_grants, ("std.auth", 9): auth_grants,
    ("std.workspace", 4): older(workspace, TOOL), ("std.workspace", 5): older(workspace5, TOOL),
    ("std.workspace", 6): older(workspace6, TOOL6), ("std.workspace", 7): older(workspace6, TOOL7),
    ("std.workspace", 8): workspace6, ("std.workspace", 9): workspace6,
    ("std.sandbox", 4): older(sandbox, {**TOOL, "runtime": None, "attaching": [], "ended": False}),
    ("std.sandbox", 5): older(sandbox, {**TOOL, "attaching": [], "ended": False}),
    ("std.sandbox", 6): older(sandbox6, {**TOOL6, "step": "CHECK", "attaching": [], "ends": {}, "returns": [], "commands": {},
                                         "binding": None, "retry_at": 0, "effect_deadline_ms": None}),
    ("std.sandbox", 7): older(sandbox6, {**TOOL7, "step": "CHECK", "attaching": [], "ends": {}, "returns": [], "commands": {},
                                         "binding": None, "retry_at": 0, "effect_deadline_ms": None}),
    ("std.sandbox", 8): sandbox6, ("std.sandbox", 9): sandbox6,
    ("std.ui", 3): older(interaction, {**KEYED, "work": [], "record": [], "low": {}, "questions": {}, "notices": [], "phase": "open"}),
    ("std.ui", 4): older(interaction4, {**KEYED, "work": [], "record": [], "low": {}, "questions": {}, "notices": [], "step": "SERVE",
                                        "stopping": False}),
    ("std.ui", 5): interaction4, ("std.ui", 6): interaction4, ("std.sessions", 3): sessions, ("std.sessions", 4): sessions, ("std.sessions", 5): sessions, ("std.sessions", 6): sessions,
    ("std.session", 4): user, ("std.session", 5): user, ("std.session", 6): user, ("std.session", 7): user, ("std.session", 8): user8,
    ("std.session", 9): user8,
    ("std.agent", 4): agent, ("std.agent", 5): agent5, ("std.agent", 6): agent6,
    ("std.agent", 7): agent6, ("std.agent", 8): agent6, ("std.agent", 9): agent6, ("acme.echo", 3): older(tool, TOOL), ("acme.echo", 4): older(tool, TOOL6), ("acme.echo", 5): tool, ("acme.echo", 6): tool}


def shown(type_: str, state: Any) -> Any:
    form = FORMS.get((type_, state.get("format"))) if isinstance(state, dict) else None
    return state if form is None else form(state)
