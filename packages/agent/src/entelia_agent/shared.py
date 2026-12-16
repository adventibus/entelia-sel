"""The Agent's shared reads and the transcript's events (docs/spec/agent.md §5): what every subgraph
reads, and the turn's end by Stop."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT
from entelia_std import bounds
from entelia_std import protocol as P

from . import harness
from .harness import limits

EV = [(ABSENT, "new"), (ABSENT, "none")]  # an event appended (archived later, or never: no home)
LIVE = ("approve", "pending", "cred", "sent", "delegated")
CALLS = ("ctr", "calls", "released", "owed")  # Caller also tracks what it may release


def env_end(s: Any) -> Any:
    return P.ep(P.env_ref(s.env)) if P.env_kind(s.env) == "endpoint" else None


def env_ready(g: Any) -> bool:
    """The environment is accepted and the member notice written (SEL5.4)."""
    return g.state.member == "sent" and g.owns(env_end(g.state))


def held(g: Any, name: str) -> Any:
    e = g.state.tools.get(name)
    return e if g.owns(e) else None


def fin(s: Any, step: str) -> bool:
    return s.boot.get(step, {}).get("st") in ("done", "failed")


def prepared(s: Any) -> bool:
    """EnvReady ∧ ModelReady ∧ DiscoveryReady: the member notice written, a Model end, the
    registry's listing, every MCP server's tools and the skills' front matter."""
    return ("model" in s.tools and s.member == "sent" and fin(s, "list")
            and all(fin(s, f"mcp:{n}") for n in harness.mcp_services(s))
            and (not s.skills or (fin(s, "skills") and all(fin(s, k) for k in s.boot if k.startswith("skill:")))))


def initialized(s: Any) -> bool:
    """``InitReady`` = EnvReady ∧ WorkspaceReady ∧ ModelReady ∧ DiscoveryReady, or initialization
    failed (then every message is refused): from state alone. WorkspaceReady's ownership is the
    LocalView's: ``ready``."""
    if s.failed is not None:
        return True
    return prepared(s) and "workspace" in s.tools


def ready(g: Any) -> bool:
    """``InitReady`` with the workspace end owned in the LocalView (a parent's transfer arrived)."""
    return initialized(g.state) and (g.state.failed is not None or held(g, "workspace") is not None)


def outstanding(s: Any, purpose: str, **tag: Any) -> list[dict]:
    return [c for c in s.calls if c["purpose"] == purpose and all(c.get(k) == v for k, v in tag.items())]


def append(s: Any, kind: str, **fields: Any) -> None:
    """A transcript event with a new identity ``seq``: archived when there is a home and a workspace,
    else held as it is (clipped) and never discarded. A result is kept up to ``bounds.answer``."""
    archived = bool(s.home) and "workspace" in s.tools
    e = {"seq": s.next_seq, "kind": kind, **fields, "arch": "new" if archived else "none"}
    if kind == "result" and not archived:
        e["content"] = harness.clip(e["content"], limits(s)["result_chars"])
    s.next_seq += 1
    s.events.append(e)


def result(s: Any, cid: str, out: Any) -> None:
    append(s, "result", cid=cid, content=harness.clip(out, bounds.answer()))


STARTED_KEPT = 32  # what calls started, kept to be stopped (the oldest forgotten beyond it)


def stop_started(s: Any, turn: int | None) -> None:
    """What calls of ``turn`` (``None``: any turn) started is stopped: for each, the call its
    operation's description names (``on_stop``), made as a call of its own (``stopping``: no
    Model call, its answer recorded only). An end already reached makes it a no-op."""
    for x in [x for x in s.started if turn is None or x["turn"] == turn]:
        s.started.remove(x)
        iid = f"i{s.next_inv}"
        s.next_inv += 1
        s.invocations[iid] = {"st": "pending", "cid": None, "turn": x["turn"], "service": x["service"], "req": x["req"],
                              "mcp": False, "digest": harness.effect_digest(x["service"], x["req"], None), "stopping": True}


def stop_turn(s: Any, why: str) -> bool:
    """The current turn ends: nothing new is invoked or inferred; calls already made are still
    observed (late replies recorded); what its calls started is stopped; subagents are told to
    stop. Whether a turn was running."""
    t = s.turn
    if t is None or t["end"] is not None:
        return False
    t.update(end=why, stopped=True)
    for i, inv in list(s.invocations.items()):
        if inv["turn"] == t["seq"] and inv["st"] in ("approve", "pending", "cred"):
            del s.invocations[i]
            result(s, inv["cid"], P.refused("stopped"))
    stop_started(s, t["seq"])
    for sub in s.subagents.values():
        sub["stop"] = True
    return True


def echo(c: Any) -> bool:
    """A message through the end a subagent returned to us: our own, sent before it ended."""
    return any(P.ep(sub.get("end")) is not None and P.ep(sub["end"]).dual == c.via for sub in c.state.subagents.values())


def call_of(*ops: str) -> Any:
    return lambda c, m: P.is_call(m) and m.req["op"] in ops and not echo(c)


def job(c: Any, m: Any) -> dict:
    return {"via": P.ref(c.via), "key": m.key, "req": m.req}


def turn_seq(s: Any) -> int:
    return s.turn["seq"] if s.turn is not None else -1


def busy(s: Any) -> bool:
    """Something of the current turn is outstanding: a tool call, an inference or a summary."""
    return any(i["st"] in LIVE and i["turn"] == turn_seq(s) for i in s.invocations.values()) \
        or bool(outstanding(s, "reasoning.infer")) or bool(outstanding(s, "ctx.summarize"))


def first_inv(g: Any, test: Any) -> str | None:
    return next((i for i, v in sorted(g.state.invocations.items(), key=lambda kv: int(kv[0][1:])) if test(v)), None)


def sub_where(g: Any, test: Any) -> str | None:
    return next((k for k, v in sorted(g.state.subagents.items()) if test(v)), None)
