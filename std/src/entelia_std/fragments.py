"""Construction parts of the standard programs (docs/plans/construction-review.md §4.1).

Each is an SDK ``Fragment`` (sdk.md §7.5): rules and helpers a program lists in ``fragments``, with
the state fields it writes. None decides a program's control: a program declares its own
handlers and transitions and uses these for what every program does alike.

- ``Caller`` (SEL3): keyed calls, numbered from ``ctr`` (never reused, restores included). A
  reply is the answer to an outstanding call only if it arrives through that call's end, with its
  key, **echoing its request** (C3.4). Each call carries a ``purpose``. A program reads a reply with
  its own handler, guarded by ``Caller.replies(purpose)``, and consumes the call with
  ``Caller.take``. A handler that does not admit the reply in the present state leaves it unread
  (deferred, C9 P-3). A reply that answers no outstanding call is a duplicate or invalid (keys are
  never reused): ``stray_reply`` reads it and counts it.
- ``Server(ops)`` (SEL3, the serving side; ``Answers`` with the operations): handlers cannot
  write, so a handler that decides an answer queues it (``Answers.queue``), and ``send_answers``
  writes every queued answer in the next transition; a transition answers directly
  (``Answers.reply``). A call whose operation is not in ``ops`` is refused ``unknown_op``. Calls of the
  program's own operations are the program's to admit, refuse or defer.
- ``Environment`` (C6.1, SEL5.4): ``env(d)`` accepted from ``Pending(h)`` when read through ``h``
  with ``d`` owned; then the member notice through ``d`` (``member``: ``due → sent``). Any other
  ``env`` is not admitted and stays unread. A program that waits for it says so with ``settled``.
- ``Invalid``: a message no standard message decodes, or a call or reply of the wrong shape, is
  read and counted. Every well-formed message that no rule admits stays in its channel: there is
  no blanket drop.
"""

from __future__ import annotations

from typing import Any, Callable

from entelia import ABSENT, Endpoint, Fragment, handle, transition
from entelia.program import NOT_DECODED

from . import protocol as P


class Caller(Fragment):
    writes = ("ctr", "calls", "strays")

    @staticmethod
    def send(tx: Any, via: Any, req: dict, purpose: str, **tag: Any) -> int:
        """A keyed call through ``via`` for ``purpose``, recorded as outstanding in the commit that
        writes it; returns its key."""
        via = P.ep(via)
        key = tx.state.ctr
        tx.state.ctr += 1
        tx.state.calls.append({"via": P.ref(via), "key": key, "req": req, "purpose": purpose, **tag})
        tx.send(via, P.Call(key, req))
        return key

    @staticmethod
    def matched(c: Any, m: Any) -> dict | None:
        """The outstanding call ``m`` answers: through its end, with its key, echoing its request."""
        if not isinstance(m, P.Reply) or not P.is_reply(m):
            return None
        via = P.ref(c.via)
        return next((k for k in c.state.calls if k["via"] == via and k["key"] == m.key and k["req"] == m.req), None)

    @staticmethod
    def replies(purpose: str, also: Callable[[Any, dict, Any], bool] | None = None) -> Callable[[Any, Any], bool]:
        """A handler guard: ``m`` answers an outstanding call for ``purpose`` (and ``also(c, call,
        m)`` holds, if given)."""
        def guard(c: Any, m: Any) -> bool:
            call = Caller.matched(c, m)
            return call is not None and call["purpose"] == purpose and (also is None or also(c, call, m))
        return guard

    @staticmethod
    def take(c: Any, m: Any) -> dict:
        """Consumes the outstanding call ``m`` answers (the handler's guard found it)."""
        call = Caller.matched(c, m)
        c.state.calls.remove(call)
        return call

    @handle(P.Reply, when=lambda c, m: P.is_reply(m) and Caller.matched(c, m) is None)
    def stray_reply(self, c: Any, m: Any) -> None:
        c.state.strays += 1


class Answers(Fragment):
    """Answers decided by handlers (which cannot write), written by the next transition."""

    writes = ("answers",)

    @transition(when=lambda g: bool(g.state.answers))
    def send_answers(self, tx: Any) -> None:
        for a in tx.state.answers:
            Answers.reply(tx, a, a["out"])
        tx.state.answers = []

    @staticmethod
    def queue(c: Any, via: P.Ref, key: Any, req: dict, out: dict) -> None:
        """An answer decided by a handler, written by ``send_answers``."""
        c.state.answers.append({"via": via, "key": key, "req": req, "out": out})

    @staticmethod
    def reply(tx: Any, job: dict, out: dict) -> None:
        """Writes the answer to ``job`` now (in a transition), if its end is still owned."""
        via = P.ep(job["via"])
        if tx.owns(via):
            tx.send(via, P.Reply(job["key"], job["req"], out))


def Server(ops: set[str] | frozenset[str]) -> type:  # noqa: N802 — a fragment class, made per program
    """``Answers`` for a program whose operations are ``ops``: a call of any other operation is
    refused ``unknown_op``."""
    known = frozenset(ops)

    class Server(Answers):
        @handle(P.Call, when=lambda c, m: P.is_call(m) and m.req["op"] not in known)
        def unknown_op(self, c: Any, m: Any) -> None:
            Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused("unknown_op"))

    Server.ops = known
    return Server


class Environment(Fragment):
    writes = ("env", "member")

    @staticmethod
    def settled(g: Any) -> bool:
        """No member notice due: the program's own transitions may go."""
        return g.state.member != "due"

    @handle(P.Env, when=lambda c, m: P.env_kind(c.state.env) == "pending" and c.state.env["pending"] == P.ref(c.via)
            and c.owns(P.ep(m.ep)))
    def take_env(self, c: Any, m: Any) -> None:
        c.state.env = P.endpoint_env(m.ep)
        c.state.member = "due"

    @transition(when=lambda g: g.state.member == "due")
    def notify_member(self, tx: Any) -> None:
        tx.state.member = "sent"
        d = P.ep(P.env_ref(tx.state.env))
        if tx.owns(d):
            tx.send(d, P.Member())


def well_formed(b: bytes) -> bool:
    """``b`` decodes as a standard message, and a call or reply has its shape."""
    for cls in P.StdMessage.__subclasses__():
        v = cls.from_bytes(b)
        if v is not NOT_DECODED:
            return (cls is not P.Call or P.is_call(v)) and (cls is not P.Reply or P.is_reply(v))
    return False


class Invalid(Fragment):
    writes = ("strays",)

    @handle(bytes, when=lambda c, b: not well_formed(b))
    def invalid(self, c: Any, b: bytes) -> None:
        c.state.strays += 1


SETTLED = ("done", "uncertain")  # record statuses whose entries may go with their channel


def _names(v: Any, ends: tuple) -> bool:
    """``v`` names one of ``ends`` (an endpoint, or its reference), at any depth."""
    if isinstance(v, Endpoint):
        return v in ends
    if isinstance(v, dict):
        return P.ep(v) in ends if set(v) == {"chan", "sign"} else any(_names(x, ends) for x in v.values())
    if isinstance(v, (list, tuple)):
        return any(_names(x, ends) for x in v)
    return False


def _of(x: Any, ends: tuple) -> bool:
    """An entry of a ``forget`` list is the channel's when its identity is one of ``ends``: a
    record's ``via`` (or a row's first end), or the end itself; an entry that only mentions the
    end (e.g. the answer that issued it) is another channel's."""
    if isinstance(x, Endpoint):
        return x in ends
    if isinstance(x, dict):
        return "via" in x and P.ep(x["via"]) in ends
    if isinstance(x, (list, tuple)) and x:
        return P.ep(x[0]) in ends
    return P.ep(x) in ends


def returned_channel(g: Any, forget: tuple[str, ...]) -> Endpoint | None:
    """A channel both of whose ends are this executor's: the other end came back (a caller or
    member that ended returned it, ``xfer e e``, C6.5). It may be closed when nothing is unread on
    either end, and the state names neither end outside ``forget`` (no outstanding call, served
    request, answer or table entry), nor in an entry of ``forget`` that is not settled."""
    ends = g.view.endpoints
    for e in ends:
        if e.sign != "+" or e.dual not in ends or len(ends[e]) or len(ends[e.dual]):
            continue
        pair = (e, e.dual)
        if any(_names(getattr(g.state, f), pair) for f in type(g.state).field_schemas() if f not in forget):
            continue
        if any(_of(x, pair) and isinstance(x, dict) and x.get("st", "done") not in SETTLED
               for f in forget for x in getattr(g.state, f)):
            continue
        return e
    return None


def Returned(forget: tuple[str, ...] = (), moves: dict | None = None) -> type:  # noqa: N802 — made per program
    """Closes returned channels (``returned_channel``), dropping the entries of ``forget`` that name
    them: e.g. a Tool's record of calls through an end no caller holds any more."""
    fields = tuple(forget)

    class Returned(Fragment):
        writes = fields

        @transition(moves=moves or {}, when=lambda g: returned_channel(g, fields) is not None)
        def close_returned(self, tx: Any) -> None:
            e = returned_channel(tx, fields)
            for f in fields:
                setattr(tx.state, f, [x for x in getattr(tx.state, f) if not _of(x, (e, e.dual))])
            tx.close(e)

    return Returned
