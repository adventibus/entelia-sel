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
  with ``d`` owned; then, in a later commit, the member notice through ``d`` (``member``: ``taken →
  due → sent``): a notice goes only through the environment of the commit's view. Any other
  ``env`` is not admitted and stays unread. A program that waits for it says so with ``settled``.
- ``Invalid``: a message no standard message decodes, or a call or reply of the wrong shape, is
  read and counted. Every well-formed message that no rule admits stays in its channel: there is
  no blanket drop.
"""

from __future__ import annotations

from typing import Any, Callable

from entelia import ABSENT, Endpoint, Fragment, handle, transition
from entelia.program import NOT_DECODED

from . import bounds
from . import protocol as P


RELEASE_EVERY = 8  # a release once this many keys on an end are settled (SEL4 T0′)
RELEASE_BYTES = 4 << 10  # or once their requests and answers, which the server keeps until then, take this many bytes


def release_bound(s: Any, r: list) -> int:
    """The keys an end may release: below every call still outstanding through it."""
    return min([c["key"] for c in s.calls if c["via"] == r[0] and isinstance(c["key"], int)] or [r[2]])


def owed(s: Any, via: Any) -> int:
    """The bytes of the calls settled through ``via`` since its last full release."""
    return next((n for v, n in s.owed if v == via), 0)


def release_due(s: Any, r: list) -> bool:
    n = release_bound(s, r) - r[1]
    return n >= RELEASE_EVERY or n > 0 and owed(s, r[0]) >= RELEASE_BYTES


class Caller(Fragment):
    """SEL3 keyed calls, and the release of settled keys (SEL4 T0′, tool-record-release.md): once
    ``RELEASE_EVERY`` keys through an end are settled (none of them outstanding), or fewer that
    together hold ``RELEASE_BYTES``, ``release(b)`` tells the server that no key below ``b`` is sent there again, so a Tool may drop their entries.
    Keys are never reused, so the obligation holds by construction."""

    writes = ("ctr", "calls", "strays", "released", "owed")

    @staticmethod
    def send(tx: Any, via: Any, req: dict, purpose: str, **tag: Any) -> int:
        """A keyed call through ``via`` for ``purpose``, recorded as outstanding in the commit that
        writes it; returns its key."""
        via = P.ep(via)
        key = tx.state.ctr
        tx.state.ctr += 1
        tx.state.calls.append({"via": P.ref(via), "key": key, "req": req, "purpose": purpose, **tag})
        tx.send(via, P.Call(key, req))
        r = next((r for r in tx.state.released if r[0] == P.ref(via)), None)
        if r is None:
            tx.state.released.append([P.ref(via), 0, key + 1])
        else:
            r[2] = key + 1
        return key

    @transition(when=lambda g: any(release_due(g.state, r) and g.owns(P.ep(r[0]))
                                   for r in g.state.released))
    def release(self, tx: Any) -> None:
        s = tx.state
        r = next(r for r in s.released if release_due(s, r) and tx.owns(P.ep(r[0])))
        r[1] = release_bound(s, r)
        if r[1] == r[2]:  # else a later key settled before an earlier one: its bytes are still kept there
            s.owed = [o for o in s.owed if o[0] != r[0]]
        tx.send(P.ep(r[0]), P.Release(r[1]))

    @transition(when=lambda g: any(not g.owns(P.ep(r[0])) and not any(c["via"] == r[0] for c in g.state.calls)
                                   for r in g.state.released))
    def forget_released(self, tx: Any) -> None:
        """An end given away or closed: nothing more is sent through it."""
        s = tx.state
        s.released = [r for r in s.released if tx.owns(P.ep(r[0])) or any(c["via"] == r[0] for c in s.calls)]
        s.owed = [o for o in s.owed if any(r[0] == o[0] for r in s.released)]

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
        s, via = c.state, call["via"]
        n = owed(s, via) + bounds.size(m.req) + bounds.size(m.out)
        s.owed = [*(o for o in s.owed if o[0] != via), [via, n]]
        return call

    @handle(P.Reply, when=lambda c, m: P.is_reply(m) and Caller.matched(c, m) is None)
    def stray_reply(self, c: Any, m: Any) -> None:
        c.state.strays += 1


class Answers(Fragment):
    """Answers decided by handlers (which cannot write), written by the next transition."""

    writes = ("answers",)

    @transition(when=lambda g: bool(g.state.answers))
    def send_answers(self, tx: Any) -> None:
        now = bounds.batch(bounds.held(tx.view), [bounds.size(a) for a in tx.state.answers])
        for a in tx.state.answers[:now]:
            Answers.reply(tx, a, a["out"])
        tx.state.answers = tx.state.answers[now:]

    @staticmethod
    def queue(c: Any, via: P.Ref, key: Any, req: dict, out: dict) -> None:
        """An answer decided by a handler, written by ``send_answers``."""
        c.state.answers.append({"via": via, "key": key, "req": req, "out": out})

    @staticmethod
    def reply(tx: Any, job: dict, out: dict) -> None:
        """Writes the answer to ``job`` now (in a transition), if its end is still owned."""
        via = P.ep(job["via"])
        if tx.owns(via):
            tx.send(via, P.Reply(job["key"], job["req"], bounds.fit(out, bounds.result(), ran=True)))


def Server(ops: set[str] | frozenset[str]) -> type:  # noqa: N802 — a fragment class, made per program
    """``Answers`` for a program whose operations are ``ops``: a call of any other operation is
    refused ``unknown_op``."""
    known = frozenset(ops)

    class Server(Answers):
        @handle(P.Call, when=lambda c, m: P.is_call(m) and m.req["op"] not in known)
        def unknown_op(self, c: Any, m: Any) -> None:
            Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused("unknown_op"))

        @handle(P.Release, when=lambda c, m: not hasattr(c.state, "low"))
        def release_ignored(self, c: Any, m: Any) -> None:
            """A server that keeps no record of calls (SEL4 T0′ concerns Tools): nothing to drop."""

    Server.ops = known
    return Server


class Environment(Fragment):
    writes = ("env", "member")

    @staticmethod
    def settled(g: Any) -> bool:
        """No member notice due: the program's own transitions may go."""
        return g.state.member not in ("taken", "due")

    @handle(P.Env, when=lambda c, m: P.env_kind(c.state.env) == "pending" and c.state.env["pending"] == P.ref(c.via)
            and c.owns(P.ep(m.ep)))
    def take_env(self, c: Any, m: Any) -> None:
        c.state.env = P.endpoint_env(m.ep)
        c.state.member = "taken"

    @transition(when=lambda g: g.state.member == "taken")
    def env_committed(self, tx: Any) -> None:
        """The environment accepted in this commit is in the view of the next one, which may write
        the notice through it (``MemberNotices``)."""
        tx.state.member = "due"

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


SETTLED = ("done", "uncertain")  # entry statuses that no longer need their channel


def _names(v: Any, ends: tuple) -> bool:
    """``v`` names one of ``ends`` (an endpoint, or its reference), at any depth."""
    if isinstance(v, Endpoint):
        return v in ends
    if isinstance(v, dict):
        return P.ep(v) in ends if set(v) == {"chan", "sign"} else any(_names(x, ends) for x in v.values())
    if isinstance(v, (list, tuple)):
        return any(_names(x, ends) for x in v)
    return False


# Fields that may name a closed channel's end: a Tool's release bounds and a caller's release
# bookkeeping (SEL4 T0′; the caller forgets an end once it no longer holds it).
ALWAYS_KEPT = ("low", "released", "owed")


def returned_channel(g: Any, kept: tuple[str, ...]) -> Endpoint | None:
    """A channel both of whose ends are this executor's: the other end came back (a caller or
    member that ended returned it, ``xfer e e``, C6.5). It may be closed when nothing is unread on
    either end and nothing live names either end: no outstanding call, accepted request, queued
    answer or table entry (every field outside ``kept``), and no unsettled entry of a ``kept``
    field (e.g. a Tool's ``intent``)."""
    ends = g.view.endpoints
    kept = (*kept, *ALWAYS_KEPT)
    for e in ends:
        if e.sign != "+" or e.dual not in ends or len(ends[e]) or len(ends[e.dual]):
            continue
        pair = (e, e.dual)
        if any(_names(getattr(g.state, f), pair) for f in type(g.state).field_schemas() if f not in kept):
            continue
        if any(isinstance(x, dict) and x.get("st", "done") not in SETTLED and _names(x, pair)
               for f in kept for x in getattr(g.state, f, ())):
            continue
        return e
    return None


def Returned(kept: tuple[str, ...] = ()) -> type:  # noqa: N802 — made per program
    """Closes returned channels (``returned_channel``). It removes nothing: the entries of ``kept``
    stay as they are, naming a channel that no longer exists and whose identity is never reused. A
    Tool's record goes with the channel as T0″ allows: ``tool.ReturnedEnds``."""
    fields = tuple(kept)

    class Returned(Fragment):
        writes = ()

        @transition(when=lambda g: returned_channel(g, fields) is not None)
        def close_returned(self, tx: Any) -> None:
            tx.close(returned_channel(tx, fields))

    return Returned


def idle_for_ending(g: Any, kept: tuple[str, ...] = ()) -> bool:
    """Nothing in flight: no request read and unanswered, no outstanding call, no queued answer, no
    unsettled entry of a ``kept`` record (an intent: an effect not yet known), and no returned
    channel still open (``Returned`` closes those first)."""
    s = g.state
    if s.work or s.calls or s.answers:
        return False
    if any(isinstance(x, dict) and x.get("st", "done") not in SETTLED for f in kept for x in getattr(s, f, ())):
        return False
    return not any(e.dual in g.view.endpoints for e in g.view.endpoints)


def Stoppable(admin: str, kept: tuple[str, ...] = ()) -> type:  # noqa: N802 — made per program
    """C3.5 X2 for an executor made for one session (its parent is that session's User executor):
    ``stop`` read through the end in field ``admin`` (its spawn channel: only the parent writes
    there) ends it once nothing is in flight (``idle_for_ending``). Every end then goes back to the
    owner of its dual (``xfer e e``, C6.5), the parent's spawn end included, and a fresh activation
    terminates it. The state has ``closing``: ``None → stopping → ended``."""

    class Stoppable(Fragment):
        writes = ("closing",)

        @handle(P.Stop, when=lambda c, m: c.via == getattr(c.state, admin) and c.state.closing is None)
        def take_stop(self, c: Any, m: Any) -> None:
            c.state.closing = "stopping"

        @transition(when=lambda g: g.state.closing == "stopping" and idle_for_ending(g, kept))
        def give_back(self, tx: Any) -> None:
            for e in list(tx.view.endpoints):
                tx.xfer(e, e)
            tx.state.closing = "ended"

        @transition(when=lambda g: g.state.closing == "ended" and not g.view.endpoints)
        def end(self, tx: Any) -> None:
            tx.terminate()

    return Stoppable


def Forgets(fields: tuple[str, ...]) -> type:  # noqa: N802 — made per program
    """Bindings ``[end, …]`` (an Auth binding, a Workspace scope) of ends this executor no longer
    holds are forgotten (state-lifecycle.md row 4). The service keeps its end of a binding until
    the caller's end comes back and ``Returned`` closes the channel: then no message can ever
    arrive through it (a channel's identity is never reused), and the entry is dead."""
    names = tuple(fields)

    def dead(g: Any) -> tuple[str, int] | None:
        held = g.view.endpoints
        for f in names:
            for i, b in enumerate(getattr(g.state, f)):
                if isinstance(b, list) and b and P.ep(b[0]) not in held:
                    return f, i
        return None

    class Forgets(Fragment):
        writes = names

        @transition(when=lambda g: dead(g) is not None)
        def forget_binding(self, tx: Any) -> None:
            f, i = dead(tx)
            del getattr(tx.state, f)[i]

    return Forgets
