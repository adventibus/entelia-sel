"""What an executor may hold, so that every commit it needs fits in the Engine's limit
(docs/spec/proposals/request-identity.md R9).

The Engine refuses a request above ``max_request_bytes`` (16 MiB unless the deployment sets less),
and a commit restates data: an executor over the limit could never commit again. A commit carries,
each in base64 inside JSON (4/3, plus a little per step):

- for each message read: everything unread on that endpoint, then the state after it;
- for each message written: the state and the message together, then each of them again;
- for a spawn: the state with the child's, then the child's again;
- the final state.

So with a state of ``S`` bytes and a message of ``m``: one read costs ``unread + 2S``, one write
``3S + 2m``, the largest transition (a spawn and a write) ``4S + 2·(child + m)``. ``payload()`` is what
the limit leaves after encoding, and the shares below keep each of these under it:

======================  ==================  =======  ===================================================
bound                   share of payload    default  holds
======================  ==================  =======  ===================================================
``state()``             9/40                2.7 MiB  a state, with the room reserved for the answers it
                                                     still waits for
``service()``           1/8                 1.5 MiB  the state of a program that answers a request in the commit
                                                     that reads it (``keyed.Service``)
``answers()``           1/12                1 MiB    the answers such a program still owes, together
``message()``           1/8                 1.5 MiB  one message
``content()``           1/11                1.1 MiB  a file's content in one request or answer
``result()``            1/48                255 KiB  any other answer of a service
``answer()``            1/108               113 KiB  an Agent's answer to its session
``prompt()``            1/360               34 KiB   a question, with its fields
======================  ==================  =======  ===================================================

One size does not follow from the limit: ``RESOLUTION``, the decision about an uncertain effect
(external-effects.md X4), whose texts have limits of their own.

The codec also limits how deep a state or a message is nested (``codec.MAX_DEPTH``, 100), and SEL puts a
value from outside inside others: a model's tool input is nine levels down in the state of an Agent that
is asking the next inference. So such a value (a service's answer, a request, a setting) has at most
``DEPTH`` levels of its own, which leaves 36 for what is put around it.

``Bounded`` is every standard program's schedule: it takes as many messages and inputs in a commit as
fit, at least one, and a transition only if it fits beside them. It leaves a call unread while the
state has no room for it, its answer and those of the calls already being served
(``Standard.owing``): the caller waits, and nothing is lost. So an external operation starts only once its
outcome, whatever it is, can be committed."""

from __future__ import annotations

from functools import partial
from typing import Any

from entelia import codec
from entelia.program import ChannelEvent
from entelia.wire import Payload

from . import decimals, runtime
from . import protocol as P

MAX_REQUEST_BYTES = 16 << 20  # the Engine's default and maximum
ENVELOPE = 64 << 10  # of a commit: the JSON around its payloads (names, step fields)
STEP = 512  # of a commit, for each step beyond those the envelope covers
SMALL = 1 << 10  # an answer that carries no data: ok, or a refusal; what a record keeps beside a call and its answer
RESOLUTION = 16 << 10  # a resolution: its evidence and its note (1024 characters each), who decided, and on what basis
DEPTH = 64  # containers in each other in a value from outside; the codec allows 100 of a state or a message


def commit_bytes(cfg: dict | None = None) -> int:
    """The body of the largest commit the Engine takes (``max_request_bytes``)."""
    limit = int((runtime.config() if cfg is None else cfg).get("max_request_bytes") or MAX_REQUEST_BYTES)
    return min(limit, MAX_REQUEST_BYTES - 1)


def payload(cfg: dict | None = None) -> int:
    """The bytes of data one commit can carry: the deployment's ``max_request_bytes`` (the same value
    as the Engine's) without the envelope and the encoding. ``cfg``: the Worker's configuration, or
    the gateway's."""
    return max(commit_bytes(cfg) - ENVELOPE, 0) * 3 // 4


def state(cfg: dict | None = None) -> int:
    return payload(cfg) * 9 // 40


def service(cfg: dict | None = None) -> int:
    return payload(cfg) // 8


def answers(cfg: dict | None = None) -> int:
    return payload(cfg) // 12


def message(cfg: dict | None = None) -> int:
    return payload(cfg) // 8


def content(cfg: dict | None = None) -> int:
    return payload(cfg) // 11


def result(cfg: dict | None = None) -> int:
    return payload(cfg) // 48


def answer(cfg: dict | None = None) -> int:
    return payload(cfg) // 108


def prompt(cfg: dict | None = None) -> int:
    return payload(cfg) // 360


def size(value: Any) -> int:
    """The bytes a value of the data model takes in a state or a message."""
    return len(codec.encode(value))


def representable(value: Any) -> bool:
    """``value``, from outside, can be committed, wherever SEL puts it: it is in the data model (no
    lone surrogate, no Python float: a number is carried by ``decimals``), and at most ``DEPTH`` deep."""
    if decimals.deeper(value, DEPTH):
        return False
    try:
        codec.encode(value)
    except codec.EncodingError:
        return False
    return True


def held(view: Any) -> int:
    """The bytes of the executor's data."""
    return weight(view.data)


def weight(p: Payload) -> int:
    return sum(len(m) * n for m, n in p.items())


def cut(text: str, limit: int) -> str:
    """``text``, at most ``limit`` bytes of it, whole characters."""
    raw = text.encode()
    return text if len(raw) <= limit else raw[:limit].decode(errors="ignore")


def as_text(value: Any) -> str:
    """``value`` as text, whatever it is, in ASCII: what can be told of an answer no commit can hold. It
    is JSON with each number as it came, if it can be written so."""
    for write in (partial(decimals.dumps, sort_keys=True, constants=True, default=ascii), ascii):
        try:
            return write(value)
        except Exception:  # noqa: BLE001, S112 — nested without end, or a driver's type that cannot be written
            continue
    return f"a {ascii(type(value).__name__)} that cannot be written"


def fit(out: dict, limit: int, ran: bool) -> dict:
    """A service's answer within ``limit``, its own floats carried exactly (``decimals.admit``). One
    that is too large, nested too deep, or outside the data model (neither could ever be committed), is
    refused, or, if the operation may have had an effect (``ran``), cut, and still says what it said:
    ``ok``, ``uncertain`` or refused. Nothing a service answers makes this fail."""
    deep = decimals.deeper(out, DEPTH)
    if not deep and not representable(out):
        out = decimals.admit(out)
    n = size(out) if representable(out) else None
    if n is not None and n <= limit:
        return out
    if ran and P.outcome(out) == "ok":
        text = as_text(out)
        return P.ok({"truncated": text[:limit // 2], "bytes": len(text)})
    if ran and P.outcome(out) == "uncertain":
        return P.UNCERTAIN
    if ran and P.outcome(out) == "refused":
        return P.refused(as_text(out)[:SMALL // 2])
    if deep:
        return P.refused(f"result_too_deep: more than {DEPTH} levels")
    return P.refused(f"result_too_large: {n} bytes, at most {limit}" if n is not None else
                     "result_not_representable: NaN, an infinity, or text that is not Unicode")


def transition(s: int) -> int:
    """The most a transition costs on a state of ``s`` bytes (one write, or a spawn and a write)."""
    return 4 * s + 2 * message()


def batch(s: int, sizes: list[int]) -> int:
    """How many of the messages of ``sizes`` one transition may write on a state of ``s`` bytes, at least
    one: no more than ``transition`` counts for it. The others wait for the next transition."""
    spent, n = 0, 0
    for m in sizes:
        spent += 2 * s + 2 * m
        if n and spent + s > transition(s):
            break
        n += 1
    return n


class Bounded:
    """The schedule of one commit (an SDK ``Schedule``, made anew for each): the default order,
    within the limit. While a transition would not fit beside a message, transitions go first, each
    in a commit of its own, then one message a commit: neither can keep the other waiting for ever."""

    def __init__(self, program: Any) -> None:
        self.program = program
        self.limit = payload()
        self.spent = 0
        self.taken = 0
        self.offered: tuple[Any, int] | None = None  # the last event offered, and what reading it restates
        self.alone = False  # a transition of the view goes first

    def next_event(self, view: Any, x: Any, external: Any, declined: Any) -> Any:
        s = held(view)
        if self.offered is not None and self.offered[0] not in declined:  # it was taken
            self.spent += self.offered[1] + s + STEP
            self.taken += 1
        elif self.offered is None and 4 * s + transition(s) > self.limit:
            self.alone = self.program.transition(view, x) is not None
        self.offered = None
        if self.alone:
            return None
        for event, unread, m in self.events(view, external):
            if event in declined:
                continue
            cost = self.spent + unread + 2 * (s + m) + STEP
            if cost + (transition(s + m) if self.taken else 0) > self.limit or self.waits(x, s, event, m):
                continue
            self.offered = (event, unread)
            return event
        return None

    @staticmethod
    def events(view: Any, external: Any) -> Any:
        for ep, incoming in view.endpoints.items():
            unread = weight(incoming)
            for m, _ in incoming.items():  # noqa: PERF102 — a Payload, not a dict
                yield ChannelEvent(ep, Payload([m])), unread, len(m)
        for event in external:  # its body is not in the commit; what is kept of it is at most a message
            yield event, 0, min(len(getattr(event.value, "body", b"")), message())

    def waits(self, x: Any, s: int, event: Any, m: int) -> bool:
        """A call for which the state has no room now, with its answer and those of the calls
        already being served."""
        if not isinstance(event, ChannelEvent):
            return False
        call = P.Call.from_bytes(next(iter(event.value)))
        if not isinstance(call, P.Call) or not P.is_call(call):
            return False
        return s + m + self.program.room(call.req) + self.program.owing(x) > state()

    def take_transition(self, view: Any, x: Any, events_taken: int) -> bool:
        s = held(view)
        return not events_taken or self.spent + transition(s) <= self.limit

    def prefer_rest(self, view: Any, x: Any) -> bool:
        return False
