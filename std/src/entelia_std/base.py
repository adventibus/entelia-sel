"""The shared parts of the standard programs (docs/spec/programs.md §2).

A standard program is a declared ``Program`` (``entelia.declarative``) whose state extends
``StdState``. ``Std`` gives:

- **intake**: a call is accepted by ``accept`` into ``work`` or recorded there with its refusal; a
  reply is matched to the program's own outstanding call through the same endpoint with the same
  key (SEL3) and given to ``on_reply``; every other message nobody handles is read and dropped;
- **environment** (C6.1): RegistryRef in ``env``; ``env(d)`` accepted from ``Pending(h)`` when read
  through ``h`` with ``d`` owned (programs with ``uses_env``); a member notice through ``d`` after
  acceptance (SEL5.4); a pending program rests;
- **calls** (SEL3 caller discipline): keys from the counter ``ctr`` in the program's state, never
  reused on any channel, restores included (the counter is committed with the writes it numbers);
- **work**: a transition takes the head of ``work`` and answers it or gives it to ``serve``.

A program's own transitions come before these (the SDK's rule order: subclass first); those that
must wait for the queued work say so with ``free``. Handlers only change the state; every write is
in a transition.
"""

from __future__ import annotations

import json
from typing import Any

from entelia import Idle, Program, State, handle, invariant, transition
from entelia import initial as initial_predicate
from entelia.errors import ProgramError
from entelia.program import NOT_DECODED

from . import protocol as P

TYPES: dict[str, type] = {}  # every standard program by its type, for run-time creation


class StdState(State):
    """The fixed fields of every standard program's state."""

    env: dict | None = None  # RegistryRef: None (Self), {"endpoint": d} or {"pending": h}
    ctr: int = 0  # the next call key
    calls: list[dict] = []  # outstanding calls {via, key, req, …tags}
    work: list[dict] = []  # accepted (or refused) requests {via, key, req, …}, oldest first
    member: str | None = None  # None, "due", "sent" (SEL5.4)


def free(g: Any) -> bool:
    """No queued work and no member notice due: a program's own transition may go."""
    return not g.state.work and g.state.member != "due"


def json_input(body: bytes) -> dict | None:
    """An exposed program's external input: a JSON map with a text ``"op"``."""
    try:
        v = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None
    return v if isinstance(v, dict) and isinstance(v.get("op"), str) else None


class Std(Program[StdState]):
    """Base of every standard program. Subclasses set ``type`` and ``State`` (a ``StdState``) and
    override the hooks ``accept``, ``serve``, ``on_reply``."""

    idle = Idle.REST  # a waiting program rests (E12); exposed programs set Idle.RELEASE (K4)
    uses_env = True  # the C6.1 child's side applies
    # The public initialization parameters: the fields a provider's policy may let a caller set,
    # each with its schema (entelia_core.policy). Internal and authority fields are never here.
    PARAMS: dict[str, dict] = {}

    def __init_subclass__(cls, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if "type" in cls.__dict__:
            TYPES[cls.type] = cls

    def initial(self, **init: Any) -> Any:
        """The state of an init map (encoded field values, as a create or prov request gives
        them); absent fields take their defaults."""
        x = self.State.from_value({**self.State().to_value(), **init})
        if x is NOT_DECODED:
            raise ProgramError(f"{self.type}: not a state: {init!r}")
        return x

    @initial_predicate
    def no_work_yet(self, s: StdState) -> bool:
        return s.work == [] and s.calls == []

    @invariant
    def valid(self, s: StdState) -> bool:
        return P.env_kind(s.env) != "invalid" and s.ctr >= 0

    # ---- intake -----------------------------------------------------------------------------

    @handle(P.Call, when=lambda c, m: P.is_call(m))
    def take_call(self, c: Any, m: P.Call) -> None:
        job = {"via": P.ref(c.via), "key": m.key, "req": m.req}
        why = self.accept(c, m.req)
        if why is not None:
            job["refuse"] = why
        c.state.work.append(job)

    @handle(P.Reply, when=lambda c, m: P.is_reply(m) and _call_of(c, m) is not None)
    def take_reply(self, c: Any, m: P.Reply) -> None:
        call = _call_of(c, m)
        c.state.calls.remove(call)
        self.on_reply(c, call, m)

    @handle(P.Env)
    def take_env(self, c: Any, m: P.Env) -> None:
        s = c.state
        if self.uses_env and P.env_kind(s.env) == "pending" and s.env["pending"] == P.ref(c.via) \
                and c.owns(P.ep(m.ep)):
            s.env = P.endpoint_env(m.ep)
            s.member = "due"  # a member notice through d, in a later transition (SEL5.4)

    @handle(bytes)
    def drop(self, c: Any, m: bytes) -> None:
        """Any other message: read and dropped."""

    def accept(self, c: Any, req: dict) -> str | None:
        """``Acc`` at intake: ``None`` accepts; a text is the refusal's reason."""
        return "unknown_op"

    def on_reply(self, c: Any, call: dict, m: P.Reply) -> None:
        """The answer to one of the program's own calls (already removed from ``calls``)."""

    # ---- transitions ------------------------------------------------------------------------

    @transition(when=lambda g: g.state.member == "due")
    def notify_member(self, tx: Any) -> None:
        tx.state.member = "sent"
        d = P.ep(P.env_ref(tx.state.env))
        if tx.owns(d):
            tx.send(d, P.Member())

    @transition(when=lambda g: bool(g.state.work))
    def next_job(self, tx: Any) -> None:
        job = tx.state.work.pop(0)
        if "refuse" in job:
            self.answer(tx, job, P.refused(job["refuse"]))
        elif "out" in job:  # a reply decided at intake (the answer to an earlier call)
            self.answer(tx, job, job["out"])
        else:
            self.serve(tx, job)

    def serve(self, tx: Any, job: dict) -> None:
        """One accepted call (the head of ``work``, already removed)."""
        self.answer(tx, job, P.refused("unknown_op"))

    # ---- helpers ----------------------------------------------------------------------------

    @staticmethod
    def answer(tx: Any, job: dict, out: dict) -> None:
        """Writes the reply to ``job``, if its endpoint is still owned."""
        via = P.ep(job.get("via"))
        if tx.owns(via):
            tx.send(via, P.Reply(job["key"], job["req"], out))

    @staticmethod
    def send_call(tx: Any, via: Any, req: dict, **tag: Any) -> None:
        """A keyed call through ``via`` (an endpoint or its reference): the next key, recorded as
        outstanding with ``tag``, in the commit that writes it."""
        via = P.ep(via)
        key = tx.state.ctr
        tx.state.ctr += 1
        tx.state.calls.append({"via": P.ref(via), "key": key, "req": req, **tag})
        tx.send(via, P.Call(key, req))


def repeated(tx: Any, job: dict, record: list) -> bool:
    """A keyed record of effectful requests (docs/plans/sel-target.md §8.2 (4)): if ``job``'s call
    ``(end, key)`` was answered before, answers it again — the recorded answer for the same request,
    ``conflict`` for another — and returns ``True``. A recorded answer is sent as it was: an end it
    names is not transferred again."""
    e = next((r for r in record if r[0] == job["via"] and r[1] == job["key"]), None)
    if e is None:
        return False
    Std.answer(tx, job, e[3] if e[2] == job["req"] else P.refused("conflict"))
    return True


def keep(record: list, job: dict, out: dict) -> None:
    """Records ``job``'s answer in a keyed record, in the commit that sends it."""
    record.append([job["via"], job["key"], job["req"], out])


def _call_of(c: Any, m: P.Reply) -> dict | None:
    """The outstanding call a reply read through ``c.via`` answers."""
    via = P.ref(c.via)
    return next((k for k in c.state.calls if k["via"] == via and k["key"] == m.key), None)
