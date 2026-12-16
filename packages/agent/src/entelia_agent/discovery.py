"""Environment and Discovery (docs/spec/agent.md §5.1, §5.3): the ends the Agent needs, the Model,
the registry's services, MCP tools and skills."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, Fragment, handle, transition
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.fragments import Answers, Caller

from . import harness
from .harness import limits
from .shared import CALLS, env_end, env_ready, fin, held, outstanding, prepared, ready


def wanted(s: Any) -> list[tuple[str, str]]:
    """``(registry name, kept as)`` of every end the Agent needs and has not asked for."""
    out: list[tuple[str, str]] = []
    src = s.model_source
    if "model" not in s.tools and s.failed is None:
        if src.get("mode") == "provision":
            out.append((src["provider"], src["provider"]))
        else:
            out.append((src.get("name", "model"), "model"))
    if fin(s, "list"):
        out += [(n, n) for n in harness.mcp_services(s) if f"mcp:{n}" not in s.boot]
    out += [(i["service"], i["service"]) for i in s.invocations.values() if i["st"] == "pending"]
    if any((i["st"] == "cred" and "authorize" in i) or i["st"] == "approve" for i in s.invocations.values()):
        # the user, to consent or approve
        out.append(("ui", "ui"))
    agents = harness.agents_provider(s)
    if agents is not None and any(x["st"] == "due" for x in s.subagents.values()):
        out.append((agents, agents))
    for x in s.subagents.values():  # the ends a subagent's own registry will hold (§5.7)
        if x["st"] in ("narrow", "narrowing", "derive", "deriving", "start"):
            out += [(n, n) for n in harness.child_services(s, x["allow"])]
    asked = {c["keep"] for c in outstanding(s, "lookup")}
    return [(n, k) for n, k in out if k not in s.tools and k not in s.missing and k not in asked]


WHY = 1000  # characters kept of why tools could not be listed
FRONT_MATTER = 4096  # bytes of a SKILL.md read for its front matter


class Discovery(Fragment):
    writes = ("member", "tools", "missing", "failed", "boot", "services", "mcp", "skill_index", "skills_more",
              "inbox", "turn", *CALLS)

    @transition(moves={"inbox": [("queued", "active")], "boot": [("done", ABSENT), ("failed", ABSENT)]},
                when=lambda g: g.state.closing is None and g.state.turn is None and ready(g) and g.state.failed is None
                and (n := next((e for e in g.state.inbox if e["st"] == "queued"), None)) is not None
                and n["req"]["op"] == "refresh")
    def refresh(self, tx: Any) -> None:
        """Rediscovery between turns (agent.md §5.3): the registry's listing, every MCP server's
        tools and the skills are read again by this subgraph's own rules, as at initialization;
        the ends already held stay. The refresh is the turn; no inference runs until InitReady."""
        s = tx.state
        e = next(e for e in s.inbox if e["st"] == "queued")
        e["st"] = "active"
        s.turn = {"msg": e["id"], "seq": s.next_seq, "calls": 0, "stopped": False, "end": None, "refresh": True}
        s.boot, s.services, s.mcp, s.skill_index, s.missing, s.skills_more = {}, {}, {}, [], {}, 0

    @transition(moves={"inbox": [("active", ABSENT)]},
                when=lambda g: g.state.turn is not None and g.state.turn.get("refresh") and g.state.turn["end"] is None
                and ready(g))
    def refreshed(self, tx: Any) -> None:
        s = tx.state
        t, s.turn = s.turn, None
        e = next(e for e in s.inbox if e["id"] == t["msg"])
        s.inbox.remove(e)
        Answers.reply(tx, e, P.ok({"services": sorted(s.services), "tools": sorted(harness.catalog(s)),
                                   "skills": sorted(k["name"] for k in s.skill_index)}))

    @transition(when=lambda g: g.state.failed is None and "workspace" not in g.state.tools and prepared(g.state)
                and any(e["st"] == "queued" for e in g.state.inbox))
    def no_workspace(self, tx: Any) -> None:
        """WorkspaceReady cannot hold: a message waits, and neither the creation nor a task gave a
        workspace (a parent's task brings its own): every message is refused."""
        tx.state.failed = "no workspace"

    @transition(when=lambda g: g.state.member is None and g.owns(env_end(g.state)))
    def join(self, tx: Any) -> None:
        """The member notice through the environment given at creation (SEL5.4)."""
        tx.state.member = "sent"
        tx.send(env_end(tx.state), P.Member())

    @transition(when=lambda g: env_ready(g) and bool(wanted(g.state)))
    def lookup(self, tx: Any) -> None:
        name, keep = wanted(tx.state)[0]
        Caller.send(tx, env_end(tx.state), {"op": "lookup", "name": name}, "lookup", name=name, keep=keep)

    @handle(P.Reply, when=Caller.replies("lookup"))
    def looked_up(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        end, keep = P.ep(P.ok_end(m.out)), call["keep"]
        if c.owns(end):
            s.tools[keep] = end
            return
        s.missing[keep] = P.outcome(m.out) if P.outcome(m.out) != "refused" else m.out["refused"]
        if keep == "model" or keep == s.model_source.get("provider"):
            s.failed = f"no model: {s.missing[keep]}"

    @transition(when=lambda g: g.state.model_source.get("mode") == "provision" and "model" not in g.state.tools
                and g.state.failed is None and held(g, g.state.model_source["provider"]) is not None
                and not outstanding(g.state, "env.model"))
    def provision_model(self, tx: Any) -> None:
        src = tx.state.model_source
        Caller.send(tx, held(tx, src["provider"]), {"op": "prov", "type": "std.model", "def": src["def"]}, "env.model")

    @handle(P.Reply, when=Caller.replies("env.model"))
    def model_provisioned(self, c: Any, m: P.Reply) -> None:
        Caller.take(c, m)
        end = P.ep(P.ok_end(m.out))
        if c.owns(end):
            c.state.tools["model"] = end
        else:
            c.state.failed = f"no model: {P.outcome(m.out)}"

    @transition(moves={"boot": [(ABSENT, "asked")]}, when=lambda g: env_ready(g) and "list" not in g.state.boot)
    def discover_services(self, tx: Any) -> None:
        tx.state.boot["list"] = {"st": "asked"}
        Caller.send(tx, env_end(tx.state), {"op": "list"}, "disc.list")

    @handle(P.Reply, when=Caller.replies("disc.list"), moves={"boot": [("asked", "done"), ("asked", "failed")]})
    def listed(self, c: Any, m: P.Reply) -> None:
        s = c.state
        Caller.take(c, m)
        entries = (m.out.get("ok") or {}).get("entries") if P.outcome(m.out) == "ok" else None
        if not isinstance(entries, list):
            s.boot["list"]["st"] = "failed"
            return
        s.services = {e[0]: e[1] for e in entries if isinstance(e, list) and len(e) == 2 and isinstance(e[0], str)
                      and isinstance(e[1], dict)}
        s.boot["list"]["st"] = "done"

    @transition(moves={"boot": [(ABSENT, "asked"), (ABSENT, "failed")]},
                when=lambda g: any(f"mcp:{n}" not in g.state.boot and (n in g.state.missing or held(g, n) is not None)
                                   for n in harness.mcp_services(g.state)))
    def discover_tools(self, tx: Any) -> None:
        """An MCP server's tools, from its own listing (SEL15). What could not be had is said in the
        Model's instructions (``harness.unlisted``)."""
        s = tx.state
        n = next(n for n in harness.mcp_services(s) if f"mcp:{n}" not in s.boot
                 and (n in s.missing or held(tx, n) is not None))
        if n in s.missing:
            s.boot[f"mcp:{n}"] = {"st": "failed", "why": f"no service: {s.missing[n]}"[:WHY]}
            return
        s.boot[f"mcp:{n}"] = {"st": "asked"}
        Caller.send(tx, held(tx, n), {"op": "list"}, "disc.mcp", svc=n)

    @handle(P.Reply, when=Caller.replies("disc.mcp"), moves={"boot": [("asked", "done"), ("asked", "failed")]})
    def tools_listed(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        tools = (m.out.get("ok") or {}).get("tools") if P.outcome(m.out) == "ok" else None
        step = s.boot[f"mcp:{call['svc']}"]
        if isinstance(tools, list) and bounds.size(s.mcp) + bounds.size(tools) <= 2 * bounds.result():
            s.mcp[call["svc"]] = tools
            step["st"] = "done"
            if isinstance(left := m.out["ok"].get("left_out"), dict) and left:
                step["why"] = ", ".join(f"{k if harness.NAME.match(k) else 'a tool'} ({v})" for k, v in sorted(left.items()))[:WHY]
        else:
            step["st"] = "failed"
            step["why"] = "too large" if isinstance(tools, list) or P.outcome(m.out) == "ok" \
                else str(m.out.get("refused") or P.outcome(m.out))[:WHY]

    @transition(moves={"boot": [(ABSENT, "asked"), (ABSENT, "failed")]},
                when=lambda g: bool(g.state.skills) and "skills" not in g.state.boot and env_ready(g))
    def discover_skills(self, tx: Any) -> None:
        """The principal's skills directory: names first; only each skill's front matter is read
        (progressive disclosure: the body is read when the Model loads the skill)."""
        s = tx.state
        ws = held(tx, "workspace")
        if ws is None:
            s.boot["skills"] = {"st": "failed"}
            return
        s.boot["skills"] = {"st": "asked"}
        Caller.send(tx, ws, {"op": "list", "path": s.skills}, "disc.skills")

    @handle(P.Reply, when=Caller.replies("disc.skills"),
            moves={"boot": [("asked", "done"), ("asked", "failed"), (ABSENT, "due")]})
    def skills_listed(self, c: Any, m: P.Reply) -> None:
        s = c.state
        Caller.take(c, m)
        names = (m.out.get("ok") or {}).get("names") if P.outcome(m.out) == "ok" else None
        if not isinstance(names, list):
            s.boot["skills"]["st"] = "failed"
            return
        valid = [n for n in names if isinstance(n, str) and harness.NAME.match(n)]
        cap = limits(s)["skills_indexed"]
        for n in valid[:cap]:
            s.boot[f"skill:{n}"] = {"st": "due"}
        s.skills_more = max(len(valid) - cap, 0)  # not ignored: listed as a count, found by skill__search
        s.boot["skills"]["st"] = "done"

    @transition(moves={"boot": [("due", "asked")]},
                when=lambda g: held(g, "workspace") is not None
                and any(k.startswith("skill:") and v["st"] == "due" for k, v in g.state.boot.items()))
    def read_skill(self, tx: Any) -> None:
        s = tx.state
        k = next(k for k, v in s.boot.items() if k.startswith("skill:") and v["st"] == "due")
        s.boot[k]["st"] = "asked"
        name = k[len("skill:"):]
        Caller.send(tx, held(tx, "workspace"), {"op": "read", "path": f"{s.skills.rstrip('/')}/{name}/SKILL.md",
                                               "length": FRONT_MATTER},
                    "disc.skill", skill=name)

    @handle(P.Reply, when=Caller.replies("disc.skill"), moves={"boot": [("asked", "done"), ("asked", "failed")]})
    def skill_read(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        text = (m.out.get("ok") or {}).get("text") if P.outcome(m.out) == "ok" else None
        meta = harness.front_matter(text) if isinstance(text, str) else None
        step = s.boot[f"skill:{call['skill']}"]
        if meta is None:
            step["st"] = "failed"
            return
        s.skill_index.append({"name": meta["name"], "description": meta["description"][:512], "path": call["req"]["path"]})
        step["st"] = "done"
