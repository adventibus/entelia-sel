"""A third party's executor package (tests): ``acme/echo``, one Tool ``acme.echo``. Nothing in the
standard packages knows it; it is installed (this directory on the Workers' path), created by the
system definition and granted to sessions by the Session Provider's configuration."""

from entelia_std import protocol as P
from entelia_std.keyed import Job
from entelia_std.tool import Tool, ToolSteps


class EchoState(ToolSteps):
    format: int = 5


class Echo(Tool[EchoState]):
    type = "acme.echo"
    effect = "read"
    OPS = frozenset({"echo"})

    def invoke(self, s: EchoState, job: Job) -> dict:
        text = job.req.get("text")
        return P.ok({"echo": text.upper()}) if isinstance(text, str) else P.refused("bad_request")
