"""SEL12: the Sandbox and attachment, from ``spec/sel.md`` SEL12 (a Tool of the non-repeatable class:
T0–T3 are ``tools``'s), on every ``std.sandbox`` executor.

- ``bound``: its Workspace end is set once, by a ``bind`` it read, to an end it owns, with the
  runtime's identity; neither changes afterwards, and no two Sandboxes have one identity;
- ``credential`` (H_K's committed side): what an invocation is attached with is the ok-answer to an
  ``attach`` the Sandbox asked for that very call through its Workspace end, and read there, in
  that commit or an earlier one of its own history;
- ``attached``: in an attached Sandbox (mode ``r`` or ``rw``), a command's result (``run``, ``start``, and, before
  format 8, a ``poll`` that writes back) only for a call whose intent has such a credential, and, when it names a
  working directory (``cwd``), within the attachment's prefix. A standalone Sandbox never attaches."""

from __future__ import annotations

import json

from .commits import Commit, Contract, end, ok, outcome
from .tools import introduced
from .workspace import inside

COMMANDS = ("run", "start")
COMMANDS_4 = ("run", "start", "poll", "cancel")    # format 4's commands


class SandboxContract(Contract):
    name = "sandbox"

    def __init__(self) -> None:
        super().__init__()
        self.identity: dict[str, str] = {}  # runtime id → the Sandbox
        self.asked: dict[tuple, str] = {}  # (Sandbox, end, κ) → the call the attach is for
        self.credentials: dict[tuple, list] = {}  # (Sandbox, the call) → the credentials read for it

    def step(self, c: Commit) -> None:
        if c.type != "std.sandbox":
            return
        ws = end(c.view.get("ws"))
        for call in c.view.get("calls") or []:
            if call.get("purpose") == "attach":
                self.asked[c.actor, end(call["via"]), call["key"]] = call["job"]
        for e, m in c.reads:
            job = self.asked.get((c.actor, e, m.get("key"))) if m["p"] == "reply" else None
            if job is not None and e == ws and m["req"].get("op") == "attach" and outcome(m["out"]) == "ok":
                self.credentials.setdefault((c.actor, job), []).append(ok(m["out"]))
        if c.final is None:
            return
        self.binding(c, ws)
        before = {(end(e["via"]), e["key"]): e for e in c.view.get("record") or []}
        for e in c.final.get("record") or []:
            if "attached" not in e:
                continue
            old = before.get((end(e["via"]), e["key"]))
            if old is not None and old.get("attached") == e["attached"]:
                continue
            self.met["invocation attached"] += 1
            job = json.dumps([e["via"], e["key"]], sort_keys=True)
            if e["attached"] not in self.credentials.get((c.actor, job), []):
                self.fail("credential", c, f"{e['req']['op']}({e['key']}) attached with {e['attached']}, "
                                           "not an attach answer read for it through the Workspace end")
        entries = {(end(e["via"]), e["key"]): e for e in c.final.get("record") or []}
        mode = c.final.get("mode", "rw")
        # until format 8 a ``poll`` wrote back; from format 8 it reads the record only (sandbox.md change 5)
        writes_back = mode == "rw" and c.final.get("connection", "copy") == "copy" and (c.final.get("format") or 0) < 8
        old_format = c.final.get("format") == 4     # in a retained history: every command attached, its ``dir`` in ``prefix``
        for via, k, q, out in introduced(c):
            command = q["op"] in COMMANDS_4 if old_format else q["op"] in COMMANDS or q["op"] == "poll" and writes_back
            if mode == "standalone" or outcome(out) != "ok" or not command:
                continue
            self.met["command result"] += 1
            got = entries[via, k].get("attached")
            prefix = (got or {}).get("prefix") if old_format else ((got or {}).get("attachment") or {}).get("scope", {}).get("prefix")
            cwd = q.get("dir" if old_format else "cwd")
            if got is None:
                self.fail("attached", c, f"{q['op']}({k}) done with no credential")
            elif cwd and not inside(cwd, prefix):
                self.fail("attached", c, f"{q['op']}({k}) in {cwd!r}, outside {prefix!r}")

    def binding(self, c: Commit, ws: str | None) -> None:
        assert c.final is not None  # ``step`` calls it only with a final state
        ws1 = end(c.final.get("ws"))
        id0, id1 = ((x.get("runtime") or {}).get("id") for x in (c.view, c.final))
        if ws is None and ws1 is not None:
            self.met["bound"] += 1
            if not any(m["p"] == "call" and m["req"].get("op") == "bind" and end(m["req"].get("ws")) == ws1
                       for m in self.calls(c)) or not c.owns(ws1):
                self.fail("bound", c, f"bound to {ws1} with no such bind read, or not its end")
        elif ws1 != ws:
            self.fail("bound", c, f"its Workspace end changed from {ws} to {ws1}")
        if id0 is not None and id1 != id0:
            self.fail("bound", c, f"its runtime changed from {id0} to {id1}")
        if id1 is not None and self.identity.setdefault(id1, c.actor) != c.actor:
            self.fail("bound", c, f"the runtime {id1} is {self.identity[id1]}'s too")

    @staticmethod
    def calls(c: Commit) -> list[dict]:
        return [{"p": "call", "req": q} for (who, _, _), got in c.past.calls.items() if who == c.actor for _, q in got]
