"""A credentialed outside tool: Auth and MCP, no Agent.

``count {text}`` calls an MCP tool as the principal its Auth end is bound to. It holds a reference to a
credential, never the secret. The reference is asked for once and shared by every request."""
import enum

from entelia import Endpoint, StandardExecutor, state
from entelia_std import protocol as P
from entelia_std.keyed import Job, Service, ServiceState


class Access(enum.Enum):
    NONE = "none"
    ASKED = "asked"
    HELD = "held"


class WordCountState(ServiceState):
    auth: Endpoint | None = None
    mcp: Endpoint | None = None
    access: Access = Access.NONE
    cred: str | None = None
    due: list[Job] = []
    open: dict[str, Job] = {}
    count: int = 0


class WordCount(Service[WordCountState], StandardExecutor[WordCountState]):
    type = "example.word_count"
    OPS = frozenset({"count"})
    INIT = ("auth", "mcp")

    def waiting(self, s):
        return [*super().waiting(s), *s.due, *s.open.values()]

    def needs(self, s):
        return super().needs(s) | {s.auth, s.mcp} | {j.via for j in [*s.due, *s.open.values()]}

    def asked(self, ctx, job):
        if not isinstance(job.req.get("text"), str):
            return self.answer_later(ctx, job, P.refused("bad_request"))
        ctx.state.due.append(job)

    def answered(self, ctx, key, call, out):
        s = ctx.state
        if call.purpose == "credential":
            s.cred = out["ok"].get("cred") if "ok" in out else None
            s.access = Access.HELD if s.cred else Access.NONE
            if s.cred is None:              # nothing was sent for any of them
                why = "authorization needed" if "ok" in out else out.get("refused", "unknown")
                while s.due:
                    self.answer_later(ctx, s.due.pop(0), P.refused(f"credential: {why}"))
            return
        job = s.open.pop(call.about)
        if "refused" in out:
            if out["refused"] == "bad_credential":
                s.access, s.cred = Access.NONE, None    # the next request asks for a new one
            out = P.refused(f"tool: {out['refused']}")
        elif "uncertain" in out:            # the tool may have run: whoever asked must know that
            out = P.UNCERTAIN
        self.answer_later(ctx, job, out)

    @state
    def serve(self, ctx):
        s = ctx.state
        if s.due and s.access is Access.NONE:
            self.call(ctx, s.auth, {"op": "acquireCredential", "resource": "mcp"}, "credential")
            s.access = Access.ASKED
        while s.due and s.access is Access.HELD:
            job, name = s.due.pop(0), str(s.count)
            s.count, s.open[name] = s.count + 1, job
            self.call(ctx, s.mcp, {"op": "invoke", "operation": "word_stats", "input": {"text": job.req["text"]},
                                   "cred": s.cred}, "invoke", name)
        self.tend(ctx)
