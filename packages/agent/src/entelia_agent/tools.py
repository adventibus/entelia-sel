"""The Model's calls (docs/spec/agent.md §5.6): each a piece of work, made once, with the user's approval and a credential
where it needs them, and what it started stopped with its turn.

``UNAPPROVED → READY → SENT → result``, with ``READY ⇄ UNAUTHORIZED`` for an MCP server's credential. A call is sent in
the commit that says it is sent: after a crash none is made twice. A Stop takes away what is not sent yet; what is sent
is waited for, and its result is recorded as late."""

from __future__ import annotations

from typing import Any

from entelia.standard import HandlerContext, TransitionContext
from entelia_std import bounds, decimals, stream
from entelia_std import protocol as P
from entelia_std.keyed import Service

from . import harness
from .context import archiving, tell
from .discovery import result_of
from .harness import limits
from .state import ASKS, AgentState, Child, For, Plan, Started, Status, Unknown, Work, number

STARTED_LIMIT = 32                          # background calls unfinished at once (started, or asked for): a new one is refused
CONSENTS = 2                                # rounds of consent a call waits through before it is refused ``not_authorized``
NO = ("no", "n", "refuse", "cancel")


def roomy(s: AgentState) -> bool:
    """The state leaves room for another round: a Model's answer, its calls and their results. Until then nothing new is
    asked of anyone; archiving, which frees it, goes on."""
    return bounds.size(s.to_value()) <= bounds.state() // 2


def over(s: AgentState, w: Work) -> bool:
    """Nothing more is begun for this work: its turn has ended, or was stopped."""
    return s.turn is None or s.turn.seq != w.turn or s.turn.stopped


def result(s: AgentState, name: str, out: dict) -> None:
    """The work ends with ``out``, in the transcript with its call. Late: its turn had ended."""
    w = s.work.pop(name)
    if P.outcome(out) == "uncertain":
        out = {"uncertain": harness.UNCERTAIN_NOTE}
    late = s.turn is None or s.turn.seq != w.turn or s.turn.end is not None
    tell(s, "result", cid=w.cid, content=out, **({"late": True} if late else {}))


def stop_turn(s: AgentState, why: str) -> bool:
    """The turn ends here: nothing new is begun for it. What was sent is still waited for; what it started is stopped;
    its subagents are told. Whether a turn was running."""
    t = s.turn
    if t is None or t.end is not None:
        return False
    for name, w in list(s.work.items()):
        if w.turn == t.seq and w.status in (Status.UNAPPROVED, Status.READY, Status.UNAUTHORIZED):
            result(s, name, P.refused("stopped"))
    t.end, t.stopped = why, True
    for x in s.started:
        x.due = x.due or x.turn == t.seq
    for c in s.children.values():
        c.stop = True
    return True


class Tools(Service[AgentState]):
    # ---- what the Model asks for ------------------------------------------------------------------------------------

    def plan(self, s: AgentState, call: dict, tool: dict | None) -> None:
        """One call of the Model's becomes a piece of work, or at once a result, when it cannot be made."""
        name, s.next_work = f"i{s.next_work}", s.next_work + 1
        w = s.work[name] = Work(call["id"], s.running.seq, call["name"], "", {}, Status.READY)
        why = "unknown_tool" if tool is None else self.planned(s, name, w, tool, call["input"])
        if why is not None:
            result(s, name, P.refused(why))

    def planned(self, s: AgentState, name: str, w: Work, tool: dict, given: dict) -> str | None:
        """Fills ``w``; or why the call cannot be made."""
        own = tool.get("own")
        if own == "delegate":
            return self.delegate(s, name, w, given)
        if own == "plan":
            steps = given.get("steps")
            if not isinstance(steps, list) or not 0 < len(steps) <= harness.PLAN_STEPS \
                    or not all(isinstance(x, dict) and isinstance(x.get("tool"), str) for x in steps):
                return "bad_request"
            w.service, w.steps, w.status = "ui", harness.steps_of(steps), Status.UNAPPROVED
            return None
        if own == "skill":                  # any that is installed, by name: indexed, or found by search
            if not isinstance(given.get("name"), str) or not harness.NAME.match(given["name"]):
                return "unknown_skill"
            w.service, w.req = "workspace", {"op": "read", "path": harness.skill_path(s, given["name"])}
        elif own == "skill_search":
            if not isinstance(given.get("query"), str):
                return "bad_request"
            w.service, w.req, w.only = "workspace", {"op": "list", "path": s.skills}, given["query"].lower()
        elif tool.get("mcp"):
            w.service, w.req, w.mcp = tool["service"], {"op": "invoke", "operation": tool["tool"], "input": given}, True
        elif tool["op"] == "ask" and harness.kind_of(s, tool["service"]) == "interaction":
            w.service, w.req = tool["service"], harness.own_question(s, given)
        else:
            w.service, w.req = tool["service"], {**given, "op": tool["op"]}
        one = harness.canonical(given, tool.get("input_schema"))    # the effect, whatever defaults were spelled out
        same = {**w.req, "input": one} if w.mcp else {**one, "op": w.req["op"]} if isinstance(one, dict) else w.req
        w.digest = harness.effect_digest(w.service, same, tool.get("group"))
        if any(u.digest == w.digest for u in s.uncertain):      # whatever the tool's name, the call's key or its group's op
            return "uncertain_not_repeated"
        if self.too_unsure(s):
            return "uncertainty_limit"
        w.on_stop = tool.get("on_stop")
        if w.on_stop is not None and self.unfinished(s) > STARTED_LIMIT:
            return "too_many_started"       # refused before anything is sent: no obligation to stop it is ever dropped
        if harness.needs_approval(s, w.tool):
            shown = harness.readable(given)
            w.status, w.shown = Status.UNAPPROVED, {"tool": w.tool, "input": shown, **({"cut": True} if shown != given else {})}
        return None

    @staticmethod
    def unfinished(s: AgentState) -> int:
        """Background calls that may leave something to stop: those started and still running, and those asked
        for and not yet answered (each may add one). Every one is kept until it is stopped or its conversation
        closes, or until the Model makes its stop call itself; at ``STARTED_LIMIT`` no new one is begun."""
        return sum(not x.due for x in s.started) + sum(w.on_stop is not None for w in s.work.values())

    @staticmethod
    def too_unsure(s: AgentState) -> bool:
        """Each piece of work may end uncertain too. Effects are never forgotten: no more are begun."""
        return len(s.uncertain) + len(s.work) > limits(s)["uncertain"]

    @staticmethod
    def delegate(s: AgentState, name: str, w: Work, given: dict) -> str | None:
        if len(s.children) >= limits(s)["subagents"]:
            return "too_many_subagents"
        if not isinstance(given.get("task"), str) or not isinstance(given.get("prefix"), str):
            return "bad_request"
        allow = given.get("tools")
        if isinstance(allow, list) and (no := harness.not_for_subagents(s, allow)):
            return f"not_for_subagents: {', '.join(no)}"[:bounds.SMALL // 4]
        s.children[name] = Child(given["task"], given["prefix"], given.get("write") is True,
                                 [n for n in allow if isinstance(n, str) and n != harness.DELEGATE] if isinstance(allow, list) else None)
        w.service, w.req, w.status = harness.DELEGATE, given, Status.DELEGATED
        return None

    # ---- what it does with it ---------------------------------------------------------------------------------------

    def work_on(self, ctx: TransitionContext[AgentState]) -> None:
        """Every piece of work as far as it goes now. What a service that is not to be had should do is refused."""
        s = ctx.state
        for name, w in list(s.work.items()):
            if w.status is Status.READY and w.service in s.missing:
                result(s, name, P.refused(f"no_service: {s.missing[w.service]}"))
            elif "ui" in s.missing and not w.asked and w.status is Status.UNAPPROVED:
                result(s, name, P.refused("not_approved: no one to ask"))
            elif "ui" in s.missing and not w.asked and w.status is Status.UNAUTHORIZED and w.authorize:
                result(s, name, P.refused("not_authorized"))
        work = sorted(s.work.items(), key=lambda x: number(x[0]))
        for name, w in self.paced(ctx, work, lambda x: bounds.size(x[1].to_value()) + bounds.SMALL):
            match w.status:
                case Status.UNAPPROVED | Status.UNAUTHORIZED if not w.asked and ctx.owns(s.tools.get("ui")):
                    self.ask(ctx, name, w)
                case Status.READY if ctx.owns(end := s.tools.get(w.service)):
                    if w.mcp and w.service not in s.creds and ctx.owns(s.tools.get("auth")):
                        self.authorize(ctx, w)
                    elif self.sendable(s):
                        w.status = Status.SENT
                        self.call(ctx, end, {**w.req, **self.attached(s, w)}, For.INVOKE, name)

    @staticmethod
    def sendable(s: AgentState) -> bool:
        return sum(w.status is Status.SENT for w in s.work.values()) < limits(s)["parallel_calls"] \
            and (roomy(s) or not archiving(s))      # what is being archived is kept shorter then

    @staticmethod
    def attached(s: AgentState, w: Work) -> dict:
        """What goes with a call besides its request: a credential's reference, and the session it is made for, which can
        so be told of its effect after a restore (external-effects.md X3). A question is no effect: the ledger has none."""
        cred = {"cred": s.creds[w.service]} if w.mcp and w.service in s.creds else {}
        session = stream.session_of(s.stream)
        return {**cred, **({"origin": session} if session and harness.kind_of(s, w.service) != "interaction" else {})}

    def ask(self, ctx: TransitionContext[AgentState], name: str, w: Work) -> None:
        """The user is asked: for a minute or a month, no Worker is held."""
        s = ctx.state
        if w.status is Status.UNAUTHORIZED:
            if w.authorize is None:
                return                      # its credential is still being asked for
            # the question carries the URL: the Agent never opens it, and the token never comes here
            req = harness.asking(s, f"Authorize access to {w.service}: open {w.authorize} and answer 'done' (or 'no' to refuse).",
                                 "authorize", {"service": w.service, "url": w.authorize})
        elif w.steps is not None:
            req = harness.asking(s, harness.plan_question(w.steps), "plan", {"plan": w.steps})
        else:
            assert w.shown is not None
            req = harness.asking(s, harness.call_question(w.tool, w.shown["input"]), "approve", w.shown)
        w.asked = True
        self.call(ctx, s.tools["ui"], req, For.AUTHORIZE if w.status is Status.UNAUTHORIZED else For.APPROVE, name)

    def authorize(self, ctx: TransitionContext[AgentState], w: Work) -> None:
        """A credential's reference for an MCP server, from Auth (H_cred: never the secret), for all the work that waits."""
        s = ctx.state
        for x in s.work.values():
            if x.status is Status.READY and x.mcp and x.service == w.service:
                x.status = Status.UNAUTHORIZED
        self.call(ctx, s.tools["auth"], {"op": "acquireCredential", "resource": w.service}, For.CREDENTIAL, w.service)

    def withdraw(self, ctx: TransitionContext[AgentState]) -> None:
        """I-13: a question to the user that nobody waits for any more: the service is told, once. It answers ``uncertain``
        (its intent stays)."""
        s = ctx.state
        for key, c in s.calls.items():
            if key not in s.withdrawn and self.abandoned(s, c.purpose, c.about) and ctx.owns(c.to):
                s.withdrawn.append(key)
                ctx.send(c.to, P.Withdraw(key=key))

    @staticmethod
    def abandoned(s: AgentState, purpose: str, name: str) -> bool:
        if purpose in ASKS:                 # the Agent's own question: its work was stopped
            return name not in s.work
        w = s.work[name] if purpose == For.INVOKE else None
        return w is not None and w.service == "ui" and w.req.get("op") == "ask" and over(s, w)

    def stop_started(self, ctx: TransitionContext[AgentState]) -> None:
        """What is to be stopped: for each, the call its operation's description names (``on_stop``). It is none of the
        Model's; an end already reached makes it a no-op."""
        s = ctx.state
        for x in self.paced(ctx, [x for x in s.started if x.due and ctx.owns(s.tools.get(x.service))], lambda x: bounds.size(x.req)):
            s.started.remove(x)
            self.call(ctx, s.tools[x.service], {**x.req, **({"origin": o} if (o := stream.session_of(s.stream)) else {})},
                      For.STOP_STARTED, x.service)

    # ---- what they answer -------------------------------------------------------------------------------------------

    @staticmethod
    def approved(s: AgentState, name: str, out: dict) -> None:
        """A call: sent on yes, refused otherwise. A plan: on yes, its tools need no approval for the rest of the turn; the
        Model is told either way, with the user's words when not."""
        w = s.work.get(name)
        if w is None:
            return                          # stopped meanwhile
        said = result_of(out).get("answer", "")
        said = (said if isinstance(said, str) else decimals.dumps(said)).strip()
        yes = said.lower().rstrip(".!") in harness.APPROVED
        if w.steps is not None:
            if yes:
                s.plan = Plan(w.turn, sorted({x["tool"] for x in w.steps}))
            result(s, name, P.ok({"approved": True} if yes else {"approved": False, "answer": harness.clip(said, 500)}))
        elif yes:
            w.status, w.asked, w.shown = Status.READY, False, None
        else:
            result(s, name, P.refused("not_approved"))

    @staticmethod
    def credential(s: AgentState, service: str, out: dict) -> None:
        """A credential's reference; or (an OAuth resource without the principal's consent yet) where the user consents:
        then the user is asked, and the credential again after the answer (mcp-oauth.md)."""
        cred, url = result_of(out).get("cred"), result_of(out).get("authorize")
        if cred is not None:
            s.creds[service] = cred
        for name, w in list(s.work.items()):
            if w.status is not Status.UNAUTHORIZED or w.service != service or w.authorize is not None:
                continue
            if cred is not None:
                w.status = Status.READY
            elif isinstance(url, str) and w.consents < CONSENTS:
                w.authorize = url
            else:
                result(s, name, P.refused("not_authorized") if url else out)

    @staticmethod
    def consented(s: AgentState, name: str, out: dict) -> None:
        w = s.work.get(name)
        if w is None:
            return
        if P.outcome(out) != "ok" or str(result_of(out).get("answer", "")).strip().lower() in NO:
            result(s, name, P.refused("not_authorized"))
        else:
            w.status, w.authorize, w.asked, w.consents = Status.READY, None, False, w.consents + 1

    def invoked(self, s: AgentState, key: int, name: str, out: dict) -> None:
        w = s.work[name]
        if w.mcp and out == P.refused("bad_credential") and not w.renewed and not over(s, w):
            s.creds.pop(w.service, None)    # refused before anything ran (expired, or revoked): asked for again, once
            w.status, w.renewed = Status.READY, True
            return
        if w.mcp and out == P.refused("unauthorized"):
            s.creds.pop(w.service, None)    # asked for again at the next call
        if P.outcome(out) == "uncertain" and key not in s.withdrawn:    # a question we withdrew is no effect
            s.uncertain.append(Unknown(w.service, harness.clip(w.req, 500), w.digest, P.uncertain_call(out)))
        said = result_of(out)
        if not w.mcp and P.outcome(out) == "ok":
            # the Model made a started run's stop call itself: that run is stopped, its entry done
            s.started = [x for x in s.started
                         if not (x.service == w.service and all(w.req.get(k) == v for k, v in x.req.items()))]
        if w.on_stop is not None and isinstance(said.get(w.on_stop["field"]), str):
            # its turn was stopped: so is this, at once
            s.started.append(Started(w.turn, w.service, {"op": w.on_stop["op"], w.on_stop["field"]: said[w.on_stop["field"]]}, over(s, w)))
        if w.only is not None and P.outcome(out) == "ok":
            names = said.get("names")
            out = P.ok({"names": [n for n in names if isinstance(n, str) and w.only in n.lower()][:50] if isinstance(names, list) else []})
        result(s, name, out)

    @staticmethod
    def stop_answered(s: AgentState, service: str, sent: dict, out: dict) -> None:
        if P.outcome(out) == "uncertain":
            s.uncertain.append(Unknown(service, harness.clip(sent, 500), harness.effect_digest(service, sent), P.uncertain_call(out)))
