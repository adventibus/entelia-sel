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

**Initialization** (worker-package.md §5): a standard type's initialization parameters are its
state's fields except the internal ones (``ctr``, ``calls``, ``work``, ``member``; ``env`` only
for a program with ``uses_env``), each with the schema its codec gives (``env``: exactly the
RegistryRef forms). Its initial state is the default state with the given fields. For a type with
no initial predicate beyond ``Std``'s, every state so built from schema-valid parameters is
initial: work and calls are empty, ``ctr`` is 0, and the environment is well formed. So its
package ships a descriptor (``descriptor()``), and a creator needs only that, never its code.
A type with an initial predicate of its own (the Session Provider's configuration) has none and
is created where its code is installed. ``init_info(type)`` answers what a creator needs either
way.

A program's own transitions come before these (the SDK's rule order: subclass first); those that
must wait for the queued work say so with ``free``. Handlers only change the state; every write is
in a transition.
"""

from __future__ import annotations

import json
from typing import Any

from entelia import Idle, Program, State, handle, initialization, invariant, packages, transition
from entelia import initial as initial_predicate
from entelia.errors import ProgramError
from entelia.program import NOT_DECODED

from . import protocol as P
from .fragments import well_formed

TYPES: dict[str, type] = {}  # every standard program by its type, for run-time creation
INTERNAL = ("ctr", "calls", "work", "member", "answers", "strays")  # never an initialization parameter
ENV_SCHEMA = {"anyOf": [{"type": "null"}, {"enum": [P.SELF]},
                        {"type": "object", "properties": {"endpoint": {"type": "endpoint"}},
                         "required": ["endpoint"], "additionalProperties": False},
                        {"type": "object", "properties": {"pending": {"type": "endpoint"}},
                         "required": ["pending"], "additionalProperties": False}]}


class StdState(State):
    """The fixed fields of every standard program's state."""

    env: dict | None = None  # RegistryRef: None (Self), {"endpoint": d} or {"pending": h}
    ctr: int = 0  # the next call key
    calls: list[dict] = []  # outstanding calls {via, key, req, …tags}
    work: list[dict] = []  # accepted (or refused) requests {via, key, req, …}, oldest first
    member: str | None = None  # None, "due", "sent" (SEL5.4)
    answers: list[dict] = []  # answers decided by handlers, written by the next transition (fragments.Server)
    strays: int = 0  # messages read as invalid or as replies to no outstanding call (fragments)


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


class Standard(Program[StdState]):
    """What every standard type has, with no rule: registration by type, the initialization
    descriptor, the constructor and the common predicates. A program constructed from fragments
    (``entelia_std.fragments``) derives from this and declares its own graph; ``Std`` adds the
    older request-dispatch rules for the programs not yet constructed so (construction-review.md
    R3–R4)."""

    idle = Idle.REST  # a waiting program rests (E12); exposed programs set Idle.RELEASE (K4)
    uses_env = True  # the C6.1 child's side applies
    # The public initialization parameters: the fields a provider's policy may let a caller set,
    # each with its schema (entelia_core.policy). Internal and authority fields are never here.
    PARAMS: dict[str, dict] = {}
    # The fields a creator may set; None: every field but the internal ones. A type with invariants or
    # initial predicates of its own ships a descriptor only with INIT = (): one initial state, the
    # default, checked against them when the descriptor is made.
    INIT: tuple[str, ...] | None = None

    @classmethod
    def init_fields(cls) -> set[str]:
        fields = set(cls.State.field_schemas()) - set(INTERNAL)
        return fields if cls.INIT is None else set(cls.INIT) & fields

    @classmethod
    def descriptor(cls) -> dict | None:
        """The type's initialization descriptor, or ``None`` if its initial states are not exactly
        those its parameters build (an initial predicate of its own)."""
        prog = cls()
        if [n for n in prog._initials if n != "no_work_yet"] or [n for n in prog._invariants if n != "valid"]:
            x = prog.initial()
            if cls.INIT != () or not prog.is_initial(x) or not prog.invariant(x):
                return None
        params = {k: v for k, v in cls.State.field_schemas().items() if k in cls.init_fields()}
        if cls.uses_env:
            params["env"] = ENV_SCHEMA
        else:
            params.pop("env", None)
        d = initialization.describe(cls, params)
        d["public"] = dict(cls.PARAMS)  # what a provisioning policy may let a requester choose
        return d

    def __init_subclass__(cls, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if "type" in cls.__dict__:
            TYPES[cls.type] = cls

    def initial(self, **init: Any) -> Any:
        """The state of an init map (encoded field values, as a create or prov request gives
        them); absent fields take their defaults."""
        if self.INIT is not None:
            extra = sorted(set(init) - set(self.INIT) - ({"env"} if self.uses_env else set()))
            if extra:
                raise ProgramError(f"{self.type}: not initialization parameters: {extra}")
        x = self.State.from_value({**self.State().to_value(), **init})
        if x is NOT_DECODED:
            raise ProgramError(f"{self.type}: not a state: {init!r}")
        return x

    def construct(self, params: dict[str, Any]) -> Any:
        """The SDK's constructor (programmatic initialization): ``initial`` already takes encoded
        field values, so the parameters go to it as they are."""
        return self.initial(**params)

    @initial_predicate
    def no_work_yet(self, s: StdState) -> bool:
        return s.work == [] and s.calls == [] and s.answers == []

    @invariant
    def valid(self, s: StdState) -> bool:
        return P.env_kind(s.env) != "invalid" and s.ctr >= 0


class Std(Standard):
    """The request-dispatch base (being replaced, construction-review.md R3–R4). Subclasses set
    ``type`` and ``State`` and override the hooks ``accept``, ``serve``, ``on_reply``."""

    # ---- intake -----------------------------------------------------------------------------

    @handle(P.Call, when=lambda c, m: P.is_call(m))
    def take_call(self, c: Any, m: P.Call) -> None:
        job = {"via": P.ref(c.via), "key": m.key, "req": m.req}
        why = self.accept(c, m.req)
        if why is not None:
            job["refuse"] = why
        else:
            self.admitted(c, job)
        c.state.work.append(job)

    @handle(P.Reply, when=lambda c, m: P.is_reply(m) and _call_of(c, m) is not None)
    def take_reply(self, c: Any, m: P.Reply) -> None:
        call = _call_of(c, m)
        c.state.calls.remove(call)
        self.on_reply(c, call, m)

    @handle(P.Env, when=lambda c, m: P.env_kind(c.state.env) == "pending" and c.state.env["pending"] == P.ref(c.via)
            and c.owns(P.ep(m.ep)))
    def take_env(self, c: Any, m: P.Env) -> None:
        """Accepts the environment from ``Pending(h)`` through ``h`` (C6.1); any other ``env`` is
        not admitted and stays unread."""
        if self.uses_env:
            c.state.env = P.endpoint_env(m.ep)
            c.state.member = "due"  # a member notice through d, in a later transition (SEL5.4)

    @handle(bytes, when=lambda c, b: not well_formed(b) or _stray(c, b))
    def drop(self, c: Any, m: bytes) -> None:
        """A malformed message, or a reply to no outstanding call (keys are never reused: a
        duplicate or invalid), is read and counted. Every other message no rule admits stays in
        its channel (C9 P-3): there is no blanket drop (construction-review.md F2)."""
        c.state.strays += 1

    def accept(self, c: Any, req: dict) -> str | None:
        """``Acc`` at intake: ``None`` accepts; a text is the refusal's reason."""
        return "unknown_op"

    def admitted(self, c: Any, job: dict) -> None:
        """At intake, in the step that admits ``job``: what the admission reserves, so that the next
        call read in the same commit sees it (construction-review.md F1)."""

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
    """The outstanding call a reply read through ``c.via`` answers: its end, its key, and its
    request echoed (C3.4; construction-review.md F3)."""
    via = P.ref(c.via)
    return next((k for k in c.state.calls if k["via"] == via and k["key"] == m.key and k["req"] == m.req), None)


def _stray(c: Any, b: bytes) -> bool:
    m = P.Reply.from_bytes(b)
    return type(m) is P.Reply and P.is_reply(m) and _call_of(c, m) is None


def init_info(type_: str) -> dict:
    """What a creator needs of a type, without its code when it has a descriptor:
    ``{"params": [field…], "public": {field: schema}, "env": bool}``. ``PackageError`` or
    ``InitError`` if the type is unknown here or cannot be initialized here."""
    d = packages.descriptor(type_)
    if d is not None:
        return {"params": sorted(d["params"]), "public": d.get("public", {}), "env": "env" in d["params"]}
    cls = packages.program(type_)  # programmatic: its code must be installed here
    params = set(cls.State.field_schemas()) - set(INTERNAL) if getattr(cls, "INIT", None) is None \
        else set(cls.INIT) | ({"env"} if getattr(cls, "uses_env", False) else set())
    return {"params": sorted(params), "public": dict(getattr(cls, "PARAMS", {})),
            "env": bool(getattr(cls, "uses_env", False))}
