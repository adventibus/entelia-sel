"""Computation on files: Workspace and Sandbox, no Agent.

``run {script, output}`` saves a script in the Workspace, runs it in the Sandbox, and reads back the file it wrote.
The two services share files only through the Workspace scope that both were given."""
import posixpath

from entelia import Endpoint, State, StandardExecutor, state
from entelia_std import protocol as P
from entelia_std.keyed import Job, Service, ServiceState


class Task(State):
    job: Job
    next: str                               # what to ask for now; "" while an answer is awaited
    exit: int | None = None


class RunnerState(ServiceState):
    files: Endpoint | None = None
    sandbox: Endpoint | None = None
    folder: str = "/"
    tasks: dict[str, Task] = {}
    count: int = 0


class ScriptRunner(Service[RunnerState], StandardExecutor[RunnerState]):
    type = "example.script_runner"
    OPS = frozenset({"run"})
    INIT = ("files", "sandbox", "folder")

    def waiting(self, s):
        return [*super().waiting(s), *(t.job for t in s.tasks.values())]

    def needs(self, s):
        return super().needs(s) | {s.files, s.sandbox} | {t.job.via for t in s.tasks.values()}

    def asked(self, ctx, job):
        s = ctx.state
        if not all(isinstance(job.req.get(k), str) for k in ("script", "output")):
            return self.answer_later(ctx, job, P.refused("bad_request"))
        s.tasks[str(s.count)] = Task(job, "save")
        s.count += 1

    def answered(self, ctx, key, call, out):
        s, name = ctx.state, call.about
        t = s.tasks[name]
        match P.outcome(out), call.purpose:
            case "ok", "save":
                t.next = "execute"
            case "ok", "execute":           # a script that failed is a result, like one that did not
                t.exit, t.next = out["ok"]["exit"], "collect"
            case "ok", "collect":
                self.end(ctx, name, P.ok({"exit": t.exit, "output": out["ok"]["text"]}))
            case "refused", "collect":      # it ran, and wrote no such file
                self.end(ctx, name, P.ok({"exit": t.exit, "output": None}))
            case "refused", _:              # the script did not run
                self.end(ctx, name, P.refused(f"{call.purpose}: {out['refused']}"))
            case _:
                self.end(ctx, name, P.UNCERTAIN)

    def end(self, ctx, name, out):
        self.answer_later(ctx, ctx.state.tasks.pop(name).job, out)

    @state
    def serve(self, ctx):
        s = ctx.state
        for name, t in s.tasks.items():
            script = posixpath.join(s.folder, f"job-{name}.sh")
            match t.next:
                case "save":
                    self.call(ctx, s.files, {"op": "write", "path": script, "text": t.job.req["script"]}, "save", name)
                case "execute":
                    self.call(ctx, s.sandbox, {"op": "run", "argv": ["sh", posixpath.basename(script)], "cwd": s.folder}, "execute", name)
                case "collect":
                    self.call(ctx, s.files, {"op": "read", "path": posixpath.join(s.folder, t.job.req["output"])}, "collect", name)
            t.next = ""
        self.tend(ctx)
