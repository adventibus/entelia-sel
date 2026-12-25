"""Document analysis: Workspace and Model, no Agent.

``analyse {path}`` reads a file and answers with the model's summary. Requests run in parallel."""
from entelia import Endpoint, StandardExecutor, state
from entelia_std import protocol as P
from entelia_std.keyed import Job, Service, ServiceState


class AnalystState(ServiceState):
    files: Endpoint | None = None       # a Workspace end: what may be read is that end's scope
    model: Endpoint | None = None
    due: list[Job] = []                 # accepted, nothing asked yet
    texts: dict[str, str] = {}          # read, the model not asked yet; by our name for the request
    open: dict[str, Job] = {}           # not answered yet
    count: int = 0


class Analyst(Service[AnalystState], StandardExecutor[AnalystState]):
    type = "example.analyst"
    OPS = frozenset({"analyse"})
    INIT = ("files", "model")

    def waiting(self, s):
        return [*super().waiting(s), *s.due, *s.open.values()]

    def needs(self, s):
        return super().needs(s) | {s.files, s.model} | {j.via for j in [*s.due, *s.open.values()]}

    def asked(self, ctx, job):
        if not isinstance(job.req.get("path"), str):
            return self.answer_later(ctx, job, P.refused("bad_request"))
        ctx.state.due.append(job)

    def answered(self, ctx, key, call, out):
        s, name = ctx.state, call.about
        match P.outcome(out), call.purpose:
            case "ok", "read":
                s.texts[name] = out["ok"]["text"]
            case "ok", "infer":
                self.answer_later(ctx, s.open.pop(name), P.ok({"summary": out["ok"]["text"]}))
            case "refused", _:
                self.answer_later(ctx, s.open.pop(name), P.refused(f"{call.purpose}: {out['refused']}"))
            case _:                         # not known, and so said: never turned into a refusal
                self.answer_later(ctx, s.open.pop(name), P.UNCERTAIN)

    @state
    def serve(self, ctx):
        s = ctx.state
        while s.due:
            job, name = s.due.pop(0), str(s.count)
            s.count, s.open[name] = s.count + 1, job
            self.call(ctx, s.files, {"op": "read", "path": job.req["path"]}, "read", name)
        for name in list(s.texts):
            text = "Summarise: " + s.texts.pop(name)
            self.call(ctx, s.model, {"op": "infer", "messages": [{"role": "user", "text": text}]}, "infer", name)
        self.tend(ctx)
