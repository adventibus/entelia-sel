"""A third party's executor package (tests): ``acme/echo``, one Tool ``acme.echo``. Nothing in the
standard packages knows it; it is installed (this directory on the Workers' path), created by the
system definition and granted to sessions by the Session Provider's configuration."""

from entelia_std import protocol as P
from entelia_std.tool import ToolService, ToolState


class EchoState(ToolState):
    format: int = 2


class Echo(ToolService):
    type = "acme.echo"
    State = EchoState
    EFFECT = "read"
    OPS = {"echo": "invoke"}

    def invoke(self, s: ToolState, job: dict) -> dict:
        text = job["req"].get("text")
        return P.ok({"echo": text.upper()}) if isinstance(text, str) else P.refused("bad_request")
