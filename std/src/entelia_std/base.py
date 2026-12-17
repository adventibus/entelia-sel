"""The shared parts of the standard programs (docs/spec/programs.md §2).

A standard program is a declared ``Program`` (``entelia.declarative``) whose state extends
``StdState`` and whose type derives from ``Standard``, which has no rule. Each program declares
its own graph: its handlers and transitions, its keyed machines, and the fragments it lists
(``entelia_std.fragments``: ``Caller``, ``Server``, ``Environment``, ``Invalid``;
``entelia_std.tool``: ``Tool``). There is no shared dispatcher (construction-review.md R3).

**Initialization** (worker-package.md §5): a standard type's initialization parameters are its
state's fields except the internal ones (``ctr``, ``calls``, ``work``, ``member``, ``answers``,
``strays``) and ``format``; ``env`` only
for a program with ``uses_env``), each with the schema its codec gives (``env``: exactly the
RegistryRef forms). Its initial state is the default state with the given fields. For a type with
no initial predicate beyond ``Std``'s, every state so built from schema-valid parameters is
initial: work and calls are empty, ``ctr`` is 0, and the environment is well formed. So its
package ships a descriptor (``descriptor()``), and a creator needs only that, never its code.
A type with an initial predicate of its own (the Session Provider's configuration) has none and
is created where its code is installed. ``init_info(type)`` answers what a creator needs either
way.

Handlers only change the state; every write is in a transition.
"""

from __future__ import annotations

import json
from typing import Any

from entelia import Idle, Program, State, initialization, invariant, packages
from entelia import initial as initial_predicate
from entelia.errors import ProgramError
from entelia.program import NOT_DECODED

from . import bounds, decimals
from . import protocol as P
from .keyed import Service

TYPES: dict[str, type] = {}  # every standard program by its type, for run-time creation
INTERNAL = ("ctr", "calls", "work", "member", "answers", "strays", "released", "owed")  # never an initialization parameter
ENV_SCHEMA = {"anyOf": [{"type": "null"}, {"enum": [P.SELF]},
                        {"type": "object", "properties": {"endpoint": {"type": "endpoint"}},
                         "required": ["endpoint"], "additionalProperties": False},
                        {"type": "object", "properties": {"pending": {"type": "endpoint"}},
                         "required": ["pending"], "additionalProperties": False}]}


class StdState(State):
    """The fixed fields of every standard program's state. The internal ones are encoded only when
    they differ from their defaults (``omit_defaults``): no initial state, and so no package's
    initialization descriptor, contains them, and SEL can change them without changing a
    package's descriptor (production.md A4)."""

    omit_defaults = INTERNAL

    # The format of this state: which version of the type's state it is (its manifest's ``state:
    # {version, accepts}``). Every state says it, always, so that code of another version refuses the
    # system before it does anything (``lock.unreadable``). Each type sets its own, and raises it
    # with every change of its state, or of what a map in it holds (docs/operations/formats.md).
    format: int = 1

    env: dict | None = None  # RegistryRef: None (Self), {"endpoint": d} or {"pending": h}
    ctr: int = 0  # the next call key
    calls: list[dict] = []  # outstanding calls {via, key, req, …tags}
    work: list[dict] = []  # requests read and not yet answered {via, key, req, status, …}, oldest first
    member: str | None = None  # None, "taken", "due", "sent", "left" (SEL5.4; left: a leave notice sent)
    answers: list[dict] = []  # answers decided by handlers, written by the next transition (fragments.Server)
    strays: int = 0  # messages read as invalid or as replies to no outstanding call (fragments)
    released: list[list] = []  # [end, below, next]: keys below ``below`` released through end; ``next`` past the last sent
    owed: list[list] = []  # [end, bytes]: of the calls settled through end since it was last released in full (fragments.Caller)

    def served(self) -> list[dict]:
        """The calls read and not answered yet."""
        return self.work


def json_input(body: bytes) -> dict | None:
    """An exposed program's external input: a JSON map with a text ``"op"``, nested no deeper than a
    state can hold it."""
    try:
        v = decimals.loads(body)
    except ValueError:  # not JSON, or nested without end
        return None
    return v if isinstance(v, dict) and isinstance(v.get("op"), str) and not decimals.deeper(v, bounds.DEPTH) else None


class Standard(Program[StdState]):
    """What every standard type has, with no rule: registration by type, the initialization
    descriptor, the constructor and the common predicates."""

    idle = Idle.REST  # a waiting program rests (E12); exposed programs set Idle.RELEASE (K4)
    uses_env = True  # the C6.1 child's side applies
    # The public initialization parameters: the fields a provider's policy may let a caller set,
    # each with its schema (entelia_core.policy). Internal and authority fields are never here.
    PARAMS: dict[str, dict] = {}
    # Narrower schemas for initialization parameters than their codecs give (e.g. an ``enum``): the
    # descriptor's, so a creator with only the metadata is refused a bad value before any spawn.
    PARAM_SCHEMAS: dict[str, dict] = {}
    # The fields a creator may set; None: every field but the internal ones. A type with invariants or
    # initial predicates of its own ships a descriptor only with INIT = (): one initial state, the
    # default, checked against them when the descriptor is made.
    INIT: tuple[str, ...] | None = None

    @property
    def schedule(self) -> bounds.Bounded:
        """One commit's schedule: every commit fits in the Engine's limit (``bounds``)."""
        return bounds.Bounded(self)

    def answer_bytes(self, req: dict) -> int:
        """The most the answer to the served call ``req`` adds to the state."""
        return bounds.result()

    def room(self, req: dict) -> int:
        """What is reserved for the call ``req`` before it is read: its answer, and its record."""
        return bounds.SMALL + (bounds.RESOLUTION if req.get("op") in P.EFFECT_OPS else self.answer_bytes(req))

    def owing(self, x: Any) -> int:
        """What the state may still grow by: the outcomes of the calls being served."""
        return sum(self.room(j["req"]) for j in x.served())

    @classmethod
    def init_fields(cls) -> set[str]:
        fields = set(cls.State.field_schemas()) - {"format"} - set(INTERNAL) - set(cls.State.omit_defaults)
        return fields if cls.INIT is None else set(cls.INIT) & fields

    @classmethod
    def descriptor(cls) -> dict | None:
        """The type's initialization descriptor, or ``None`` if its initial states are not exactly
        those its parameters build (an initial predicate of its own)."""
        prog = cls()
        # An invariant that declares it reads no field a creator may set (enforced by the SDK)
        # holds for every state built from parameters exactly when it holds for the default:
        # those fields are the same in all of them. Any other invariant or initial predicate of its own
        # needs INIT = (): one initial state, checked here.
        settable = cls.init_fields() | ({"env"} if cls.uses_env else set())
        declared = [p for p in prog.predicates() if p.kind == "invariant" and p.name != "valid"]
        own = [p for p in declared if p.reads is None or set(p.reads) & settable]
        if not all(p.holds(prog.initial()) for p in declared if p not in own):
            return None
        if [n for n in prog._initials if n != "no_work_yet"] or own:
            x = prog.initial()
            if cls.INIT != () or not prog.is_initial(x) or not prog.invariant(x):
                return None
        params = {k: cls.PARAM_SCHEMAS.get(k, v) for k, v in cls.State.field_schemas().items()
                  if k in cls.init_fields()}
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


def job_id(job: dict) -> str:
    """A served request's identity: its end and its key (a keyed machine's key)."""
    return json.dumps([job["via"], job["key"]], sort_keys=True)


def recorded(record: list, job: dict) -> list | None:
    """``job``'s entry in a keyed record, if its call ``(end, key)`` was answered before."""
    return next((r for r in record if r[0] == job["via"] and r[1] == job["key"]), None)


def keep(record: list, job: dict, out: dict) -> None:
    """Records ``job``'s answer in a keyed record, in the commit that sends it."""
    record.append([job["via"], job["key"], job["req"], out])


def init_info(type_: str) -> dict:
    """What a creator needs of a type, without its code when it has a descriptor:
    ``{"params": [field…], "public": {field: schema}, "env": bool}``. ``PackageError`` or
    ``InitError`` if the type is unknown here or cannot be initialized here."""
    d = packages.descriptor(type_)
    if d is not None:
        return {"params": sorted(d["params"]), "public": d.get("public", {}), "env": "env" in d["params"]}
    cls = packages.program(type_)  # programmatic: its code must be installed here
    if issubclass(cls, Service):
        params = set(cls.INIT)
    elif getattr(cls, "INIT", None) is None:
        params = set(cls.State.field_schemas()) - {"format"} - set(INTERNAL) - set(cls.State.omit_defaults)
    else:
        params = set(cls.INIT) | ({"env"} if getattr(cls, "uses_env", False) else set())
    return {"params": sorted(params), "public": dict(getattr(cls, "PARAMS", {})),
            "env": bool(getattr(cls, "uses_env", False))}
