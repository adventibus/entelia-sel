"""The contracts of SEL3–SEL13 checked commit by commit on a retained history and its journal, each
in its own module, written from the Lean statements of entelia-formal v0.1.2 and from nothing in
the implementation. ``checks.all_checks`` runs them on every deployment history; ``met`` counts the
situations each one saw, as evidence that its silence means something
(docs/verification/conformance.md)."""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Callable, Sequence

from .agent import AgentContract
from .auth import AuthContract
from .bounds import BoundsContract
from .callers import CallerDiscipline
from .checks import Snapshot
from .commits import commits
from .registry import RegistryContract
from .sandbox import SandboxContract
from .session import SessionContract
from .tools import ToolContract
from .values import ValuesContract
from .workspace import WorkspaceContract


def checked(h: Sequence[Snapshot], records: Sequence[dict], allow: Callable[[str, str], bool]) -> tuple[list[str], Counter]:
    """``(violations, situations)`` of every contract."""
    contracts = [ToolContract(), CallerDiscipline(), WorkspaceContract(), RegistryContract(), AuthContract(allow),
                 SandboxContract(), AgentContract(), SessionContract(), BoundsContract(), ValuesContract()]
    for c in commits(h, records):
        for k in contracts:
            k.step(c)
    met = Counter({f"{k.name}: {what}": n for k in contracts for what, n in k.met.items()})
    return [b for k in contracts for b in k.bad], met


def contract_violations(h: Sequence[Snapshot], records: Sequence[dict], allow: Callable[[str, str], bool]) -> list[str]:
    bad, met = checked(h, records, allow)
    if path := os.environ.get("ENTELIA_SITUATIONS"):  # one JSON line per checked history
        with open(path, "a") as f:
            f.write(json.dumps({"test": os.environ.get("PYTEST_CURRENT_TEST", "").split(" ")[0], "met": met}) + "\n")
    return bad
