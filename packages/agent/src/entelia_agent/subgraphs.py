"""The General Agent's subgraphs (docs/spec/agent.md §5): each an SDK ``Fragment`` with its own
write scope, never an executor kind, a dispatcher or a workflow engine. Handlers consume
observations (a reply matched by end and key, any order); transitions perform channel operations.
Every call goes through ``Caller`` with a purpose naming the subgraph its reply is for."""

from __future__ import annotations

import json
from typing import Any

from entelia import ABSENT, Fragment, handle, transition
from entelia_std import protocol as P
from entelia_std.base import job_id
from entelia_std.fragments import Answers, Caller

from . import harness
from .harness import limits

EV = [(ABSENT, "new"), (ABSENT, "none")]  # an event appended (archived later, or never: no home)
LIVE = ("approve", "pending", "cred", "sent", "delegated")
CALLS = ("ctr", "calls", "released")  # Caller.send also tracks the release bound


# ---- shared reads --------------------------------------------------------------------------------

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
    else held as it is (clipped) and never discarded."""
    archived = bool(s.home) and "workspace" in s.tools
    e = {"seq": s.next_seq, "kind": kind, **fields, "arch": "new" if archived else "none"}
    if kind == "result" and not archived:
        e["content"] = harness.clip(e["content"], limits(s)["result_chars"])
    s.next_seq += 1
    s.events.append(e)


def result(s: Any, cid: str, out: Any) -> None:
    append(s, "result", cid=cid, content=out)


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


# ---- Conversation (§5.2) ------------------------------------------------------------------------------

class Conversation(Fragment):
    writes = ("inbox", "turn", "events", "next_seq", "invocations", "subagents", "closing", "closer", "once",
              "tools", "descs", "allow", "uncertain", "answers", "started", "next_inv")

    @handle(P.Call, when=call_of("message", "task"), moves={"inbox": [(ABSENT, "queued")]})
    def take_message(self, c: Any, m: P.Call) -> None:
        """Queued, served in arrival order one turn at a time; refused while closing. A ``task``
        makes the conversation one-shot; a parent's task also gives the ends it transferred with it."""
        s, j = c.state, job(c, m)
        ident = job_id(j)
        if not isinstance(m.req.get("text"), str) or any(e["id"] == ident for e in s.inbox):
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("bad_request"))
        if s.closing is not None:
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("closed"))
        lim = limits(s)
        if len(m.req["text"]) > lim["message_chars"]:
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("too_long"))
        if sum(e["st"] == "queued" for e in s.inbox) >= lim["inbox"]:  # backpressure
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("busy"))
        if m.req["op"] == "task":
            s.once = True
            given = m.req.get("tools") if isinstance(m.req.get("tools"), dict) else {}
            for name, r in given.items():
                if isinstance(name, str) and c.owns(P.ep(r)):
                    s.tools[name] = P.ep(r)
            if isinstance(m.req.get("descs"), dict):
                s.descs = {**s.descs, **{k: v for k, v in m.req["descs"].items() if isinstance(v, dict)}}
            if isinstance(m.req.get("allow"), list):
                s.allow = [n for n in m.req["allow"] if isinstance(n, str)]
        s.inbox.append({**j, "id": ident, "st": "queued"})

    @handle(P.Call, when=call_of("stop"), moves={"invocations": [("approve", ABSENT), ("pending", ABSENT), ("cred", ABSENT),
                                                                  (ABSENT, "pending")], "events": EV})
    def take_stop(self, c: Any, m: P.Call) -> None:
        stopped = stop_turn(c.state, "stopped")
        Answers.queue(c, P.ref(c.via), m.key, m.req, P.ok({"stopped": stopped}))

    @handle(P.Call, when=call_of("close"), moves={"invocations": [("approve", ABSENT), ("pending", ABSENT), ("cred", ABSENT),
                                                                   (ABSENT, "pending")], "events": EV})
    def take_close(self, c: Any, m: P.Call) -> None:
        """Answered when the Agent has returned everything it holds (Ending)."""
        s = c.state
        if s.closing is not None:
            return Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused("closing"))
        s.closing, s.closer = "stopping", job(c, m)
        stop_turn(s, "closed")
        stop_started(s, None)  # the conversation ends: whatever is still started, of any turn

    @handle(P.Call, when=call_of("refresh"), moves={"inbox": [(ABSENT, "queued")]})
    def take_refresh(self, c: Any, m: P.Call) -> None:
        """Rediscovery (agent.md §5.3), queued like a message and served between turns."""
        s, j = c.state, job(c, m)
        ident = job_id(j)
        if any(e["id"] == ident for e in s.inbox) or s.closing is not None:
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("closed" if s.closing else "bad_request"))
        if sum(e["st"] == "queued" for e in s.inbox) >= limits(s)["inbox"]:
            return Answers.queue(c, j["via"], m.key, m.req, P.refused("busy"))
        s.inbox.append({**j, "id": ident, "st": "queued"})

    @transition(moves={"inbox": [("queued", "active"), ("queued", ABSENT)], "events": [*EV, ("failed", "new")]},
                when=lambda g: g.state.closing is None and g.state.turn is None and ready(g)
                and (n := next((e for e in g.state.inbox if e["st"] == "queued"), None)) is not None
                and (n["req"]["op"] != "refresh" or g.state.failed is not None))
    def start_turn(self, tx: Any) -> None:
        s = tx.state
        e = next(e for e in s.inbox if e["st"] == "queued")
        if s.failed is not None:
            s.inbox.remove(e)
            return Answers.reply(tx, e, P.refused(f"init_failed: {s.failed}"))
        for x in s.events:  # an archive the Workspace refused is tried again
            if x["arch"] == "failed":
                x["arch"] = "new"
        if harness.window(s) > 2 * limits(s)["context_chars"]:
            # nothing more can be held until archiving recovers and compaction frees the window
            s.inbox.remove(e)
            return Answers.reply(tx, e, P.refused("context_full"))
        e["st"] = "active"
        s.turn = {"msg": e["id"], "seq": s.next_seq, "calls": 0, "stopped": False, "end": None}
        append(s, "user", text=e["req"]["text"])

    @transition(moves={"inbox": [("active", ABSENT)], "events": EV},
                when=lambda g: g.state.turn is not None and g.state.turn["end"] is not None)
    def answer_turn(self, tx: Any) -> None:
        """The turn's answer: its final text or the reason it ended, and every effect answered
        ``uncertain`` not yet reported (production.md decision 1)."""
        s = tx.state
        t, s.turn = s.turn, None
        e = next(e for e in s.inbox if e["id"] == t["msg"])
        s.inbox.remove(e)
        unsure = [u for u in s.uncertain if not u["reported"]]
        for u in unsure:
            u["reported"] = True
        append(s, "answer", text=t["end"])
        out = {"text": t["end"]}
        if unsure:
            out["uncertain"] = [{"tool": u["service"], "req": u["req"]} for u in unsure]
        Answers.reply(tx, e, P.ok(out))
        if s.once and s.closing is None:
            s.closing = "stopping"


# ---- Environment and Discovery (§5.1, §5.3) ------------------------------------------------------------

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
        """An MCP server's tools, from its own listing (SEL15)."""
        s = tx.state
        n = next(n for n in harness.mcp_services(s) if f"mcp:{n}" not in s.boot
                 and (n in s.missing or held(tx, n) is not None))
        if n in s.missing:
            s.boot[f"mcp:{n}"] = {"st": "failed"}
            return
        s.boot[f"mcp:{n}"] = {"st": "asked"}
        Caller.send(tx, held(tx, n), {"op": "list"}, "disc.mcp", svc=n)

    @handle(P.Reply, when=Caller.replies("disc.mcp"), moves={"boot": [("asked", "done"), ("asked", "failed")]})
    def tools_listed(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        tools = (m.out.get("ok") or {}).get("tools") if P.outcome(m.out) == "ok" else None
        step = s.boot[f"mcp:{call['svc']}"]
        if isinstance(tools, list):
            s.mcp[call["svc"]] = tools
            step["st"] = "done"
        else:
            step["st"] = "failed"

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
        Caller.send(tx, held(tx, "workspace"), {"op": "read", "path": f"{s.skills.rstrip('/')}/{name}/SKILL.md"},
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


# ---- Context (§5.4) -------------------------------------------------------------------------------------

def crowded(s: Any) -> bool:
    """The window above its limit, or the complete request beyond the Model's budget."""
    return harness.window(s) > limits(s)["context_chars"] or not harness.fits(s)


def compactable(s: Any) -> bool:
    return crowded(s) and harness.cut(s) > 0 and s.compact_failed != turn_seq(s)


def turn_seq(s: Any) -> int:
    return s.turn["seq"] if s.turn is not None else -1


class Context(Fragment):
    writes = ("events", "summary", "summary_through", "archived_through", "compact_failed", "archive_head", *CALLS)

    @transition(moves={"events": [("new", "sent")]},
                when=lambda g: held(g, "workspace") is not None and any(e["arch"] == "new" for e in g.state.events))
    def archive(self, tx: Any) -> None:
        """The event, whole, as an immutable file (``harness.archived``): its name is its sequence
        and the digest of its content, which includes the digest before it; the committed state
        keeps the head of this execution's chain. Writing it again (a retry) writes the same bytes
        to the same path; after a restore, a different event of the same sequence has another name,
        so nothing archived is ever overwritten. The window keeps the event clipped."""
        s = tx.state
        e = next(e for e in s.events if e["arch"] == "new")
        path, text, s.archive_head = harness.archived(s.home, e, s.archive_head)
        Caller.send(tx, held(tx, "workspace"), {"op": "write", "path": path, "text": text, "exclusive": True}, "ctx.archive",
                    seq=e["seq"])
        e["arch"] = "sent"
        if e["kind"] == "result":
            e["content"] = harness.clip(e["content"], limits(s)["result_chars"])

    @handle(P.Reply, when=Caller.replies("ctx.archive"), moves={"events": [("sent", "acked"), ("sent", "failed")]})
    def archived(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        e = next(e for e in s.events if e["seq"] == call["seq"])
        e["arch"] = "acked" if P.outcome(m.out) == "ok" else "failed"
        for e in s.events:
            if e["seq"] == s.archived_through + 1 and e["arch"] == "acked":
                s.archived_through = e["seq"]

    @transition(when=lambda g: not outstanding(g.state, "ctx.summarize") and held(g, "model") is not None
                and compactable(g.state))
    def compact(self, tx: Any) -> None:
        """The oldest whole rounds, archived, summarized by the Model; removed when it answers."""
        s = tx.state
        gone = s.events[:harness.cut(s)]
        Caller.send(tx, held(tx, "model"), harness.summarize_request(s.summary, gone), "ctx.summarize",
                    through=gone[-1]["seq"])

    @handle(P.Reply, when=Caller.replies("ctx.summarize"), moves={"events": [("acked", ABSENT)]})
    def summarized(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        a = harness.answer(m.out)
        if "end" not in a or not a["end"] or P.outcome(m.out) != "ok":
            s.compact_failed = turn_seq(s)  # tried again at the next turn
            return
        lim = limits(s)["summary_chars"]
        s.summary = a["end"] if len(a["end"]) <= lim else a["end"][:lim] + " …(summary truncated)"
        s.events = [e for e in s.events if e["seq"] > call["through"]]
        s.summary_through = call["through"]


# ---- Reasoning and Invocation (§5.5, §5.6) ---------------------------------------------------------------

def busy(s: Any) -> bool:
    """Something of the current turn is outstanding: a tool call, an inference or a summary."""
    return any(i["st"] in LIVE and i["turn"] == turn_seq(s) for i in s.invocations.values()) \
        or bool(outstanding(s, "reasoning.infer")) or bool(outstanding(s, "ctx.summarize"))


def thinking(g: Any) -> bool:
    s = g.state
    return s.turn is not None and s.turn["end"] is None and not busy(s) and ready(g) and s.failed is None


def archiving(s: Any) -> bool:
    return any(e["arch"] == "sent" for e in s.events)


class Reasoning(Fragment):
    writes = ("turn", "events", "next_seq", "invocations", "subagents", "next_inv", *CALLS)

    @transition(when=lambda g: thinking(g) and not compactable(g.state)
                and not (crowded(g.state) and archiving(g.state)) and not harness.fits(g.state))
    def overflow(self, tx: Any) -> None:
        """The complete request cannot be brought within the Model's budget: the turn ends."""
        tx.state.turn["end"] = "the context is full"

    @transition(when=lambda g: thinking(g) and g.state.turn.get("infers", 0) >= limits(g.state)["turn_inferences"])
    def inference_limit(self, tx: Any) -> None:
        tx.state.turn["end"] = f"stopped after {limits(tx.state)['turn_inferences']} inference steps"

    @transition(when=lambda g: thinking(g) and held(g, "model") is not None and not compactable(g.state)
                and not (crowded(g.state) and archiving(g.state)) and harness.fits(g.state)
                and g.state.turn.get("infers", 0) < limits(g.state)["turn_inferences"])
    def infer(self, tx: Any) -> None:
        """The complete request (system, skills, tool schemas, summary, window), within budget."""
        s = tx.state
        s.turn["infers"] = s.turn.get("infers", 0) + 1
        req = harness.request(s)
        if s.stream:  # its deltas may be shown as they come (never committed; the answer is)
            req["stream"] = {"ref": s.stream, "turn": s.turn["seq"]}
        Caller.send(tx, held(tx, "model"), req, "reasoning.infer", turn=s.turn["seq"])

    @handle(P.Reply, when=Caller.replies("reasoning.infer"),
            moves={"invocations": [(ABSENT, "pending"), (ABSENT, "approve"), (ABSENT, "delegated")], "subagents": [(ABSENT, "due")],
                   "events": EV})
    def inferred(self, c: Any, m: P.Reply) -> None:
        """The Model's answer: calls to make (each an invocation), or the turn's end. An answer to
        a turn that has ended (stopped) is dropped."""
        s, call = c.state, Caller.take(c, m)
        t = s.turn
        if t is None or t["seq"] != call["turn"] or t["end"] is not None:
            return
        a = harness.answer(m.out)
        if "end" in a:
            t["end"] = a["end"]
            return
        calls = [{"id": f"c{s.next_seq}_{i}", "name": k["name"], "input": k["input"]} for i, k in enumerate(a["calls"])]
        append(s, "assistant", text=a["text"], calls=calls)
        lim = limits(s)
        if t["calls"] + len(calls) > lim["turn_tool_calls"]:
            t["end"] = f"stopped after {lim['turn_tool_calls']} tool calls"
            return
        t["calls"] += len(calls)
        tools = harness.catalog(s)
        for k in calls:
            plan(s, k, tools.get(k["name"]), t["seq"])


def plan(s: Any, call: dict, tool: dict | None, turn: int) -> None:
    """One call of the Model: an invocation, or its result at once when it cannot be made."""
    cid, inp = call["id"], call["input"]
    if tool is None:
        return result(s, cid, P.refused("unknown_tool"))
    iid = f"i{s.next_inv}"
    s.next_inv += 1
    if tool.get("own") == "delegate":
        lim = limits(s)
        if len(s.subagents) >= lim["subagents"]:
            return result(s, cid, P.refused("too_many_subagents"))
        if not isinstance(inp.get("task"), str) or not isinstance(inp.get("prefix"), str):
            return result(s, cid, P.refused("bad_request"))
        allow = inp.get("tools")
        s.subagents[iid] = {"st": "due", "task": inp["task"], "prefix": inp["prefix"], "write": inp.get("write") is True,
                            "allow": [n for n in allow if isinstance(n, str) and n != harness.DELEGATE]
                            if isinstance(allow, list) else None}
        s.invocations[iid] = {"st": "delegated", "cid": cid, "turn": turn, "service": harness.DELEGATE, "req": inp}
        return None
    if tool.get("own") == "plan":
        steps = inp.get("steps")
        if not isinstance(steps, list) or not 0 < len(steps) <= harness.PLAN_STEPS or \
                not all(isinstance(x, dict) and isinstance(x.get("tool"), str) for x in steps):
            return result(s, cid, P.refused("bad_request"))
        steps = [{"tool": x["tool"][:128], "why": str(x.get("why", ""))[:300]} for x in steps]
        s.invocations[iid] = {"st": "approve", "cid": cid, "turn": turn, "service": "ui", "plan": steps}
        return None
    filt = None
    if tool.get("own") == "skill":  # any installed skill, by name (indexed or found by search)
        name = inp.get("name")
        if not isinstance(name, str) or not harness.NAME.match(name):
            return result(s, cid, P.refused("unknown_skill"))
        svc, req, mcp = "workspace", {"op": "read", "path": f"{s.skills.rstrip('/')}/{name}/SKILL.md"}, False
    elif tool.get("own") == "skill_search":
        if not isinstance(inp.get("query"), str):
            return result(s, cid, P.refused("bad_request"))
        svc, req, mcp, filt = "workspace", {"op": "list", "path": s.skills}, False, inp["query"].lower()
    elif tool.get("mcp"):
        svc, req, mcp = tool["service"], {"op": "invoke", "operation": tool["tool"], "input": inp}, True
    else:
        svc, req, mcp = tool["service"], {**inp, "op": tool["op"]}, False
    group = tool.get("group")
    one = harness.canonical(inp, tool.get("input_schema"))  # the effect, whatever defaults were spelled out
    same = {**req, "input": one} if mcp else ({**one, "op": req["op"]} if isinstance(one, dict) else req)
    d = harness.effect_digest(svc, same, group)
    if any(u["digest"] == d for u in s.uncertain):  # whatever the tool's name, the call's key or its group's op
        return result(s, cid, P.refused("uncertain_not_repeated"))
    if len(s.uncertain) >= limits(s)["uncertain"]:
        return result(s, cid, P.refused("uncertainty_limit"))
    ask = harness.needs_approval(s, call["name"], turn)
    s.invocations[iid] = {"st": "approve" if ask else "pending", "cid": cid, "turn": turn, "service": svc, "req": req,
                          "mcp": mcp, "digest": d, **({"tool": call["name"], "input": harness.clip(inp, 600)} if ask else {}),
                          **({"filter": filt} if filt is not None else {}), **({"group": group} if group else {}),
                          **({"on_stop": tool["on_stop"]} if "on_stop" in tool else {})}
    return None


def first_inv(g: Any, test: Any) -> str | None:
    return next((i for i, v in sorted(g.state.invocations.items(), key=lambda kv: int(kv[0][1:])) if test(v)), None)


def sendable(g: Any) -> str | None:
    s = g.state
    if sum(v["st"] == "sent" for v in s.invocations.values()) >= limits(s)["parallel_calls"]:
        return None
    return first_inv(g, lambda v: v["st"] == "pending" and held(g, v["service"]) is not None
                     and (not v["mcp"] or v["service"] in s.creds or held(g, "auth") is None))


AUTH_TRIES = 2  # authorization rounds a call waits through before it is refused not_authorized


def needs_credential(g: Any) -> str | None:
    s = g.state
    return first_inv(g, lambda v: v["st"] == "pending" and v["mcp"] and v["service"] not in s.creds
                     and held(g, "auth") is not None and held(g, v["service"]) is not None)


class Invocation(Fragment):
    writes = ("invocations", "events", "next_seq", "creds", "uncertain", "plan_ok", "started", "next_inv", *CALLS)

    @transition(moves={"invocations": [("approve", "approve"), ("approve", ABSENT)], "events": EV},
                when=lambda g: (held(g, "ui") is not None or "ui" in g.state.missing)
                and first_inv(g, lambda v: v["st"] == "approve" and not v.get("asked")) is not None)
    def ask_approval(self, tx: Any) -> None:
        """A call the operator's ``approve`` names, or a proposed plan: the user is asked
        (Interaction). Without anyone to ask (no ``ui``: a subagent) it is refused."""
        s = tx.state
        i = first_inv(tx, lambda v: v["st"] == "approve" and not v.get("asked"))
        v = s.invocations[i]
        if held(tx, "ui") is None:
            del s.invocations[i]
            return result(s, v["cid"], P.refused("not_approved: no one to ask"))
        v["asked"] = True
        q = harness.plan_question(v["plan"]) if "plan" in v else harness.call_question(v["tool"], v["input"])
        Caller.send(tx, held(tx, "ui"), {"op": "ask", "question": q}, "tool.approve", inv=i)

    @handle(P.Reply, when=Caller.replies("tool.approve"),
            moves={"invocations": [("approve", "pending"), ("approve", ABSENT)], "events": EV})
    def approval(self, c: Any, m: P.Reply) -> None:
        """The user's answer. A call: sent on yes, refused ``not_approved`` otherwise. A plan: on
        yes, the tools it names need no approval for the rest of this turn; the Model is told
        either way (with the user's words when not)."""
        s, call = c.state, Caller.take(c, m)
        v = s.invocations.get(call["inv"])
        if v is None or v["st"] != "approve":  # stopped meanwhile: the answer is recorded only
            return
        said = str(((m.out.get("ok") or {}) if P.outcome(m.out) == "ok" else {}).get("answer", "")).strip()
        yes = P.outcome(m.out) == "ok" and said.lower().rstrip(".!") in harness.APPROVED
        if "plan" in v:
            del s.invocations[call["inv"]]
            if yes:
                s.plan_ok = {"turn": v["turn"], "tools": sorted({x["tool"] for x in v["plan"]})}
            return result(s, v["cid"], P.ok({"approved": True} if yes else {"approved": False, "answer": harness.clip(said, 500)}))
        if not yes:
            del s.invocations[call["inv"]]
            return result(s, v["cid"], P.refused("not_approved"))
        v["st"] = "pending"
        for k in ("asked", "tool", "input"):
            v.pop(k, None)

    @transition(moves={"invocations": [("pending", ABSENT)], "events": EV},
                when=lambda g: first_inv(g, lambda v: v["st"] == "pending" and v["service"] in g.state.missing) is not None)
    def no_service(self, tx: Any) -> None:
        s = tx.state
        i = first_inv(tx, lambda v: v["st"] == "pending" and v["service"] in s.missing)
        inv = s.invocations.pop(i)
        result(s, inv["cid"], P.refused(f"no_service: {s.missing[inv['service']]}"))

    @transition(moves={"invocations": [("pending", "cred")]}, when=lambda g: needs_credential(g) is not None)
    def get_credential(self, tx: Any) -> None:
        """A credential reference for an MCP server, from Auth (H_cred: never the secret)."""
        s = tx.state
        svc = s.invocations[needs_credential(tx)]["service"]
        for v in s.invocations.values():
            if v["st"] == "pending" and v["mcp"] and v["service"] == svc:
                v["st"] = "cred"
        Caller.send(tx, held(tx, "auth"), {"op": "acquireCredential", "resource": svc}, "tool.credential", res=svc)

    @handle(P.Reply, when=Caller.replies("tool.credential"),
            moves={"invocations": [("cred", "pending"), ("cred", ABSENT), ("cred", "cred")], "events": EV})
    def credential(self, c: Any, m: P.Reply) -> None:
        """A credential reference, or (an OAuth resource without the principal's consent yet) the
        URL the user must open: then the user is asked (``ask_authorization``), and the credential
        asked for again after the answer (mcp-oauth.md). Two refused rounds end the call."""
        s, call = c.state, Caller.take(c, m)
        ok = (m.out.get("ok") or {}) if P.outcome(m.out) == "ok" else {}
        cred, url = ok.get("cred"), ok.get("authorize")
        if cred is not None:
            s.creds[call["res"]] = cred
        for i, v in list(s.invocations.items()):
            if v["st"] == "cred" and v["service"] == call["res"]:
                if cred is not None:
                    v["st"] = "pending"
                elif isinstance(url, str) and v.get("auth_tries", 0) < AUTH_TRIES:  # asked by ask_authorization
                    v["authorize"] = url
                else:
                    del s.invocations[i]
                    result(s, v["cid"], P.refused("not_authorized") if url else m.out)

    @transition(moves={"invocations": [("cred", "cred"), ("cred", ABSENT)], "events": EV},
                when=lambda g: (held(g, "ui") is not None or "ui" in g.state.missing)
                and first_inv(g, lambda v: v["st"] == "cred" and "authorize" in v and not v.get("asked")) is not None)
    def ask_authorization(self, tx: Any) -> None:
        """The user is asked to authorize: the question carries the URL (consent through
        Interaction; the Agent never opens it, and the token never comes here)."""
        s = tx.state
        i = first_inv(tx, lambda v: v["st"] == "cred" and "authorize" in v and not v.get("asked"))
        v = s.invocations[i]
        if held(tx, "ui") is None:  # the registry has no ui: nobody to ask
            del s.invocations[i]
            return result(s, v["cid"], P.refused("not_authorized"))
        v["asked"] = True
        q = f"Authorize access to {v['service']}: open {v['authorize']} and answer 'done' (or 'no' to refuse)."
        Caller.send(tx, held(tx, "ui"), {"op": "ask", "question": q}, "tool.authorize", inv=i)

    @handle(P.Reply, when=Caller.replies("tool.authorize"),
            moves={"invocations": [("cred", "pending"), ("cred", ABSENT)], "events": EV})
    def authorized(self, c: Any, m: P.Reply) -> None:
        """The user's answer: asked for the credential again, unless they refused."""
        s, call = c.state, Caller.take(c, m)
        v = s.invocations.get(call["inv"])
        if v is None or v["st"] != "cred":
            return
        answer = str(((m.out.get("ok") or {}) if P.outcome(m.out) == "ok" else {}).get("answer", "")).strip().lower()
        if P.outcome(m.out) != "ok" or answer in ("no", "n", "refuse", "cancel"):
            del s.invocations[call["inv"]]
            return result(s, v["cid"], P.refused("not_authorized"))
        v["st"], v["auth_tries"] = "pending", v.get("auth_tries", 0) + 1
        v.pop("authorize", None)
        v.pop("asked", None)

    @transition(moves={"invocations": [("pending", "sent")]}, when=lambda g: sendable(g) is not None)
    def send_call(self, tx: Any) -> None:
        s = tx.state
        i = sendable(tx)
        inv = s.invocations[i]
        inv["st"] = "sent"
        req = {**inv["req"], "cred": s.creds[inv["service"]]} if inv["mcp"] and inv["service"] in s.creds else inv["req"]
        Caller.send(tx, held(tx, inv["service"]), req, "tool.invoke", inv=i)

    @handle(P.Reply, when=Caller.replies("tool.invoke"),
            moves={"invocations": [("sent", ABSENT), ("sent", "pending"), (ABSENT, "pending")], "events": EV})
    def tool_answered(self, c: Any, m: P.Reply) -> None:
        """The result, also after a Stop (recorded, not acted on). ``uncertain`` is kept: never
        repeated, and reported with the next answer. A credential refused before anything ran
        (``bad_credential``: expired or revoked) is replaced once and the call sent again."""
        s, call = c.state, Caller.take(c, m)
        inv = s.invocations[call["inv"]]
        if inv["mcp"] and m.out == P.refused("bad_credential") and not inv.get("renewed") \
                and not (s.turn or {}).get("stopped"):
            s.creds.pop(inv["service"], None)
            inv["st"], inv["renewed"] = "pending", True
            return
        inv = s.invocations.pop(call["inv"])
        out = m.out
        if "filter" in inv and P.outcome(out) == "ok":  # skill__search: the matching names
            names = out["ok"].get("names") if isinstance(out["ok"], dict) else None
            out = P.ok({"names": [n for n in names if isinstance(n, str) and inv["filter"] in n.lower()][:50]
                        if isinstance(names, list) else []})
        if inv["cid"] is not None:  # a stopping call has none: its answer is recorded only
            result(s, inv["cid"], {"uncertain": harness.UNCERTAIN_NOTE} if P.outcome(out) == "uncertain" else out)
        started = (out.get("ok") or {}) if P.outcome(out) == "ok" and isinstance(out.get("ok"), dict) else {}
        if "on_stop" in inv and isinstance(started.get(inv["on_stop"]["field"]), str):
            stop = {"turn": inv["turn"], "service": inv["service"],
                    "req": {"op": inv["on_stop"]["op"], inv["on_stop"]["field"]: started[inv["on_stop"]["field"]]}}
            s.started = [*s.started, stop][-STARTED_KEPT:]
            t = s.turn
            if t is None or t["seq"] != inv["turn"] or t["stopped"]:  # its turn was stopped (a turn ends
                stop_started(s, inv["turn"])  # with calls outstanding only so): stopped at once
        if inv["mcp"] and m.out == P.refused("unauthorized"):  # revoked or expired: asked again next time
            s.creds.pop(inv["service"], None)
        if P.outcome(m.out) == "uncertain":  # kept by digest; the report keeps the request clipped
            s.uncertain.append({"service": inv["service"], "reported": False,
                                "digest": inv.get("digest") or harness.effect_digest(inv["service"], inv["req"], inv.get("group")),
                                "req": harness.clip(inv["req"], 500)})


# ---- Delegation (§5.7) ------------------------------------------------------------------------------------

def sub_where(g: Any, test: Any) -> str | None:
    return next((k for k, v in sorted(g.state.subagents.items()) if test(v)), None)


def startable(g: Any, v: dict) -> bool:
    """A subagent ready to start: its ends ours, and every service its registry will hold either
    held or known missing."""
    return v["st"] == "start" and g.owns(P.ep(v["end"])) and g.owns(P.ep(v["ws"])) \
        and harness.child_model(g.state)[1] in g.state.tools \
        and all(n in g.state.tools or n in g.state.missing for n in harness.child_services(g.state, v["allow"]))


def retired(g: Any, r: Any) -> bool:
    """A child registry's spawn channel with both ends ours and nothing unread."""
    end = P.ep(r)
    return g.owns(end) and g.owns(end.dual) and not len(g.view.endpoints[end]) \
        and not len(g.view.endpoints[end.dual])


def reclaimable(g: Any, v: dict) -> bool:
    """A subagent that has ended: both ends of its channel ours, nothing unread on them."""
    end = P.ep(v.get("end"))
    return v["st"] == "wait" and end is not None and g.owns(end) and g.owns(end.dual) \
        and not len(g.view.endpoints[end]) and not len(g.view.endpoints[end.dual]) \
        and not any(c["via"] == v["end"] for c in g.state.calls)


class Delegation(Fragment):
    writes = ("subagents", "invocations", "events", "next_seq", "retiring", *CALLS)

    @handle(P.Call, when=lambda c, m: echo(c))
    def returned_call(self, c: Any, m: P.Call) -> None:
        """Our own call to a subagent, unread when it returned its end: read and dropped."""

    @transition(moves={"subagents": [("due", ABSENT)], "invocations": [("delegated", ABSENT)], "events": EV},
                when=lambda g: sub_where(g, lambda v: v["st"] == "due" and (
                    v.get("stop") or harness.agents_provider(g.state) in g.state.missing)) is not None)
    def cancel(self, tx: Any) -> None:
        s = tx.state
        k = sub_where(tx, lambda v: v["st"] == "due" and (v.get("stop") or harness.agents_provider(s) in s.missing))
        del s.subagents[k]
        inv = s.invocations.pop(k)
        result(s, inv["cid"], P.refused("stopped" if s.closing or s.turn is None else "no_agents"))

    @transition(moves={"subagents": [("due", "prov")]},
                when=lambda g: sub_where(g, lambda v: v["st"] == "due" and not v.get("stop")) is not None
                and harness.agents_provider(g.state) is not None
                and held(g, harness.agents_provider(g.state)) is not None)
    def provision(self, tx: Any) -> None:
        """A one-shot Agent from the subagents' provider, one level shallower."""
        s = tx.state
        k = sub_where(tx, lambda v: v["st"] == "due" and not v.get("stop"))
        s.subagents[k]["st"] = "prov"
        lim = limits(s)
        approve = {"approve": s.approve, "preapproved": sorted({*s.preapproved, *(
            s.plan_ok["tools"] if isinstance(s.plan_ok, dict) and s.turn and s.plan_ok["turn"] == s.turn["seq"] else [])})} \
            if s.approve else {}  # its risky calls stay gated: it cannot ask, so only the approved plan's run
        Caller.send(tx, held(tx, harness.agents_provider(s)), {"op": "prov", "type": "std.agent", "def": {
            "model_source": s.model_source, "limits": {**lim, "depth": max(lim["depth"] - 1, 0)}, "once": True,
            **approve}}, "dlg.prov", sub=k)

    @handle(P.Reply, when=Caller.replies("dlg.prov"),
            moves={"subagents": [("prov", "narrow"), ("prov", ABSENT)], "invocations": [("delegated", ABSENT)],
                   "events": EV})
    def provisioned(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        end = P.ep(P.ok_end(m.out))
        if c.owns(end):
            s.subagents[call["sub"]].update(st="narrow", end=P.ref(end))
            return
        del s.subagents[call["sub"]]
        result(s, s.invocations.pop(call["sub"])["cid"], m.out)

    @transition(moves={"subagents": [("narrow", "narrowing")]},
                when=lambda g: held(g, "workspace") is not None
                and sub_where(g, lambda v: v["st"] == "narrow") is not None)
    def narrow(self, tx: Any) -> None:
        """A new end of the workspace, within ``prefix``, made by the Workspace (SEL11 W1)."""
        k = sub_where(tx, lambda v: v["st"] == "narrow")
        v = tx.state.subagents[k]
        v["st"] = "narrowing"
        Caller.send(tx, held(tx, "workspace"), {"op": "narrow", "prefix": v["prefix"], "mode": "rw" if v["write"] else "r"},
                    "dlg.narrow", sub=k)

    @handle(P.Reply, when=Caller.replies("dlg.narrow"),
            moves={"subagents": [("narrowing", "derive"), ("narrowing", "start"), ("narrowing", "abort")],
                   "invocations": [("delegated", ABSENT)], "events": EV})
    def narrowed(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        v, end = s.subagents[call["sub"]], P.ep(P.ok_end(m.out))
        if c.owns(end):
            v.update(st="derive" if held(c, "auth") is not None else "start", ws=P.ref(end))
            return
        v["st"] = "abort"  # the child exists: it is told to close, and its end comes back
        result(s, s.invocations.pop(call["sub"])["cid"], m.out)

    @transition(moves={"subagents": [("derive", "deriving")]},
                when=lambda g: held(g, "auth") is not None
                and sub_where(g, lambda v: v["st"] == "derive") is not None)
    def derive(self, tx: Any) -> None:
        """A new Auth end bound to the same principal, made by Auth (``derive``, SEL9), restricted to
        the services ``allow`` names: the child's MCP calls get credentials by reference as the
        parent's do, never through the parent's end, and only for those services."""
        k = sub_where(tx, lambda v: v["st"] == "derive")
        v = tx.state.subagents[k]
        v["st"] = "deriving"
        req: dict = {"op": "derive"}
        if v["allow"] is not None:  # restricted to the services of the tools the parent named
            req["resources"] = sorted({n.split("__")[0] for n in v["allow"]})
        Caller.send(tx, held(tx, "auth"), req, "dlg.derive", sub=k)

    @handle(P.Reply, when=Caller.replies("dlg.derive"),
            moves={"subagents": [("deriving", "start"), ("deriving", "abort")], "invocations": [("delegated", ABSENT)],
                   "events": EV})
    def derived(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        v, end = s.subagents[call["sub"]], P.ep(P.ok_end(m.out))
        if c.owns(end):
            v.update(st="start", auth=P.ref(end))
            return
        v["st"] = "abort"  # the child exists: it is told to close (the narrowed end stays ours: Returned)
        result(s, s.invocations.pop(call["sub"])["cid"], m.out)

    @transition(moves={"subagents": [("start", "run")]},
                when=lambda g: env_ready(g) and sub_where(g, lambda v: startable(g, v)) is not None)
    def start(self, tx: Any) -> None:
        """One commit: the child's own registry spawned with new ends to the services it may use
        (§5.7), a new end to it delivered as the child's environment (C6.1), the narrowed
        workspace and the derived Auth end transferred, and the task."""
        s = tx.state
        k = sub_where(tx, lambda v: startable(tx, v))
        v = s.subagents[k]
        g, ws = P.ep(v["end"]), P.ep(v["ws"])
        name, key = harness.child_model(s)
        names = {name: key, **{n: n for n in harness.child_services(s, v["allow"]) if n in s.tools}}
        given = {n: tx.dup(P.ep(s.tools[key])) for n, key in names.items()}
        table = [[n, P.ref(e), "dup"] for n, e in given.items()]
        desc = {n: s.services[n] for n in given if n in s.services}
        rc = tx.spawn("std.registry", lambda ends: {"D": table, "desc": desc, "admins": [P.ref(ends.spawn)]})
        for e in given.values():
            tx.xfer(e, rc)
        v["reg"] = P.ref(rc)
        f = tx.dup(rc)
        tx.xfer(f, g)
        tx.send(g, P.Env(ep=P.ref(f)))
        tx.xfer(ws, g)
        tools = {"workspace": v["ws"]}
        if v.get("auth") is not None:
            tx.xfer(P.ep(v["auth"]), g)
            tools["auth"] = v["auth"]
        v["st"] = "run"
        req = {"op": "task", "text": v["task"], "tools": tools}
        if "workspace" in s.descs:
            req["descs"] = {"workspace": s.descs["workspace"]}
        if v["allow"] is not None:
            req["allow"] = v["allow"]
        Caller.send(tx, g, req, "dlg.task", sub=k)

    @handle(P.Reply, when=Caller.replies("dlg.task"),
            moves={"subagents": [("run", "wait")], "invocations": [("delegated", ABSENT)], "events": EV})
    def delegated(self, c: Any, m: P.Reply) -> None:
        """The child's answer is the tool's result; the child then ends and returns its end."""
        s, call = c.state, Caller.take(c, m)
        s.subagents[call["sub"]]["st"] = "wait"
        inv = s.invocations.pop(call["sub"], None)
        if inv is not None:
            result(s, inv["cid"], m.out)

    @transition(moves={"subagents": [("abort", "wait")]},
                when=lambda g: sub_where(g, lambda v: v["st"] == "abort" and g.owns(P.ep(v["end"]))) is not None)
    def abort(self, tx: Any) -> None:
        k = sub_where(tx, lambda v: v["st"] == "abort" and tx.owns(P.ep(v["end"])))
        tx.state.subagents[k]["st"] = "wait"
        Caller.send(tx, P.ep(tx.state.subagents[k]["end"]), {"op": "close"}, "dlg.ack", sub=k)

    @transition(when=lambda g: sub_where(g, lambda v: v["st"] == "run" and (v.get("stop") or g.state.closing)
                                         and not v.get("told") and g.owns(P.ep(v["end"]))) is not None)
    def tell(self, tx: Any) -> None:
        """A Stop or Close passed on to a running child."""
        s = tx.state
        k = sub_where(tx, lambda v: v["st"] == "run" and (v.get("stop") or s.closing) and not v.get("told")
                      and tx.owns(P.ep(v["end"])))
        s.subagents[k]["told"] = True
        Caller.send(tx, P.ep(s.subagents[k]["end"]), {"op": "close" if s.closing else "stop"}, "dlg.ack", sub=k)

    @handle(P.Reply, when=Caller.replies("dlg.ack"))
    def acknowledged(self, c: Any, m: P.Reply) -> None:
        Caller.take(c, m)

    @transition(moves={"subagents": [("wait", ABSENT)]},
                when=lambda g: sub_where(g, lambda v: reclaimable(g, v)) is not None)
    def reclaim(self, tx: Any) -> None:
        """The child's channel closed; its own registry, if made, is told to stop (§5.7)."""
        k = sub_where(tx, lambda v: reclaimable(tx, v))
        v = tx.state.subagents.pop(k)
        tx.close(P.ep(v["end"]))
        if v.get("reg") is not None and tx.owns(P.ep(v["reg"])):
            tx.send(P.ep(v["reg"]), P.Stop())
            tx.state.retiring.append(v["reg"])

    @transition(when=lambda g: any(retired(g, r) for r in g.state.retiring))
    def close_registry(self, tx: Any) -> None:
        """A stopped child registry returned its spawn end: the channel is closed."""
        r = next(r for r in tx.state.retiring if retired(tx, r))
        tx.state.retiring.remove(r)
        tx.close(P.ep(r))


# ---- Ending (§5.8) ------------------------------------------------------------------------------------------

def drained(g: Any) -> bool:
    s = g.state
    return s.closing == "draining" and s.turn is None and not s.calls and not s.answers and not s.inbox \
        and not s.invocations and not s.subagents \
        and not (held(g, "workspace") is not None and any(e["arch"] in ("new", "sent") for e in s.events))


class Ending(Fragment):
    writes = ("inbox", "closing", "closer")

    @transition(moves={"inbox": [("queued", ABSENT)]},
                when=lambda g: g.state.closing == "stopping" and g.state.turn is None)
    def stop_all(self, tx: Any) -> None:
        """Every queued message refused ``closed``; then the Agent drains."""
        s = tx.state
        for e in [e for e in s.inbox if e["st"] == "queued"]:
            s.inbox.remove(e)
            Answers.reply(tx, e, P.refused("closed"))
        s.closing = "draining"

    @transition(when=drained)
    def give_back(self, tx: Any) -> None:
        """One commit: the close answered, the leave notice (SEL5.4), and every end returned to the
        owner of its dual (``xfer e e``, C6.5): the Agent owns nothing afterwards."""
        s = tx.state
        if s.closer is not None:
            Answers.reply(tx, s.closer, P.ok())
        env = env_end(s)
        if tx.owns(env) and s.member == "sent":
            tx.send(env, P.Leave())
        for e in list(tx.view.endpoints):
            tx.xfer(e, e)
        s.closing, s.closer = "ended", None

    @transition(when=lambda g: g.state.closing == "ended" and not g.view.endpoints)
    def end(self, tx: Any) -> None:
        """``term``, from a fresh activation (an activation's first commit, closed view)."""
        tx.terminate()
