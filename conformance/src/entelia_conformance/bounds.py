"""Every commit an executor needs fits in the Engine's limit (request-identity.md R9): on every
standard executor's committed states, by the specification's own arithmetic.

A committed state cannot show a commit that was refused: an executor over the limit stops, and its
history simply ends. What a history does show is whether the executor still had the room its next
commits need, and that is what these rules ask of each state:

- ``state``: a state takes at most 9/40 of the bytes a commit can carry (``PAYLOAD``: the limit without
  its envelope and the base64), so that reading a message, writing one and making an executor all fit;
- ``reserved``: for the User executor, the same with the answers of its requests that have none
  yet, at the room R9 gives each;
- ``outcome``: for a Tool, the same with the outcome of every operation whose intent is recorded: it is
  reserved before the operation starts, so that no effect is left without a record;
- ``content``: a dispatched request keeps no text of more than 256 characters: its length and digest
  stand for it, and the outstanding call alone carries it;
- ``result``: a recorded answer takes at most the room R9 reserved for it;
- ``commit``: the steps of one commit carry at most what the limit leaves for data."""

from __future__ import annotations

from entelia import codec

from .checks import CONTENT, PAYLOAD, QUESTION, RESOLUTION, RESULT, SMALL, STATE, brief, reserved_bytes, room_of
from .commits import Commit, Contract


def _bytes(b64: str) -> int:
    return len(b64) // 4 * 3


def _payload(p: list) -> int:
    return sum(_bytes(m["msg"]) for m in p)


def outcome_bytes(type_: str, op: str) -> int:
    """What the answer to an operation may add to its Tool's state (programs.md §18)."""
    if op in ("check_effect", "record_resolution"):
        return RESOLUTION
    if type_ == "std.workspace":
        return CONTENT if op in ("read", "list") else SMALL
    return QUESTION if type_ == "std.ui" else RESULT


class BoundsContract(Contract):
    name = "bounds"

    def step(self, c: Commit) -> None:
        carried = sum(_payload(s[f]) for s in c.steps for f in ("data", "init", "rest", "value") if isinstance(s.get(f), list))
        if carried > PAYLOAD:
            self.fail("commit", c, f"a commit carries {carried} bytes of data, more than {PAYLOAD}")
        if c.final is None or c.type is None or not c.type.startswith("std."):
            return
        size = len(codec.encode({"type": c.type, "state": c.final}))
        if size > STATE // 2:
            self.met["a state over half its bound"] += 1
        if size > STATE:
            self.fail("state", c, f"{c.type} holds {size} bytes, more than {STATE}")
        intents = [e for e in c.final.get("record") or [] if isinstance(e, dict) and e["st"] == "intent"]
        if intents:
            self.met["an intent with room for its outcome"] += 1
            room = sum(outcome_bytes(c.type, e["req"].get("op")) for e in intents)
            if size <= STATE < size + room:
                self.fail("outcome", c, f"{c.type} holds {size} bytes and {len(intents)} intents that may need {room}, more than {STATE}")
        if c.type == "std.session":
            self.session(c, size)

    def session(self, c: Commit, size: int) -> None:
        assert c.final is not None  # ``step`` calls it only with a final state
        requests = c.final.get("requests") or {}
        ending = any(r["op"] == "end" for r in requests.values())
        reserved = reserved_bytes(c.final)
        if size <= STATE < size + reserved and not ending:  # ``end`` is admitted whatever is held
            self.fail("reserved", c, f"{size} bytes held and {reserved} reserved for answers, more than {STATE}")
        for k, r in requests.items():
            if r["status"] in ("dispatched", "done") and not r.get("own"):
                for f in ("text", "file", "resolve"):
                    self.met["request dispatched"] += f in r
                    if brief(r.get(f)) != r.get(f):
                        self.fail("content", c, f"request {k} ({r['op']}) keeps its {f} once dispatched")
                if "input" in r and (not isinstance(r["input"], dict) or set(r["input"]) != {"sha256", "bytes"}):
                    self.fail("content", c, f"request {k} ({r['op']}) keeps its structured input once dispatched")
            if r.get("out") is not None and not r.get("own") and r["op"] != "respond":
                n = len(codec.encode(r["out"]))
                if n > room_of({**r, "status": "dispatched"}):
                    self.fail("result", c, f"the answer of request {k} ({r['op']}) takes {n} bytes")
