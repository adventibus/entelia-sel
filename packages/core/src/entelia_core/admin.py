"""The administrator's User executor (Core C7, the operator's entry; docs/spec/programs.md §4).

Exposed (alias ``admin``); its inputs are ``{"op": "call", "key", "to", "req", "give"?}``: a keyed
call through the end named ``to`` (an end of its initial state, or one an earlier call's answer
gave, named by that call's key); ``give`` names an end transferred with the call in the same commit
(C3.3), whose reference the request carries as ``ep``. Answers are kept in its data under the
caller's key, for the operator to observe (K4 egress). Authentication is the alias credential: the
operator's, outside the model.

``{"op": "deliver", "key", "to", "registry"}`` delivers an environment (C6.1 E3, inheritance) to the
child behind the handover end ``to``: a new end across the registry end ``registry``, transferred
over ``to`` with ``env(d)`` in one commit.

**Construction** (construction-review.md R3): the operator's keyed operations, over
``pending[key].status``: ``ABSENT → queued`` at intake (a key already pending or answered is
not admitted again), ``queued → sent`` when the call is written, ``queued → ABSENT`` when it is
answered at once (a delivery, or a refusal ``no_such_end``), ``sent → ABSENT`` when its reply
comes. A key is never both pending and answered (``answered_once``). Calls to it are refused
``unknown_op``; replies are read only as answers to its own calls.
"""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, OWN, Endpoint, Idle, Keyed, handle, invariant, on_input, transition
from entelia_std import protocol as P
from entelia_std.base import Standard, StdState, json_input
from entelia_std.fragments import Caller, Invalid, Server


class AdminState(StdState):
    format: int = 2
    ends: dict[str, Endpoint] = {}  # the ends it calls through, by name
    pending: dict = {}  # key → {status, to, req, give} or {status, deliver, to, registry}
    results: dict = {}  # key → out


def answered_once(s: Any) -> bool:
    """A key is never both pending and answered."""
    return not set(s.pending) & set(s.results)


def queued(g: Any, deliver: bool) -> str | None:
    return next((k for k, c in g.state.pending.items() if c["status"] == "queued" and bool(c.get("deliver")) == deliver),
                None)


class AdminUser(Standard):
    type = "std.admin"
    State = AdminState
    idle = Idle.RELEASE  # exposed: never rests (K4)
    uses_env = False
    keyed = (Keyed("pending", status="status"),)
    fragments = (Server(set()), OWN, Caller, Invalid)
    INIT = ("ends",)  # the operator's operations and answers start empty

    @invariant(reads=("pending", "results"))
    def keys_answered_once(self, s: AdminState) -> bool:
        return answered_once(s)

    @on_input(bytes, when=lambda c, body: json_input(body) is not None, moves={"pending": [(ABSENT, "queued")]})
    def take_input(self, c: Any, body: bytes) -> None:
        value, s = json_input(body), c.state
        key = value.get("key")
        if not isinstance(key, str) or key in s.results or key in s.pending:
            return
        if value.get("op") == "deliver":
            s.pending[key] = {"status": "queued", "deliver": True, "to": value.get("to"),
                              "registry": value.get("registry")}
        elif value.get("op") == "call" and isinstance(value.get("req"), dict) and isinstance(value["req"].get("op"), str):
            s.pending[key] = {"status": "queued", "to": value.get("to"), "req": value["req"], "give": value.get("give")}

    @transition(moves={"pending": [("queued", ABSENT)]}, when=lambda g: queued(g, True) is not None)
    def deliver(self, tx: Any) -> None:
        """A new end across the registry end, transferred over the handover end with ``env(d)``."""
        s = tx.state
        key = queued(tx, True)
        c = s.pending.pop(key)
        to, r = s.ends.get(c["to"]), s.ends.get(c["registry"])
        if not tx.owns(to) or not tx.owns(r):
            s.results[key] = P.refused("no_such_end")
            return
        d = tx.dup(r)
        tx.xfer(d, to)
        tx.send(to, P.Env(P.ref(d)))
        s.results[key] = P.ok({"d": P.ref(d)})

    @transition(moves={"pending": [("queued", "sent"), ("queued", ABSENT)]}, when=lambda g: queued(g, False) is not None)
    def call(self, tx: Any) -> None:
        s = tx.state
        key = queued(tx, False)
        c = s.pending[key]
        to = s.ends.get(c["to"])
        give = s.ends.get(c["give"]) if c["give"] else None
        if not tx.owns(to) or (c["give"] and not tx.owns(give)):
            del s.pending[key]
            s.results[key] = P.refused("no_such_end")
            return
        c["status"] = "sent"
        req = c["req"]
        if give is not None:  # transferred with the call, named by the request (C3.3)
            req = {**req, "ep": P.ref(give)}
            del s.ends[c["give"]]
            tx.xfer(give, to)
        Caller.send(tx, to, req, "admin.call", request=key)

    @handle(P.Reply, moves={"pending": [("sent", ABSENT)]}, when=Caller.replies("admin.call"))
    def answered(self, c: Any, m: P.Reply) -> None:
        key = Caller.take(c, m)["request"]
        del c.state.pending[key]
        c.state.results[key] = m.out
        end = P.ep(P.ok_end(m.out))
        if end is not None and c.owns(end):
            c.state.ends[key] = end
        left = m.out["ok"].get("left") if P.outcome(m.out) == "ok" and isinstance(m.out["ok"], dict) else None
        for name, r in (left.items() if isinstance(left, dict) else []):  # other ends given back with it
            if c.owns(P.ep(r)):
                c.state.ends[f"{key}:{name}"] = P.ep(r)
