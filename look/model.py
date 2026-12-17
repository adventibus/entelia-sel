from entelia_model import targets
from entelia_model.protocol import STOPS, request_error
from entelia_std import protocol as P
from entelia_std import runtime

from tool import ToolService, ToolState


class ModelState(ToolState):
    target: dict = {"driver": "scripted"}
    model: str = "echo"
    options: dict = {}


class Model(ToolService):
    type = "std.model"
    State = ModelState
    OPS = frozenset({"infer"})
    effect = "read"                         # asking again costs money and harms nothing

    def invoke(self, s, req):
        if why := request_error(req):
            return P.refused(why)
        backend = targets.resolve(s.target, runtime.config())
        try:
            out = backend.infer(s.model, {"system": req.get("system", ""), "messages": req["messages"],
                                          "tools": req.get("tools", []), "options": s.options})
        except targets.BackendError:
            return P.refused("backend_error")
        return P.ok(out) if out.get("stop") in STOPS else P.refused("backend_error")
