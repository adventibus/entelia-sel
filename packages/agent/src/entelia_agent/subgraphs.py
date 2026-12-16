"""The General Agent's subgraphs (docs/spec/agent.md §5): each an SDK ``Fragment`` with its own
write scope, never an executor kind, a dispatcher or a workflow engine. Handlers consume
observations (a reply matched by end and key, any order); transitions perform channel operations.
Every call goes through ``Caller`` with a purpose naming the subgraph its reply is for.

Each subgraph is a module of its own (directive F.3): ``conversation``, ``discovery``,
``context``, ``reasoning``, ``invocation``, ``resolution``, ``delegation`` and ``ending``, over the shared reads of
``shared``. This module names them together."""

from __future__ import annotations

from entelia_std.fragments import Answers, Caller  # noqa: F401 (the names this module has always given)

from .context import Context, compactable, crowded  # noqa: F401
from .conversation import Conversation  # noqa: F401
from .delegation import Delegation, reclaimable, retired, startable  # noqa: F401
from .discovery import Discovery, wanted  # noqa: F401
from .ending import Ending, drained  # noqa: F401
from .invocation import AUTH_TRIES, Invocation, needs_credential, plan, sendable  # noqa: F401
from .reasoning import Reasoning, archiving, thinking  # noqa: F401
from .resolution import Resolution  # noqa: F401
from .shared import (  # noqa: F401
    CALLS,
    EV,
    LIVE,
    STARTED_KEPT,
    append,
    busy,
    call_of,
    echo,
    env_end,
    env_ready,
    fin,
    first_inv,
    held,
    initialized,
    job,
    outstanding,
    prepared,
    ready,
    result,
    stop_started,
    stop_turn,
    sub_where,
    turn_seq,
)
