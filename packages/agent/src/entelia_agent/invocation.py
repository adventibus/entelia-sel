"""Invocation (docs/spec/agent.md §5.6): the Model's calls made, with credentials, the user's
approval, and what they started stopped with the turn."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, Fragment, handle, transition
from entelia_std import decimals
from entelia_std import protocol as P
from entelia_std import stream
from entelia_std.fragments import Caller

from . import harness
from .harness import limits
from .shared import CALLS, EV, STARTED_KEPT, first_inv, held, result, stop_started


def origin(s: Any) -> dict:
    """The session a call is made for, so that it can be told of the call's effect after a restore
    (external-effects.md X3)."""
    sid = stream.session_of(s.stream)
    return {"origin": sid} if sid else {}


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
        s.invocations[iid] = {"st": "approve", "cid": cid, "turn": turn, "service": "ui", "plan": harness.steps_of(steps)}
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
    elif tool["op"] == "ask" and harness.kind_of(s, tool["service"]) == "interaction":
        svc, req, mcp = tool["service"], harness.own_question(s, inp), False
    else:
        svc, req, mcp = tool["service"], {**inp, "op": tool["op"]}, False
    group = tool.get("group")
    one = harness.canonical(inp, tool.get("input_schema"))  # the effect, whatever defaults were spelled out
    same = {**req, "input": one} if mcp else ({**one, "op": req["op"]} if isinstance(one, dict) else req)
    d = harness.effect_digest(svc, same, group)
    if any(u["digest"] == d for u in s.uncertain):  # whatever the tool's name, the call's key or its group's op
        return result(s, cid, P.refused("uncertain_not_repeated"))
    if len(s.uncertain) + len(s.invocations) >= limits(s)["uncertain"]:  # each of those may end uncertain too
        return result(s, cid, P.refused("uncertainty_limit"))
    ask = harness.needs_approval(s, call["name"], turn)
    s.invocations[iid] = {"st": "approve" if ask else "pending", "cid": cid, "turn": turn, "service": svc, "req": req,
                          "mcp": mcp, "digest": d, **({"tool": call["name"], "input": harness.readable(inp),
                                                           **({"cut": True} if harness.readable(inp) != inp else {})} if ask else {}),
                          **({"filter": filt} if filt is not None else {}), **({"group": group} if group else {}),
                          **({"on_stop": tool["on_stop"]} if "on_stop" in tool else {})}
    return None


def sendable(g: Any) -> str | None:
    s = g.state
    if sum(v["st"] == "sent" for v in s.invocations.values()) >= limits(s)["parallel_calls"]:
        return None
    if not harness.roomy(g) and any(e["arch"] in ("new", "sent") for e in s.events):
        return None  # what is being archived is kept shorter then
    return first_inv(g, lambda v: v["st"] == "pending" and held(g, v["service"]) is not None
                     and (not v["mcp"] or v["service"] in s.creds or held(g, "auth") is None))


AUTH_TRIES = 2  # authorization rounds a call waits through before it is refused not_authorized


def needs_credential(g: Any) -> str | None:
    s = g.state
    return first_inv(g, lambda v: v["st"] == "pending" and v["mcp"] and v["service"] not in s.creds
                     and held(g, "auth") is not None and held(g, v["service"]) is not None)


ASKS = ("tool.approve", "tool.authorize")  # the calls that ask the user (the Interaction service's ``ask``)


def _abandoned(s: Any, c: dict) -> bool:
    if c["purpose"] in ASKS:  # the Agent's own question: its invocation was stopped (stop_turn)
        return c.get("inv") not in s.invocations
    inv = s.invocations.get(c.get("inv")) if c["purpose"] == "tool.invoke" else None
    if inv is None or inv["service"] != "ui" or inv["req"].get("op") != "ask":
        return False
    t = s.turn  # the Model's question (``ui__ask``): its turn is over, nothing will read the answer
    return t is None or t["seq"] != inv["turn"] or bool(t.get("stopped"))


def abandoned_ask(g: Any) -> dict | None:
    """I-13: a question to the user still outstanding that nobody waits for any more (its turn
    stopped, or the Agent closes): the service is told it is withdrawn, once."""
    s = g.state
    return next((c for c in s.calls if not c.get("withdrawn") and _abandoned(s, c) and g.owns(P.ep(c["via"]))), None)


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
        if "plan" in v:
            ask = harness.asking(s, harness.plan_question(v["plan"]), "plan", {"plan": v["plan"]})
        else:
            ask = harness.asking(s, harness.call_question(v["tool"], v["input"]), "approve",
                                 {k: v[k] for k in ("tool", "input", "cut") if k in v})
        Caller.send(tx, held(tx, "ui"), ask, "tool.approve", inv=i)

    @transition(when=lambda g: abandoned_ask(g) is not None)
    def withdraw_ask(self, tx: Any) -> None:
        """interaction-lifecycle.md R4: the prompt is withdrawn at the service, which answers the
        ask ``uncertain`` (its intent stays); the answer is then recorded only, like any late one."""
        c = abandoned_ask(tx)
        c["withdrawn"] = True
        tx.send(P.ep(c["via"]), P.Withdraw(key=c["key"]))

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
        said = ((m.out.get("ok") or {}) if P.outcome(m.out) == "ok" else {}).get("answer", "")
        said = (said if isinstance(said, str) else decimals.dumps(said)).strip()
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
        for k in ("asked", "tool", "input", "cut"):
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
        Caller.send(tx, held(tx, "ui"), harness.asking(s, q, "authorize", {"service": v["service"], "url": v["authorize"]}),
                    "tool.authorize", inv=i)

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
        cred = {"cred": s.creds[inv["service"]]} if inv["mcp"] and inv["service"] in s.creds else {}
        asks = harness.kind_of(s, inv["service"]) == "interaction"  # a question is no effect: the ledger has none
        req = {**inv["req"], **cred, **({} if asks else origin(s))}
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
                                "req": harness.clip(inv["req"], 500), "call_id": P.uncertain_call(m.out)})
