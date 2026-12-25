"""SEL3: the caller discipline and keyed grounding, on every executor and every channel.

- **One request per key** (SEL-4's hypothesis (C3), about the journal): every write of a call with
  key ``κ`` through an end ``c`` carries the same request. Rule ``key-reused``.
- **Release** (``Call.Release``): through an end, no call below a bound released through it, and a
  bound covers only calls whose answer was read. Rules ``call-released``, ``release-unsettled``.
- **Keyed grounding** (``KeyedGrounded``): whoever writes ``reply(κ, ok(r))`` through ``c̄`` read
  ``call(κ, q)`` through it, in that commit or an earlier one of its own history, and the reply
  echoes that ``q``. Rule ``reply-ungrounded``. The results' relations ``RS`` are the contracts' of
  each service.
- **Replies are matched by key** (SEL-4, the caller's side): an outstanding call leaves the
  caller's record only in a commit that reads its reply, through its end, with its key and
  request. Rules ``call-dropped``, ``call-unsent``."""

from __future__ import annotations

from typing import Any

from .commits import Commit, Contract, end, outcome


def outstanding(x: Any) -> dict[tuple, dict]:
    calls = x.get("calls") if isinstance(x, dict) else None
    return {(end(c["via"]), c["key"]): c for c in calls or [] if isinstance(c, dict) and "via" in c and "key" in c}


class CallerDiscipline(Contract):
    name = "caller"

    def __init__(self) -> None:
        super().__init__()
        self.sent: dict[tuple, dict] = {}  # (end, κ) → the request written
        self.by_end: dict[str | None, set] = {}  # end → keys written
        self.answered: set[tuple] = set()  # (end, κ) whose reply was read
        self.released: dict[str | None, int] = {}

    def step(self, c: Commit) -> None:
        for p, m in c.reads:
            if m["p"] == "reply":
                self.answered.add((p, m["key"]))
        for e, m in c.writes:
            if m["p"] == "call":
                k, q = m["key"], m["req"]
                self.met["call written"] += 1
                if (e, k) in self.sent:
                    self.met["call written again"] += 1
                    if self.sent[e, k] != q:
                        self.fail("key-reused", c, f"call({k}) through {e} with another request")
                self.sent.setdefault((e, k), q)
                self.by_end.setdefault(e, set()).add(k)
                if isinstance(k, int) and k < self.released.get(e, 0):
                    self.fail("call-released", c, f"call({k}) through {e}, released below {self.released[e]}")
            elif m["p"] == "release":
                b = m["below"]
                self.met["release written"] += 1
                open_ = sorted(k for k in self.by_end.get(e, ()) if isinstance(k, int) and k < b and (e, k) not in self.answered)
                if open_:
                    self.fail("release-unsettled", c, f"release({b}) through {e} with {open_} unanswered")
                self.released[e] = max(self.released.get(e, 0), b)
            elif m["p"] == "reply" and outcome(m["out"]) == "ok":
                self.met["ok reply written"] += 1
                if not c.call_read(e, m["key"], lambda q: q == m["req"]):
                    self.fail("reply-ungrounded", c, f"reply({m['key']}, ok) through {e} answers no call it read there")
        if c.final is None or c.view is None:
            return
        o0, o1 = outstanding(c.view), outstanding(c.final)
        for (e, k), call in o0.items():
            if (e, k) in o1:
                continue
            if any(p == e and m["p"] == "reply" and m["key"] == k and m["req"] == call["req"] for p, m in c.reads):
                self.met["reply matched"] += 1
            elif not self.detached(c, call):
                self.fail("call-dropped", c, f"the outstanding call({k}) through {e} dropped with no reply read")
        for (e, k), call in o1.items():
            if (e, k) not in o0 and not any(p == e and m["p"] == "call" and m["key"] == k and m["req"] == call["req"]
                                            for p, m in c.writes):
                self.fail("call-unsent", c, f"call({k}) through {e} recorded as outstanding, never written")

    @staticmethod
    def detached(c: Commit, call: dict) -> bool:
        """SEL5.5's Detach drops the forwards it made for the member that leaves."""
        import json
        if call.get("purpose") != "forward" or not isinstance(call.get("job"), str):
            return False
        requester = end(json.loads(call["job"])[0])
        return any(e == requester for e, _, _ in c.transfers)
