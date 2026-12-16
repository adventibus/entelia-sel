"""User Interaction (SEL10): questions to the session's user."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, OWN, Endpoint, handle, transition
from entelia_std import protocol as P
from entelia_std.base import Standard
from entelia_std.fragments import Answers, Invalid, Returned, Server, Stoppable
from entelia_std.tool import KEYED, Tool, ToolState, first


class InteractionState(ToolState):
    parent: Endpoint | None = None  # the end toward the User executor
    ids: list[Endpoint] = []  # every ι made, never reused
    closing: str | None = None  # stopped by its User executor at the session's end: stopping, ended


OPS = {"ask": "local"}


class UserInteraction(Standard):
    """A question to the session's user (SEL10). The intent commit allocates the request's identity
    ι: a channel made by ``dup`` across the end toward the User executor, which therefore receives
    the far end; the prompt is written on ι. A response read through ι resolves the call once;
    later responses and responses through any other end change nothing.

    **Construction** (construction-review.md F6): the Tool's keyed record and intake with no
    invocation edges (``Tool(None, …)``), and its own prompt graph: ``ask`` takes ``work accepted →
    ABSENT`` and ``record ABSENT → intent`` (ι made, the prompt written); ``take_response`` takes
    ``intent → done`` through ι, and the answer is written by ``send_answers``. Nothing is
    invoked: H_NR is vacuous. A repeated ``ask`` is answered ``uncertain`` while open."""

    type = "std.ui"
    State = InteractionState
    uses_env = False
    keyed = KEYED
    # Stoppable: at the session's end its User executor stops it; an unanswered question is no
    # effect, so it does not hold the ending
    fragments = (Server(set(OPS)), OWN, Tool(None, OPS), Returned(("record", "ids")), Stoppable("parent"), Invalid)

    @transition(moves={"work": [("accepted", ABSENT)], "record": [(ABSENT, "intent")]},
                when=lambda g: first(g, "accepted") is not None)
    def ask(self, tx: Any) -> None:
        job = first(tx, "accepted")
        tx.state.work.remove(job)
        job = {k: job[k] for k in ("via", "key", "req")}
        question = job["req"].get("question")
        if not isinstance(question, str) or not tx.owns(tx.state.parent):
            return Answers.reply(tx, job, P.refused("bad_request"))
        iota = tx.dup(tx.state.parent)
        tx.send(iota, P.Prompt(question))
        tx.state.record.append({**job, "st": "intent", "out": None, "x": None, "iota": P.ref(iota)})
        tx.state.ids.append(iota)

    @handle(P.Respond, moves={"record": [("intent", "done")]}, when=lambda c, m: c.via in c.state.ids)
    def take_response(self, c: Any, m: P.Respond) -> None:
        for e in c.state.record:
            if e.get("iota") == P.ref(c.via) and e["st"] == "intent":
                out = P.ok({"answer": m.answer, "by": m.principal})
                e["st"], e["out"] = "done", out
                Answers.queue(c, e["via"], e["key"], e["req"], out)
