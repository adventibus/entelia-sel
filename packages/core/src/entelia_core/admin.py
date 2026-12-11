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
"""

from __future__ import annotations

from typing import Any

from entelia import Endpoint, Idle, on_input, transition
from entelia_std import protocol as P
from entelia_std.base import Std, StdState, free, json_input


class AdminState(StdState):
    ends: dict[str, Endpoint] = {}  # the ends it calls through, by name
    pending: dict = {}  # key → {to, req, give, sent} or {deliver, to, registry, sent}
    results: dict = {}  # key → out


class AdminUser(Std):
    type = "std.admin"
    State = AdminState
    idle = Idle.RELEASE  # exposed: never rests (K4)
    uses_env = False

    @on_input(bytes, when=lambda c, body: json_input(body) is not None)
    def take_input(self, c: Any, body: bytes) -> None:
        value, s = json_input(body), c.state
        key = value.get("key")
        if value.get("op") == "deliver" and isinstance(key, str) and key not in s.results:
            s.pending[key] = {"deliver": True, "to": value.get("to"), "registry": value.get("registry"), "sent": False}
        elif value.get("op") == "call" and isinstance(key, str) and key not in s.results and key not in s.pending \
                and isinstance(value.get("req"), dict) and isinstance(value["req"].get("op"), str):
            s.pending[key] = {"to": value.get("to"), "req": value["req"], "give": value.get("give"), "sent": False}

    @transition(when=lambda g: free(g) and any(not c["sent"] for c in g.state.pending.values()))
    def send_next(self, tx: Any) -> None:
        key, c = next((k, c) for k, c in tx.state.pending.items() if not c["sent"])
        if c.get("deliver"):
            self.deliver(tx, key, c)
        else:
            self.call(tx, key, c)

    @staticmethod
    def deliver(tx: Any, key: str, c: dict) -> None:
        s = tx.state
        del s.pending[key]
        to, r = s.ends.get(c["to"]), s.ends.get(c["registry"])
        if not tx.owns(to) or not tx.owns(r):
            s.results[key] = P.refused("no_such_end")
            return
        d = tx.dup(r)
        tx.xfer(d, to)
        tx.send(to, P.Env(P.ref(d)))
        s.results[key] = P.ok({"d": P.ref(d)})

    def call(self, tx: Any, key: str, c: dict) -> None:
        s = tx.state
        to = s.ends.get(c["to"])
        give = s.ends.get(c["give"]) if c["give"] else None
        if not tx.owns(to) or (c["give"] and not tx.owns(give)):
            del s.pending[key]
            s.results[key] = P.refused("no_such_end")
            return
        c["sent"] = True
        req = c["req"]
        if give is not None:  # transferred with the call, named by the request (C3.3)
            req = {**req, "ep": P.ref(give)}
            del s.ends[c["give"]]
            tx.xfer(give, to)
        self.send_call(tx, to, req, request=key)

    def on_reply(self, c: Any, call: dict, m: P.Reply) -> None:
        key = call["request"]
        c.state.pending.pop(key, None)
        c.state.results[key] = m.out
        end = P.ep(P.ok_end(m.out))
        if end is not None and c.owns(end):
            c.state.ends[key] = end
        left = m.out["ok"].get("left") if P.outcome(m.out) == "ok" and isinstance(m.out["ok"], dict) else None
        for name, r in (left.items() if isinstance(left, dict) else []):  # other ends given back with it
            if c.owns(P.ep(r)):
                c.state.ends[f"{key}:{name}"] = P.ep(r)
