"""SEL7.3 I3 and the recorded results (``RoutesFromBindings``, ``ResultsGrounded``), from the Lean
statements (``SEL/Session.lean``), on every ``std.session`` executor. ``ingress`` checks I0–I2, I4
and the dispatches; ``callers`` checks that every call is keyed (one request per key).

**The instance read as Formal's.** ``U`` binds no service by name itself: a task's executor gets an
end to the session's registry, and one end per scoped service, which the service makes on ``U``'s
keyed ``derive``. Those are its binding calls. ``result(κ)`` is the recorded outcome ``out`` of a
request dispatched as a call (``DISPATCHED``).

- ``binding`` (I3, ``RoutesFromBindings``): an end recorded for a task's service is the one answered,
  in a reply read in that commit, to a ``derive`` outstanding in the view for that request and
  service, through the session's own end to that service; the end of a conversation is ``U``'s end
  of the channel to the executor it spawned for it in that commit;
- ``result``: a new result is the answer, read in that commit, to the request's own dispatch,
  outstanding in the view (so written in an earlier commit) and through the end it was written
  through; a request answered with no dispatch is a refusal. An answer above the room R9 reserved
  for it is recorded as no result: ``U`` says ``result_too_large`` itself, and only then;
- ``result-kept``: a recorded result never changes, and goes only with its entry (whose key I0 asks
  to be retired: ``ingress``).

A refusal of ``U``'s own is no task result; ``interaction/result`` checks that it is marked so
(``own``), for every operation, and the results of ``respond`` (SEL10)."""

from __future__ import annotations

from typing import Any

from entelia import codec

from .checks import room_of
from .commits import Commit, Contract, dual, end, ok, outcome

DISPATCHED = ("task", "message", "stop", "close", "refresh", "file", "steer", "configure", "inspect")


def too_large(r: dict) -> bool:
    """``U``'s own ``ok {result_too_large}`` (session.md §5): carried out, and the answer above its room; or the older
    ``refused(result_too_large)`` of format 6 and before."""
    said = ok(r["out"])
    return bool(r.get("own")) and (r["out"] == {"refused": "result_too_large"} or isinstance(said, dict) and "result_too_large" in said)


class SessionContract(Contract):
    name = "session"

    def step(self, c: Commit) -> None:
        if c.type != "std.session" or c.final is None:
            return
        x0, x1 = c.view, c.final
        outstanding = {(end(k["via"]), k["key"]): k for k in x0.get("calls") or []}
        answered = [(outstanding[e, m["key"]], e, m) for e, m in c.reads
                    if m["p"] == "reply" and (e, m["key"]) in outstanding and outstanding[e, m["key"]]["req"] == m["req"]]
        # a call of ours read back unread (the target gave its end back first): nobody received it (README §2 rule 3)
        unread = [outstanding[dual(e), m["key"]] for e, m in c.reads
                  if m["p"] == "call" and (dual(e), m["key"]) in outstanding and outstanding[dual(e), m["key"]]["req"] == m["req"]]
        r0, r1 = x0.get("requests") or {}, x1.get("requests") or {}
        for k, r in r1.items():
            self.bindings(c, k, (r0.get(k) or {}).get("ends") or {}, r.get("ends") or {}, x0, answered)
            self.result(c, k, r0.get(k), r, answered, unread)
        for k in r0:
            if k not in r1 and r0[k]["status"] == "done":
                self.met["result removed with its entry"] += 1
        v0 = x0.get("conversations") or {}
        for k, v in (x1.get("conversations") or {}).items():
            if k in v0:
                if v["end"] != v0[k]["end"] and v["end"] is not None:   # it goes only when the channel is done with
                    self.fail("binding", c, f"the end of conversation {k} changed")
                continue
            self.met["conversation bound"] += 1
            if end(v["end"]) not in [e for e, _ in c.spawns]:
                self.fail("binding", c, f"conversation {k} recorded with {end(v['end'])}, not the end of a spawn of this commit")

    def bindings(self, c: Commit, k: str, old: dict, new: dict, x0: dict, answered: list) -> None:
        for name, e in new.items():
            if name in old:
                if old[name] != e:
                    self.fail("binding", c, f"request {k}: the end for {name!r} changed")
                continue
            self.met["end bound"] += 1
            got = [m for call, via, m in answered if call["purpose"] == "derive" and str(call["request"]) == k
                   and call["derive"] == name and via == end((x0.get("scoped") or {}).get(name))]
            if e is None:
                if not got:
                    self.fail("binding", c, f"request {k}: {name!r} left out with no answer read")
            elif not any(end((ok(m["out"]) or {}).get("ep")) == end(e) for m in got):
                self.fail("binding", c, f"request {k}: {end(e)} for {name!r} is no answer to its derive read in this commit")

    def result(self, c: Commit, k: str, old: dict | None, r: dict, answered: list, unread: list) -> None:
        if old is not None and old["status"] == "done":
            if (r["status"], r["out"]) != ("done", old["out"]):
                self.fail("result-kept", c, f"the result of request {k} changed")
            return
        if r["status"] != "done" or r["op"] not in DISPATCHED:
            return
        mine = [m["out"] for call, _, m in answered if str(call.get("request")) == k
                and call["purpose"] in ("task", "conv", "file")]
        if mine:
            self.met["result from its dispatch"] += 1
            if too_large(r):
                self.met["an answer above its room"] += 1
                if all(len(codec.encode(o)) <= room_of({**r, "status": "dispatched"}) for o in mine):
                    self.fail("result", c, f"request {k}: an answer within its room was not recorded")
            elif r["out"] not in mine:
                self.fail("result", c, f"request {k} recorded {_short(r['out'])}, its dispatch was answered {_short(mine[0])}")
        elif old is not None and old["status"] == "dispatched" and r.get("own") and outcome(r["out"]) == "refused" \
                and any(str(call.get("request")) == k for call in unread):
            self.met["a dispatch read back unread"] += 1
        elif old is not None and old["status"] == "dispatched":
            self.fail("result", c, f"request {k} done with no answer to its dispatch read in this commit")
        else:
            self.met["answered without a dispatch"] += 1
            if outcome(r["out"]) != "refused":
                self.fail("result", c, f"request {k} done with {_short(r['out'])} and no dispatch")


def _short(v: Any) -> str:
    return repr(v)[:160]
