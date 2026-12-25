"""Numbers are carried as programs.md §19 says: in every state and standard message a commit leaves, an
object with the key ``$number`` is a number: that one entry, and the text of a JSON number. Anything
else with that key is a value from outside that was taken in without being read as §19 requires, or a
number someone broke: it would be written out as something nobody sent."""

from __future__ import annotations

import re
from typing import Any

from entelia import codec

from .commits import Commit, Contract

NUMBER = re.compile(r"-?(0|[1-9][0-9]*)([.][0-9]+)?([eE][+-]?[0-9]+)?")


def broken(v: Any) -> Any:
    """The first object of ``v`` that has the key and is no number, or ``None``."""
    if isinstance(v, dict):
        if "$number" in v:
            text = v["$number"]
            fine = len(v) == 1 and isinstance(text, str) and len(text) <= 256 and NUMBER.fullmatch(text)
            return None if fine else v
        v = list(v.values())
    return next((b for x in v if (b := broken(x)) is not None), None) if isinstance(v, list) else None


class ValuesContract(Contract):
    name = "values"

    def step(self, c: Commit) -> None:
        written = [("a message", m) for _, m in c.writes]
        if str(c.type).startswith("std.") and c.final is not None:
            written.append(("the state", c.final))
        for what, v in written:
            if b"$number" not in codec.encode(v):  # text is contiguous in CBOR
                continue
            self.met["a number carried"] += 1
            if (b := broken(v)) is not None:
                self.fail("number", c, f"{what} of {c.type} holds {str(b)[:120]}")
