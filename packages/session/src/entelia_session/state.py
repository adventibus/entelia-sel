"""What the User executor commits (SEL7, SEL9), and what may be said of it: read by ``user``, which changes it,
and by the gateway, which only shows it."""

from __future__ import annotations

import enum
from typing import Any

from entelia.raw import Endpoint
from entelia.standard import State
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import ServiceState

from . import lanes as L


class Phase(enum.Enum):
    OPEN = "open"
    ENDING = "ending"                       # ``end`` was admitted: what runs is finished, nothing new begins
    LEAVING = "leaving"                     # all said and released: the registry is stopped
    STOPPING = "stopping"                   # then the session's own executors
    ENDED = "ended"                         # every end given back


class Stage(enum.Enum):                     # of a request; only forward
    ACCEPTED = "accepted"
    MAKING = "making"                       # its Agent's ends and the user's settings are being asked for
    DISPATCHED = "dispatched"
    DONE = "done"


class Request(State):
    """An entry of the ingress record (I0–I4), under the decimal form of its number."""
    omit_defaults = ("key", "own", "text", "input", "file", "resolve", "prompt", "answer", "conversation", "ends", "settings")
    op: str
    by: str
    digest: str                             # of what was asked (R3)
    seq: int
    lane: str
    status: Stage = Stage.ACCEPTED
    out: dict | None = None
    key: str | None = None                  # the client's name for it
    own: bool = False                       # ``out`` is U's own answer, and no task result
    text: Any = None                        # what it asks, by ``op``. Once dispatched, only the outstanding call
    input: Any = None                       # a task's or message's structured input (a JSON object), for the target as given
    file: dict | None = None                # has its long texts (``brief``)
    resolve: dict | None = None
    prompt: str | None = None
    answer: Any = None
    conversation: str | None = None
    ends: dict[str, Endpoint | None] = {}   # for its Agent, by service (None: the service refused)
    settings: dict | None = None


class Prompt(State):
    """A question on its channel ι (SEL10 mirror; interaction-lifecycle.md R1–R7)."""
    omit_defaults = ("answer", "by", "settled")
    iota: Endpoint
    question: str
    kind: str
    about: Any
    conversation: str | None
    allowed: list[str]                      # whom U's own policy admits, fixed when the prompt was taken
    responders: list[str] | None            # the question's own restrictions (None: none, and as responders)
    observers: list[str] | None
    status: str = "pending"                 # then resolved or withdrawn
    sent: int | None = None                 # the response written on ι, and not refused (R3)
    answer: Any = None                      # as the service resolved it
    by: str | None = None
    settled: int | None = None              # its place among the settled ones (R5)


class Conversation(State):
    end: Endpoint                           # U's end of the channel to its Agent
    status: str = "open"                    # then closing, closed


class Closer(State):
    """What a provisioned service is to be told at the session's end (its configuration's ``end``)."""
    omit_defaults = ("out", "retry")
    end: Endpoint
    call: dict
    st: str = "held"                        # then sent; and by the answer settled, refused or uncertain
    out: dict | None = None
    retry: bool = False                     # refused: asked again by a later ``end``


SETTLED = ("settled", "refused", "uncertain")


class Delegation(State):
    to: str
    scope: list[str]


class Unresolved(State):
    """An effect of unknown outcome that an Agent reported (external-effects.md X4). It stays until somebody
    says what happened and the ledger of its Tool has it."""
    omit_defaults = ("end", "asked", "decision", "unrecorded")
    call_id: str
    conversation: str | None
    tool: Any
    req: Any
    end: Endpoint | None = None             # its Agent has ended, and gave U the channel to settle it
    asked: str | None = None                # the request being looked at
    decision: dict | None = None            # U's own, once committed; then the ledger is told
    unrecorded: str | None = None           # why the ledger did not take it: an operator's matter then


class Untold(State):
    """An Agent that ends has more unknown effects to name."""
    end: Endpoint
    conversation: str | None


class SessionState(ServiceState):
    omit_defaults = (*ServiceState.omit_defaults, "effects", "untold", "fresh")
    format: int = 5
    phase: Phase = Phase.OPEN
    principal: str = ""
    session: str = ""
    alias: str = ""
    r: Endpoint | None = None               # toward the session's registry: its first admin end, and U's environment
    joined: bool = False                    # U has told it that it is a member (SEL5.4)
    scoped: dict[str, Endpoint] = {}        # the session's scoped ends, by service
    descs: dict = {}                        # their descriptions, given to each Agent
    children: dict[str, Endpoint] = {}      # the executors made for the session (their parent is U)
    closers: dict[str, Closer] = {}
    target: dict = {"type": "std.agent"}    # what tasks go to: a type taking ``env`` and ``tools``, with ``init``
    delegations: list[Delegation] = []
    lanes: dict[str, L.Lane] = {}
    next_seq: int = 0                       # the first number never handed out (R2)
    requests: dict[str, Request] = {}
    conflicts: list[str] = []               # numbers that received another request too (R3)
    refused: int = 0
    fresh: list[str] = []                   # what this commit's intake made: not in its view (R0; ``lanes``)
    prompts: list[Prompt] = []
    settled: int = 0                        # prompts settled so far
    conversations: dict[str, Conversation] = {}
    spawned: list[Endpoint] = []            # U's ends toward the Agents it made, until each has ended
    effects: list[Unresolved] = []
    untold: list[Untold] = []


def prompt_id(iota: Endpoint) -> str:
    """A prompt's external identity: the name of its channel ι, allocated once and never again, restores
    included (CEM G3), so no later prompt can take it."""
    (kind, parts), = P.ref(iota)["chan"].items()
    return ".".join([kind, *map(str, parts if isinstance(parts, list) else [parts])])


def prompt_of(s: SessionState, pid: Any) -> Prompt | None:
    return next((p for p in s.prompts if prompt_id(p.iota) == pid), None)


def observation(s: SessionState, r: Request) -> dict | None:
    """What a response with no result sees of its question, once it is settled: ``already_resolved`` with the
    service's ``resolution``, or ``withdrawn``. Not a result: nothing was answered to the response
    (``ResultsGrounded``), and its entry stays as it is (I0)."""
    p = prompt_of(s, r.prompt) if r.op == "respond" and r.status is not Stage.DONE else None
    if p is None or p.status == "pending":
        return None
    if p.status == "withdrawn":
        return {"status": "withdrawn"}
    return {"status": "already_resolved", "resolution": {"answer": p.answer, "by": p.by}}


def settled_for_release(s: SessionState, r: Request) -> bool:
    """Nothing more will happen to the request: done, or a response to a settled question."""
    return r.status is Stage.DONE or observation(s, r) is not None


def most(op: Any, cfg: dict | None = None) -> int:
    """R9: the bytes one request may carry (``cfg``: the gateway's configuration)."""
    texts = bounds.result(cfg)
    return {"file": bounds.content(cfg), "task": texts, "message": texts}.get(op, bounds.prompt(cfg) // 2)
