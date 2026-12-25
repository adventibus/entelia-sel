"""What the Agent needs and finds (docs/spec/agent.md §5.1, §5.3): its environment, the ends it uses, the Model, the
registry's services, MCP tools and skills. A name is looked up when something needs it, in any phase but the last."""

from __future__ import annotations

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, TransitionContext, handle
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Service

from . import harness
from .harness import limits
from .state import AgentState, For, Found, Stage, Status, Step, environment, outstanding

WHY = 1000                                  # characters kept of why tools could not be listed
FRONT_MATTER = 4096                         # bytes of a SKILL.md read for its front matter
STEPS = {For.LIST: "list", For.TOOLS: "mcp:", For.SKILLS: "skills", For.SKILL: "skill:"}    # followed by the call's ``about``


def finished(s: AgentState, step: str) -> bool:
    return step in s.found and s.found[step].st in (Found.DONE, Found.FAILED)


def prepared(s: AgentState) -> bool:
    """EnvReady ∧ ModelReady ∧ DiscoveryReady: the member notice written, a Model's end, the registry's listing, every
    MCP server's tools, and the front matter of the skills."""
    return s.joined and "model" in s.tools and finished(s, "list") and all(finished(s, f"mcp:{n}") for n in harness.mcp_services(s)) \
        and (not s.skills or finished(s, "skills") and all(finished(s, k) for k in s.found if k.startswith("skill:")))


def wanted(s: AgentState) -> dict[str, str]:
    """Every end that something needs and nobody has asked for: its name in ``tools`` → its name in the registry."""
    out: dict[str, str] = {}
    src = s.model_source
    if "model" not in s.tools and s.failed is None:
        out |= {src["provider"]: src["provider"]} if src.get("mode") == "provision" else {"model": src.get("name", "model")}
    if finished(s, "list"):
        out |= {n: n for n in harness.mcp_services(s) if f"mcp:{n}" not in s.found}
    for w in s.work.values():
        if w.status is Status.READY:
            out[w.service] = w.service
        elif w.status is Status.UNAPPROVED or w.status is Status.UNAUTHORIZED and w.authorize:
            out["ui"] = "ui"                # the user, to approve or to consent
    agents = harness.agents_provider(s)
    for c in s.children.values():
        if c.stage is Stage.PROVISION and agents is not None:
            out[agents] = agents
        elif c.stage in (Stage.NARROW, Stage.DERIVE, Stage.START):      # what its own registry will hold (§5.7)
            out |= {n: n for n in harness.child_services(s, c.allow)}
    asked = {c.about for c in s.calls.values() if c.purpose == For.LOOKUP}
    return {k: n for k, n in out.items() if k not in s.tools and k not in s.missing and k not in asked}


class Discovery(Service[AgentState]):
    @handle(P.Env)
    def on_env(self, ctx: HandlerContext[AgentState], m: P.Env) -> None:
        s = ctx.state
        assert ctx.via is not None  # a message came through an end
        if s.env == P.pending_env(P.ref(ctx.via)) and ctx.owns(P.ep(m.ep)):
            s.env = P.endpoint_env(m.ep)
        else:
            ctx.defer()

    def discover(self, ctx: TransitionContext[AgentState]) -> None:
        s, env = ctx.state, environment(ctx.state)
        if env is None or not ctx.owns(env):
            return
        if not s.joined:
            ctx.commit()                    # SEL5.4: the notice goes through an environment that is committed
            ctx.send(env, P.Member())
            s.joined = True
        for n in harness.mcp_services(s):
            if n in s.missing and f"mcp:{n}" not in s.found:
                s.found[f"mcp:{n}"] = Step(Found.FAILED, f"no service: {s.missing[n]}"[:WHY])
        files = s.tools.get("workspace")
        if s.skills and "skills" not in s.found and not ctx.owns(files):
            s.found["skills"] = Step(Found.FAILED)
        for to, req, purpose, about in self.paced(ctx, self.questions(ctx, env, files), lambda q: bounds.size(q[1])):
            if purpose in STEPS:
                s.found[STEPS[purpose] + about] = Step(Found.ASKED)
            self.call(ctx, to, req, purpose, about)

    @staticmethod
    def questions(ctx: TransitionContext[AgentState], env: Endpoint, files: Endpoint | None) -> list[tuple[Endpoint, dict, str, str]]:
        """``(to, request, purpose, about)`` of all that can be asked now."""
        s, src = ctx.state, ctx.state.model_source
        out: list[tuple[Endpoint, dict, str, str]] = [(env, {"op": "lookup", "name": n}, For.LOOKUP, k) for k, n in wanted(s).items()]
        if src.get("mode") == "provision" and "model" not in s.tools and s.failed is None and ctx.owns(s.tools.get(src["provider"])) \
                and not outstanding(s, For.MODEL):
            out.append((s.tools[src["provider"]], {"op": "prov", "type": "std.model", "def": src["def"]}, For.MODEL, ""))
        if "list" not in s.found:
            out.append((env, {"op": "list"}, For.LIST, ""))
        # an MCP server's tools, from its own listing (SEL15)
        out += [(s.tools[n], {"op": "list"}, For.TOOLS, n) for n in harness.mcp_services(s)
                if f"mcp:{n}" not in s.found and ctx.owns(s.tools.get(n))]
        if files is not None and ctx.owns(files):       # the names, then the front matter of each; the Model loads the rest
            if s.skills and "skills" not in s.found:
                out.append((files, {"op": "list", "path": s.skills}, For.SKILLS, ""))
            out += [(files, {"op": "read", "path": harness.skill_path(s, n), "length": FRONT_MATTER}, For.SKILL, n)
                    for k, step in s.found.items() if step.st is Found.DUE and (n := k.removeprefix("skill:"))]
        return out

    # ---- what they answer -------------------------------------------------------------------------------------------

    @staticmethod
    def looked_up(ctx: HandlerContext[AgentState], name: str, out: dict) -> None:
        s, end = ctx.state, P.ep(P.ok_end(out))
        if end is not None and ctx.owns(end):
            s.tools[name] = end
            return
        s.missing[name] = str(out.get("refused", P.outcome(out)))
        if name in ("model", s.model_source.get("provider")):
            s.failed = f"no model: {s.missing[name]}"

    @staticmethod
    def model_made(ctx: HandlerContext[AgentState], out: dict) -> None:
        end = P.ep(P.ok_end(out))
        if end is not None and ctx.owns(end):
            ctx.state.tools["model"] = end
        else:
            ctx.state.failed = f"no model: {P.outcome(out)}"

    @staticmethod
    def listed(s: AgentState, out: dict) -> None:
        entries = result_of(out).get("entries")
        if not isinstance(entries, list):
            s.found["list"] = Step(Found.FAILED)
            return
        s.services = {e[0]: e[1] for e in entries if isinstance(e, list) and len(e) == 2 and isinstance(e[0], str) and isinstance(e[1], dict)}
        s.found["list"] = Step(Found.DONE)

    @staticmethod
    def tools_listed(s: AgentState, service: str, out: dict) -> None:
        """What could not be had, or not whole, is said in the Model's instructions (``harness.unlisted``)."""
        tools, left, step = result_of(out).get("tools"), result_of(out).get("left_out"), f"mcp:{service}"
        if not isinstance(tools, list) or bounds.size(s.mcp) + bounds.size(tools) > 2 * bounds.result():
            s.found[step] = Step(Found.FAILED, "too large" if P.outcome(out) == "ok" else str(out.get("refused") or P.outcome(out))[:WHY])
            return
        s.mcp[service] = tools
        why = ", ".join(f"{k if harness.NAME.match(k) else 'a tool'} ({v})" for k, v in sorted(left.items())) if isinstance(left, dict) else ""
        s.found[step] = Step(Found.DONE, why[:WHY])

    @staticmethod
    def skills_listed(s: AgentState, out: dict) -> None:
        names = result_of(out).get("names")
        if not isinstance(names, list):
            s.found["skills"] = Step(Found.FAILED)
            return
        valid, cap = [n for n in names if isinstance(n, str) and harness.NAME.match(n)], limits(s)["skills_indexed"]
        s.found |= {f"skill:{n}": Step(Found.DUE) for n in valid[:cap]}
        s.skills_more = max(len(valid) - cap, 0)    # not ignored: said as a count, and found by ``skill__search``
        s.found["skills"] = Step(Found.DONE)

    @staticmethod
    def skill_read(s: AgentState, name: str, path: str, out: dict) -> None:
        text = result_of(out).get("text")
        meta = harness.front_matter(text) if isinstance(text, str) else None
        s.found[f"skill:{name}"] = Step(Found.DONE if meta else Found.FAILED)
        if meta:
            s.skill_index.append({"name": meta["name"], "description": meta["description"][:512], "path": path})


def result_of(out: dict) -> dict:
    """What an ``ok`` answer says, if it is an object; else nothing."""
    said = out.get("ok")
    return said if isinstance(said, dict) else {}
