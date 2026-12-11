"""User Interaction (SEL10): questions to the session's user."""

from __future__ import annotations

from typing import Any

from entelia import Endpoint, handle
from entelia_std import protocol as P
from entelia_std.tool import ToolService, ToolState


class InteractionState(ToolState):
    parent: Endpoint | None = None  # the end toward the User executor
    ids: list[Endpoint] = []  # every ι made, never reused


class UserInteraction(ToolService):
    """A question to the session's user (SEL10). The intent commit allocates the request's identity
    ι: a channel made by ``dup`` across the end toward the User executor, which therefore receives
    the far end; the prompt is written on ι. A response read through ι resolves the call once;
    later responses and responses through any other end change nothing."""

    type = "std.ui"
    State = InteractionState
    EFFECT = "nonrepeatable"  # SEL10: the intent comes first; H_NR is vacuous (it invokes nothing)
    OPS = {"ask": "local"}

    def serve(self, tx: Any, job: dict) -> None:
        if self.recorded(tx.state, job) is not None:
            return super().serve(tx, job)
        question = job["req"].get("question")
        if not isinstance(question, str) or not tx.owns(tx.state.parent):
            return self.answer(tx, job, P.refused("bad_request"))
        iota = tx.dup(tx.state.parent)
        tx.send(iota, P.Prompt(question))
        tx.state.record.append({"via": job["via"], "key": job["key"], "req": job["req"], "st": "intent",
                                "out": None, "x": None, "iota": P.ref(iota)})
        tx.state.ids.append(iota)

    def invoke_intent(self, tx: Any) -> None:
        """Not a transition here: an intent is resolved by its response only."""
        raise AssertionError("not a transition of std.ui")

    @handle(P.Respond, when=lambda c, m: c.via in c.state.ids)
    def take_response(self, c: Any, m: P.Respond) -> None:
        for e in c.state.record:
            if e.get("iota") == P.ref(c.via) and e["st"] == "intent":
                out = P.ok({"answer": m.answer, "by": m.principal})
                e["st"], e["out"] = "done", out
                c.state.work.append({"via": e["via"], "key": e["key"], "req": e["req"], "out": out})

    def invoke(self, s: ToolState, job: dict) -> Any:
        raise AssertionError("not invoked")
