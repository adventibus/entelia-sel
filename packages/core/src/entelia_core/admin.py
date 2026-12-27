"""The administrator's User executor (Core C7, the operator's entry; admin.md Part II-A). It is exposed under the alias
``admin``; its inputs are the operator's, authenticated by the alias credential, outside the model.

- ``{"op": "call", "key", "to", "req", "give"?}``: a keyed call through the end named ``to``: one of its initial
  state, or one an earlier answer gave, named by that call's key. ``give`` names an end handed over with the call
  in the same commit (C3.3), whose reference the request carries as ``ep``.
- ``{"op": "deliver", "key", "to", "registry"}``: an environment (C6.1 E3) for the child behind the handover end
  ``to``: a new end across the registry end ``registry``, handed over with ``env(d)`` in one commit.
- ``{"op": "give_back", "key", "name"}``: the held end ``name`` back to its service. From its turn the name is no
  longer usable (``SERVE`` moves the end to ``returning``); ``RETURN`` gives it back once no call of its own is open
  through it, without holding back later orders.
- ``{"op": "forget", "key", "keys"}``: those results and notes dropped.
- ``{"op": "end", "key"}``: no new order is taken; once no call is outstanding every end goes back and it ends.

An answer is kept in ``results`` under the operator's key, for the operator to read (K4 egress), and every end
it names (``ep``, ``left``, ``resolvers``) is kept in ``ends``, within the answer's room: an answer and the ends it
keeps fit ``bounds.result`` together, else it is ``too_large {bytes, outcome, kept}`` and the ends beyond the room go
back to their services. A key is used once: an input whose key is waiting, outstanding, being given back, answered
or noted changes nothing.

**Admission** (C1). An order is taken only with fewer than ``limits.keys`` keys held and with room reserved for
its result (``bounds.result`` for every call outstanding, every ``call`` order not yet sent, and this one); otherwise
it is answered ``refused(no_room)``. Short results (``no_room``, ``bad_order``, ``ending``, and the answers of
``forget`` and ``end``) are kept in the notes ring of at most ``limits.notes``, until forgotten; an unread note is
never overwritten: with the ring full an input is consumed unrecorded and counted (``refused``). The input API in
front of the alias keeps inputs out while the ring is full (it reads ``notes``): a trust boundary outside the
model."""
from __future__ import annotations

import enum

from entelia.raw import Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, on_input, state
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.inputs import json_input
from entelia_std.keyed import Service, ServiceState

KEY_LONGEST, FORGET_MOST = 128, 256


class Phase(enum.Enum):                     # the control state (admin.md A.5): one responsibility each
    SERVE = "serve"                         # carry out the orders taken; also after ``end``
    RETURN = "return"                       # give back the ends due to go back whose calls are all answered
    ENDING = "ending"                       # give every end back, once ``end`` was taken and nothing is outstanding
    ENDED = "ended"


class Order(State):                         # an input taken, and not carried out yet
    key: str
    kind: str                               # call, deliver or give_back
    to: str | None = None                   # the end called or delivered through, or given back
    req: dict | None = None                 # a call's request
    give: str | None = None
    registry: str | None = None


class Returning(State):                     # an end due to go back: ordered back (``key``), or beyond an answer's room
    key: str | None
    end: Endpoint


class Note(State):                          # a short result, in the notes ring
    key: str
    out: dict


class Limits(State):                        # reference-implementation defaults (README §8a), committed at creation
    keys: int = 256                         # orders, calls and results held together
    notes: int = 64                         # the notes ring


class AdminState(ServiceState):
    format: int = 6
    phase: Phase = Phase.SERVE
    ending: bool = False                    # the operator's ``end`` was taken: no new order, then every end goes back
    ends: dict[str, Endpoint] = {}          # what it calls through, by name
    orders: list[Order] = []
    returning: list[Returning] = []         # ends due to go back, given back by RETURN
    results: dict[str, dict] = {}
    notes: list[Note] = []
    limits: Limits = Limits()
    refused: int = 0                        # inputs consumed unrecorded: the ring was full (the input API's limit not kept)


class AdminUser(Service[AdminState], StandardExecutor[AdminState]):
    type = "std.admin"
    control_field = "phase"
    INIT = ("ends", "limits")
    HISTORY = ("links", "results")

    def check(self, before, after):
        """A key waits, is asked, is answered or is noted: one of them; the ring never exceeds its bound."""
        open_ = [o.key for o in after.orders] + [c.about for c in after.calls.values()] \
            + [r.key for r in after.returning if r.key is not None]
        noted = [n.key for n in after.notes]
        return super().check(before, after) and len(set(open_)) == len(open_) and len(set(noted)) == len(noted) \
            and not {r.end for r in after.returning} & set(after.ends.values()) \
            and not set(open_) & set(after.results) and not (set(open_) | set(after.results)) & set(noted) \
            and len(after.notes) <= after.limits.notes \
            and (before is None or after.calls.keys() <= before.calls.keys() or before.phase is Phase.SERVE) \
            and (before is None or before.ending <= after.ending)    # a call is started only by SERVE; ``ending`` never undone

    def needs(self, s):
        return super().needs(s) | set(s.ends.values()) | {r.end for r in s.returning}

    def accepts_input(self, s) -> bool:
        return s.phase is not Phase.ENDED

    # ---- what arrives -------------------------------------------------------------------------
    def used(self, s, key) -> bool:
        return key in s.results or any(o.key == key for o in s.orders) or any(c.about == key for c in s.calls.values()) \
            or any(r.key == key for r in s.returning) or any(n.key == key for n in s.notes)

    def note(self, s, key, out) -> bool:
        """A short result, if the ring has room; never over an unread one. Whether it was kept."""
        if len(s.notes) < s.limits.notes:
            s.notes.append(Note(key, out))
            return True
        s.refused += 1
        return False

    def held(self, s) -> int:
        return len(s.orders) + sum(c.purpose == "order" for c in s.calls.values()) + len(s.results) \
            + sum(r.key is not None for r in s.returning)

    def fits(self, s, order: Order) -> bool:
        """Room for this order's result, beside that of every call outstanding and every call order not yet sent (C1)."""
        reserved = len(s.calls) + sum(o.kind == "call" for o in s.orders) + 1
        return self.held(s) < s.limits.keys \
            and bounds.size(s.to_value()) + bounds.size(order.to_value()) + bounds.result() * reserved <= bounds.state()

    @on_input()
    def on_order(self, ctx: HandlerContext[AdminState], body: bytes):
        s, x = ctx.state, json_input(body)
        if x is None:
            return                          # not an order at all: nothing to record it under
        key = x.get("key")
        if not isinstance(key, str) or len(key) > KEY_LONGEST or self.used(s, key):
            return
        op = x["op"]
        if op == "forget":                  # always taken: it is how room is made
            keys = x.get("keys")
            if not isinstance(keys, list) or len(keys) > FORGET_MOST or not all(isinstance(k, str) for k in keys):
                self.note(s, key, P.refused("bad_order"))
                return
            s.results = {k: v for k, v in s.results.items() if k not in keys}
            s.notes = [n for n in s.notes if n.key not in keys]
            self.note(s, key, P.ok())
            return
        if s.ending:
            self.note(s, key, P.refused("ending"))
            return
        if op == "end":
            if self.note(s, key, P.ok()):   # with the ring full it has no effect (admin.md §4.1)
                s.ending = True             # SERVE finishes what was taken, then enters ENDING
            return
        order = self.order(key, x)
        if order is None:
            self.note(s, key, P.refused("bad_order"))
            return
        if not self.fits(s, order):
            self.note(s, key, P.refused("no_room"))
            return
        s.orders.append(order)

    @staticmethod
    def order(key: str, x: dict) -> Order | None:
        name = lambda field: x[field] if isinstance(x.get(field), str) else None    # noqa: E731
        req = x.get("req")
        if x["op"] == "call" and name("to") and isinstance(req, dict) and isinstance(req.get("op"), str) \
                and (x.get("give") is None or name("give")):
            return Order(key, "call", name("to"), req, name("give"))
        if x["op"] == "deliver" and name("to") and name("registry"):
            return Order(key, "deliver", name("to"), registry=name("registry"))
        if x["op"] == "give_back" and name("name"):
            return Order(key, "give_back", name("name"))
        return None

    def answered(self, ctx: HandlerContext[AdminState], key, call, out):
        """H8: the answer under the operator's key, and the owned ends it names (``ep``, ``left``, ``resolvers``) kept
        by name, within the answer's room (admin.md §5.1): whole if the answer and its ends fit ``bounds.result``
        together; else ``too_large {bytes, outcome, kept}``, with the ends that fit kept and the rest due to go back."""
        s = ctx.state
        ok = out["ok"] if P.outcome(out) == "ok" and isinstance(out["ok"], dict) else {}
        left = ok["left"] if isinstance(ok.get("left"), dict) else {}       # other ends given back with the answer
        resolvers = ok["resolvers"] if isinstance(ok.get("resolvers"), list) else []
        named = [(call.about, ok.get("ep")), *((f"{call.about}:{n}", r) for n, r in left.items()),
                 *((f"{call.about}:resolver:{i}", r.get("ep")) for i, r in enumerate(resolvers) if isinstance(r, dict))]
        owned = list({end: name for name, r in named if (end := P.ep(r)) is not None and ctx.owns(end)}.items())
        held = lambda end, name: bounds.size({name: P.ref(end)})       # noqa: E731  # what keeping it adds to the state
        n = bounds.size(out)
        if n + sum(held(*x) for x in owned) <= bounds.result():
            s.ends.update({name: end for end, name in owned})
            s.results[call.about] = out
            return
        room, kept = bounds.result() - bounds.size({"too_large": {"bytes": n, "outcome": P.outcome(out), "kept": []}}), []
        for end, name in owned:
            cost = held(end, name) + bounds.size(name) + 1                  # in ``ends``, and its name in ``kept``
            if cost <= room:
                room -= cost
                s.ends[name] = end
                kept.append(name)
            else:
                s.returning.append(Returning(None, end))
        s.results[call.about] = {"too_large": {"bytes": n, "outcome": P.outcome(out), "kept": kept}}

    # ---- what it does -------------------------------------------------------------------------
    def returns_due(self, s) -> list[Returning]:
        """The ends due to go back with no call of ours outstanding through them."""
        return [r for r in s.returning if not any(c.to == r.end for c in s.calls.values())]

    @state(Phase.SERVE)
    def serve(self, ctx: TransitionContext[AdminState]):
        """Waits for: orders (inputs), replies. Sends: each order's call or delivery, one order a commit (a
        ``give_back`` moves its end to ``returning``); then the keyed bookkeeping. Next: RETURN if an end due to go back
        has no call of ours outstanding; ENDING once ``end`` was taken and nothing is outstanding; else SERVE (rests)."""
        s = ctx.state
        self.carry_out_all(ctx)
        self.tend(ctx)
        if self.returns_due(s):
            return ctx.enter(Phase.RETURN)
        if s.ending and not s.orders and not s.calls and not s.answers and not s.returning:
            ctx.enter(Phase.ENDING)

    @state(Phase.RETURN)
    def return_ends(self, ctx: TransitionContext[AdminState]):
        """Waits for: an end due to go back whose calls of ours are all answered. Sends: each such end over itself (a
        keyed one's result ``ok {}``), all in one commit. Next: SERVE."""
        s = ctx.state
        self.tend(ctx)
        for r in self.returns_due(s):
            if ctx.owns(r.end):
                ctx.transfer(r.end, via=r.end)
            if r.key is not None:
                s.results[r.key] = P.ok()
            s.returning.remove(r)
        ctx.enter(Phase.SERVE)

    @state(Phase.ENDING)
    def ending(self, ctx: TransitionContext[AdminState]):
        """Waits for: nothing outstanding. Sends: every end, over itself. Next: ENDED; SERVE if anything is
        outstanding again (a reply or a refusal noted since)."""
        s = ctx.state
        self.tend(ctx)
        if s.orders or s.calls or s.answers or s.returning:
            return ctx.enter(Phase.SERVE)
        s.ends = {}
        self.give_back(ctx)
        ctx.enter(Phase.ENDED)

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[AdminState]):
        """Waits for: no end in view. Then terminates."""
        if not ctx.view.endpoints:
            ctx.terminate()

    def carry_out_all(self, ctx: TransitionContext[AdminState]):
        """Each order, in input order, one a commit."""
        s = ctx.state
        for order in list(s.orders):
            s.orders.remove(order)
            self.carry_out(ctx, order)
            ctx.commit()

    def carry_out(self, ctx: TransitionContext[AdminState], order):
        s = ctx.state
        to, registry, gift = (s.ends.get(n) for n in (order.to or "", order.registry or "", order.give or ""))
        wanted = [to, *([registry] if order.kind == "deliver" else []), *([gift] if order.give else [])]
        if to is None or not all(ctx.owns(e) for e in wanted) or gift is not None and gift == to:
            s.results[order.key] = P.refused("no_such_end")
        elif order.kind == "give_back":     # at its turn: no later order uses it; RETURN gives it back when it may
            del s.ends[order.to]
            s.returning.append(Returning(order.key, to))
        elif order.kind == "deliver":
            assert registry is not None     # in wanted, so owned
            new = ctx.duplicate(registry)
            ctx.transfer(new, via=to)
            ctx.send(to, P.Env(P.ref(new)))
            s.results[order.key] = P.ok({"d": P.ref(new)})
        else:
            req = order.req
            assert req is not None          # a call order has one
            if gift is not None:
                req = {**req, "ep": P.ref(gift)}
                del s.ends[order.give]
                ctx.transfer(gift, via=to)
            self.call(ctx, to, req, "order", order.key)
