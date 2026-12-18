"""The administrator's User executor (Core C7, the operator's entry). It is exposed under the alias ``admin``;
its inputs are the operator's, authenticated by the alias credential, outside the model.

- ``{"op": "call", "key", "to", "req", "give"?}``: a keyed call through the end named ``to``: one of its initial
  state, or one an earlier answer gave, named by that call's key. ``give`` names an end handed over with the call
  in the same commit (C3.3), whose reference the request carries as ``ep``.
- ``{"op": "deliver", "key", "to", "registry"}``: an environment (C6.1 E3) for the child behind the handover end
  ``to``: a new end across the registry end ``registry``, handed over with ``env(d)`` in one commit.

An answer is kept in ``results`` under the operator's key, for the operator to read (K4 egress), and every end
it gives is kept in ``ends``. A key is used once: an input whose key waits or is answered changes nothing."""
from __future__ import annotations

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, on_input, state
from entelia_std import protocol as P
from entelia_std.inputs import json_input
from entelia_std.keyed import Service, ServiceState


class Order(State):                         # an input taken, and not carried out yet
    key: str
    to: str | None
    req: dict | None = None                 # a call; without one, a delivery
    give: str | None = None
    registry: str | None = None


class AdminState(ServiceState):
    format: int = 3
    ends: dict[str, Endpoint] = {}          # what it calls through, by name
    orders: list[Order] = []
    results: dict[str, dict] = {}


class AdminUser(Service[AdminState], StandardExecutor[AdminState]):
    type = "std.admin"
    INIT = ("ends",)
    HISTORY = ("links", "results")

    def check(self, before, after):
        """A key waits, is asked, or is answered: one of them."""
        open_ = [o.key for o in after.orders] + [c.about for c in after.calls.values()]
        return super().check(before, after) and len(set(open_)) == len(open_) and not set(open_) & set(after.results)

    def needs(self, s):
        return super().needs(s) | set(s.ends.values())

    @on_input()
    def on_order(self, ctx: HandlerContext[AdminState], body: bytes):
        s, x = ctx.state, json_input(body)
        if x is None:
            return
        key = x.get("key")
        if not isinstance(key, str) or key in s.results or key in [o.key for o in s.orders] + [c.about for c in s.calls.values()]:
            return
        name = lambda field: x[field] if isinstance(x.get(field), str) else None    # noqa: E731
        req = x.get("req")
        if x["op"] == "deliver":
            s.orders.append(Order(key, name("to"), registry=name("registry")))
        elif x["op"] == "call" and isinstance(req, dict) and isinstance(req.get("op"), str):
            s.orders.append(Order(key, name("to"), req, x.get("give") and str(x["give"])))

    def answered(self, ctx: HandlerContext[AdminState], key, call, out):
        s = ctx.state
        s.results[call.about] = out
        ok = out["ok"] if P.outcome(out) == "ok" and isinstance(out["ok"], dict) else {}
        left = ok["left"] if isinstance(ok.get("left"), dict) else {}       # other ends given back with the answer
        for name, r in [(call.about, ok.get("ep")), *((f"{call.about}:{n}", r) for n, r in left.items())]:
            if (end := P.ep(r)) is not None and ctx.owns(end):
                s.ends[name] = end

    @state
    def serve(self, ctx: TransitionContext[AdminState]):
        s = ctx.state
        while s.orders:                     # one a commit
            order = s.orders.pop(0)
            self.carry_out(ctx, order)
            ctx.commit()
        self.tend(ctx)

    def carry_out(self, ctx: TransitionContext[AdminState], order):
        s = ctx.state
        to, registry, gift = (s.ends.get(n) for n in (order.to, order.registry, order.give))
        wanted = [to, *([registry] if order.req is None else []), *([gift] if order.give else [])]
        if to is None or not all(ctx.owns(e) for e in wanted) or gift is not None and gift == to:
            s.results[order.key] = P.refused("no_such_end")
        elif order.req is None:
            assert registry is not None     # in wanted, so owned
            new = ctx.duplicate(registry)
            ctx.transfer(new, via=to)
            ctx.send(to, P.Env(P.ref(new)))
            s.results[order.key] = P.ok({"d": P.ref(new)})
        else:
            req = order.req
            if gift is not None:
                req = {**req, "ep": P.ref(gift)}
                del s.ends[order.give]
                ctx.transfer(gift, via=to)
            self.call(ctx, to, req, "order", order.key)
