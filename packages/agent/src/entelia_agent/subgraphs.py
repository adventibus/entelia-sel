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
LIVE = ("pending", "cred", "sent", "delegated")
CALLS = ("ctr", "calls")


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


def initialized(s: Any) -> bool:
    """``InitReady``, or initialization failed (then every message is refused): from state alone."""
    if s.failed is not None:
        return True
    return ("model" in s.tools and s.member == "sent" and fin(s, "list")
            and all(fin(s, f"mcp:{n}") for n in harness.mcp_services(s))
            and (not s.skills or (fin(s, "skills") and all(fin(s, k) for k in s.boot if k.startswith("skill:")))))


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


def stop_turn(s: Any, why: str) -> bool:
    """The current turn ends: nothing new is invoked or inferred; calls already made are still
    observed (late replies recorded); subagents are told to stop. Whether a turn was running."""
    t = s.turn
    if t is None or t["end"] is not None:
        return False
    t.update(end=why, stopped=True)
    for i, inv in list(s.invocations.items()):
        if inv["turn"] == t["seq"] and inv["st"] in ("pending", "cred"):
            del s.invocations[i]
            result(s, inv["cid"], P.refused("stopped"))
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
              "tools", "descs", "allow", "uncertain", "answers")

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

    @handle(P.Call, when=call_of("stop"), moves={"invocations": [("pending", ABSENT), ("cred", ABSENT)], "events": EV})
    def take_stop(self, c: Any, m: P.Call) -> None:
        stopped = stop_turn(c.state, "stopped")
        Answers.queue(c, P.ref(c.via), m.key, m.req, P.ok({"stopped": stopped}))

    @handle(P.Call, when=call_of("close"), moves={"invocations": [("pending", ABSENT), ("cred", ABSENT)], "events": EV})
    def take_close(self, c: Any, m: P.Call) -> None:
        """Answered when the Agent has returned everything it holds (Ending)."""
        s = c.state
        if s.closing is not None:
            return Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused("closing"))
        s.closing, s.closer = "stopping", job(c, m)
        stop_turn(s, "closed")

    @transition(moves={"inbox": [("queued", "active"), ("queued", ABSENT)], "events": EV},
                when=lambda g: g.state.closing is None and g.state.turn is None and initialized(g.state)
                and any(e["st"] == "queued" for e in g.state.inbox))
    def start_turn(self, tx: Any) -> None:
        s = tx.state
        e = next(e for e in s.inbox if e["st"] == "queued")
        if s.failed is not None:
            s.inbox.remove(e)
            return Answers.reply(tx, e, P.refused(f"init_failed: {s.failed}"))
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
    agents = harness.agents_provider(s)
    if agents is not None and any(x["st"] == "due" for x in s.subagents.values()):
        out.append((agents, agents))
    asked = {c["keep"] for c in outstanding(s, "lookup")}
    return [(n, k) for n, k in out if k not in s.tools and k not in s.missing and k not in asked]


class Discovery(Fragment):
    writes = ("member", "tools", "missing", "failed", "boot", "services", "mcp", "skill_index", *CALLS)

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
        for n in names[:64]:
            if isinstance(n, str) and harness.NAME.match(n):
                s.boot[f"skill:{n}"] = {"st": "due"}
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

def compactable(s: Any) -> bool:
    lim = limits(s)
    return harness.window(s) > lim["context_chars"] and harness.cut(s) > 0 and s.compact_failed != turn_seq(s)


def turn_seq(s: Any) -> int:
    return s.turn["seq"] if s.turn is not None else -1


class Context(Fragment):
    writes = ("events", "summary", "summary_through", "archived_through", "compact_failed", *CALLS)

    @transition(moves={"events": [("new", "sent")]},
                when=lambda g: held(g, "workspace") is not None and any(e["arch"] == "new" for e in g.state.events))
    def archive(self, tx: Any) -> None:
        """The event, whole, to ``<home>/transcript/<seq>.json`` (idempotent per path); the window
        keeps it clipped."""
        s = tx.state
        e = next(e for e in s.events if e["arch"] == "new")
        body = {k: v for k, v in e.items() if k != "arch"}
        Caller.send(tx, held(tx, "workspace"), {"op": "write", "path": f"{s.home.rstrip('/')}/transcript/{e['seq']:08d}.json",
                                                "text": json.dumps(body, sort_keys=True)}, "ctx.archive", seq=e["seq"])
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
        s.summary = a["end"]
        s.events = [e for e in s.events if e["seq"] > call["through"]]
        s.summary_through = call["through"]


# ---- Reasoning and Invocation (§5.5, §5.6) ---------------------------------------------------------------

def busy(s: Any) -> bool:
    """Something of the current turn is outstanding: a tool call, an inference or a summary."""
    return any(i["st"] in LIVE and i["turn"] == turn_seq(s) for i in s.invocations.values()) \
        or bool(outstanding(s, "reasoning.infer")) or bool(outstanding(s, "ctx.summarize"))


def thinking(g: Any) -> bool:
    s = g.state
    return s.turn is not None and s.turn["end"] is None and not busy(s) and initialized(s) and s.failed is None


def archiving(s: Any) -> bool:
    return any(e["arch"] == "sent" for e in s.events)


class Reasoning(Fragment):
    writes = ("turn", "events", "next_seq", "invocations", "subagents", "next_inv", *CALLS)

    @transition(when=lambda g: thinking(g) and not compactable(g.state)
                and not (harness.window(g.state) > limits(g.state)["context_chars"] and archiving(g.state))
                and harness.window(g.state) > 2 * limits(g.state)["context_chars"])
    def overflow(self, tx: Any) -> None:
        tx.state.turn["end"] = "the context is full"

    @transition(when=lambda g: thinking(g) and held(g, "model") is not None and not compactable(g.state)
                and not (harness.window(g.state) > limits(g.state)["context_chars"] and archiving(g.state))
                and harness.window(g.state) <= 2 * limits(g.state)["context_chars"])
    def infer(self, tx: Any) -> None:
        s = tx.state
        Caller.send(tx, held(tx, "model"), harness.request(s), "reasoning.infer", turn=s.turn["seq"])

    @handle(P.Reply, when=Caller.replies("reasoning.infer"),
            moves={"invocations": [(ABSENT, "pending"), (ABSENT, "delegated")], "subagents": [(ABSENT, "due")],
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
    if tool.get("own") == "skill":
        k = next((k for k in s.skill_index if k["name"] == inp.get("name")), None)
        if k is None:
            return result(s, cid, P.refused("unknown_skill"))
        svc, req, mcp = "workspace", {"op": "read", "path": k["path"]}, False
    elif tool.get("mcp"):
        svc, req, mcp = tool["service"], {"op": "invoke", "operation": tool["tool"], "input": inp}, True
    else:
        svc, req, mcp = tool["service"], {**inp, "op": tool["op"]}, False
    if any(u["service"] == svc and u["req"] == req for u in s.uncertain):
        return result(s, cid, P.refused("uncertain_not_repeated"))
    s.invocations[iid] = {"st": "pending", "cid": cid, "turn": turn, "service": svc, "req": req, "mcp": mcp}
    return None


def first_inv(g: Any, test: Any) -> str | None:
    return next((i for i, v in sorted(g.state.invocations.items(), key=lambda kv: int(kv[0][1:])) if test(v)), None)


def sendable(g: Any) -> str | None:
    s = g.state
    if sum(v["st"] == "sent" for v in s.invocations.values()) >= limits(s)["parallel_calls"]:
        return None
    return first_inv(g, lambda v: v["st"] == "pending" and held(g, v["service"]) is not None
                     and (not v["mcp"] or v["service"] in s.creds or held(g, "auth") is None))


def needs_credential(g: Any) -> str | None:
    s = g.state
    return first_inv(g, lambda v: v["st"] == "pending" and v["mcp"] and v["service"] not in s.creds
                     and held(g, "auth") is not None and held(g, v["service"]) is not None)


class Invocation(Fragment):
    writes = ("invocations", "events", "next_seq", "creds", "uncertain", *CALLS)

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
            moves={"invocations": [("cred", "pending"), ("cred", ABSENT)], "events": EV})
    def credential(self, c: Any, m: P.Reply) -> None:
        s, call = c.state, Caller.take(c, m)
        cred = (m.out.get("ok") or {}).get("cred") if P.outcome(m.out) == "ok" else None
        if cred is not None:
            s.creds[call["res"]] = cred
        for i, v in list(s.invocations.items()):
            if v["st"] == "cred" and v["service"] == call["res"]:
                if cred is not None:
                    v["st"] = "pending"
                else:
                    del s.invocations[i]
                    result(s, v["cid"], m.out)

    @transition(moves={"invocations": [("pending", "sent")]}, when=lambda g: sendable(g) is not None)
    def send_call(self, tx: Any) -> None:
        s = tx.state
        i = sendable(tx)
        inv = s.invocations[i]
        inv["st"] = "sent"
        req = {**inv["req"], "cred": s.creds[inv["service"]]} if inv["mcp"] and inv["service"] in s.creds else inv["req"]
        Caller.send(tx, held(tx, inv["service"]), req, "tool.invoke", inv=i)

    @handle(P.Reply, when=Caller.replies("tool.invoke"), moves={"invocations": [("sent", ABSENT)], "events": EV})
    def tool_answered(self, c: Any, m: P.Reply) -> None:
        """The result, also after a Stop (recorded, not acted on). ``uncertain`` is kept: never
        repeated, and reported with the next answer."""
        s, call = c.state, Caller.take(c, m)
        inv = s.invocations.pop(call["inv"])
        result(s, inv["cid"], m.out)
        if P.outcome(m.out) == "uncertain":
            s.uncertain.append({"service": inv["service"], "req": inv["req"], "reported": False})


# ---- Delegation (§5.7) ------------------------------------------------------------------------------------

def sub_where(g: Any, test: Any) -> str | None:
    return next((k for k, v in sorted(g.state.subagents.items()) if test(v)), None)


def reclaimable(g: Any, v: dict) -> bool:
    """A subagent that has ended: both ends of its channel ours, nothing unread on them."""
    end = P.ep(v.get("end"))
    return v["st"] == "wait" and end is not None and g.owns(end) and g.owns(end.dual) \
        and not len(g.view.endpoints[end]) and not len(g.view.endpoints[end.dual]) \
        and not any(c["via"] == v["end"] for c in g.state.calls)


class Delegation(Fragment):
    writes = ("subagents", "invocations", "events", "next_seq", *CALLS)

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
        Caller.send(tx, held(tx, harness.agents_provider(s)), {"op": "prov", "type": "std.agent", "def": {
            "model_source": s.model_source, "limits": {**lim, "depth": max(lim["depth"] - 1, 0)}, "once": True}},
            "dlg.prov", sub=k)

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
        """A new Auth end bound to the same principal, made by Auth (``derive``, SEL9): the child's
        MCP calls get credentials by reference as the parent's do, never the parent's end."""
        k = sub_where(tx, lambda v: v["st"] == "derive")
        tx.state.subagents[k]["st"] = "deriving"
        Caller.send(tx, held(tx, "auth"), {"op": "derive"}, "dlg.derive", sub=k)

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
                when=lambda g: env_ready(g) and sub_where(g, lambda v: v["st"] == "start" and g.owns(P.ep(v["end"]))
                                                          and g.owns(P.ep(v["ws"]))) is not None)
    def start(self, tx: Any) -> None:
        """One commit: a new end to the registry delivered as the child's environment (C6.1), the
        narrowed workspace and the derived Auth end transferred, and the task."""
        s = tx.state
        k = sub_where(tx, lambda v: v["st"] == "start" and tx.owns(P.ep(v["end"])) and tx.owns(P.ep(v["ws"])))
        v = s.subagents[k]
        g, ws = P.ep(v["end"]), P.ep(v["ws"])
        f = tx.dup(env_end(s))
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
        k = sub_where(tx, lambda v: reclaimable(tx, v))
        tx.close(P.ep(tx.state.subagents.pop(k)["end"]))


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
