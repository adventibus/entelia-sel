"""Each contract checker reports what its contract forbids: mutations of real histories.

``tests/histories`` holds retained histories that deployments of this repository committed
(``ENTELIA_HISTORIES`` writes them; ``entelia_conformance.saved``). Every checker accepts them. Each
case takes one, makes **one** change the contract forbids, and asserts that the history really
changed and that exactly the named rule reports it, and no other rule of any contract. A case whose
change another rule must report too, because the two contracts state one fact, names both."""

from __future__ import annotations

import copy
import functools
import inspect
import json
import re
from collections.abc import Callable
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest
from entelia import codec, packages
from entelia.wire import b64, unb64
from entelia_conformance import checks, saved
from entelia_conformance.commits import Commit, Contract, commits, dual, end, ok, outcome
from entelia_conformance.contracts import checked
from entelia_std.authz import LocalPolicy

HERE = Path(__file__).parent / "histories"
SESSION, OVER, LOST, TWO = "session", "session-over", "worker-lost", "two-sessions"
BURST, MIGRATION = "registry-burst", "registry-migration"
RESOLVED = "effect-resolved"  # a killed run, resolved by the user (external-effects.md C-c)
PARTS = "file-parts"  # an upload one session began and another continued and ended
CASES: dict[str, tuple] = {}


@functools.cache
def original(name: str) -> dict:
    return saved.load(HERE / f"{name}.json.gz")


def found(doc: dict) -> tuple[list[str], dict]:
    allow = LocalPolicy({"policy": doc["policy"]}).allow if "policy" in doc else lambda p, a: False
    return checked(saved.replay(doc["m0"], doc["records"]), doc["records"], allow)


def ref(e: str) -> dict:
    """The reference an endpoint's text names."""
    parts = e[:-1].split(":")
    chan = {"init": int(parts[1])} if parts[0] == "init" else {"alloc": [int(p) for p in parts[1:]]}
    return {"chan": chan, "sign": e[-1]}


@functools.cache
def plain(type_: str) -> dict:
    """What the fields that a state of the type may leave out stand for."""
    s = packages.program(type_).State()
    return {f.name: v for f in fields(s) if isinstance(v := getattr(s, f.name), (dict, list, str, int, bool, type(None)))}


class Mutation:
    """A history under change. Commits are named by their index, as the journal does."""

    def __init__(self, doc: dict) -> None:
        self.doc = {**doc, "records": copy.deepcopy(list(doc["records"]))}

    def commits(self) -> Any:
        return commits(saved.replay(self.doc["m0"], self.doc["records"]), self.doc["records"])

    def find(self, test: Callable[[Commit], Any]) -> tuple[Commit, Any]:
        """The first commit ``test`` holds of, with what it returned."""
        for c in self.commits():
            got = test(c)
            if got:
                return c, got
        raise AssertionError("the history has no such commit")

    def steps(self, i: int) -> list[dict]:
        return self.doc["records"][i - 1]["steps"]

    def state(self, who: str, i: int, change: Callable[[dict], None], until: int | None = None) -> None:
        """Changes ``who``'s state in every commit from ``i`` on (to before ``until``), and in the
        commit ``i`` that creates it."""
        for k in range(i, until or len(self.doc["records"]) + 1):
            r = self.doc["records"][k - 1]
            for s in r["steps"]:
                if s["op"] == "spawn" and s["child"] == who:
                    s["init"] = self._typed(s["init"], change)
                elif r["actor"] == who:
                    for f in ("data", "rest"):
                        if f in s and s["op"] in ("comp", "write"):  # (and perhaps the state of a child about to be made)
                            s[f] = [*self._typed(s[f][:1], change), *s[f][1:]]

    @staticmethod
    def _typed(payload: list, change: Callable[[dict], None]) -> list:
        out = []
        for m in payload:
            v = codec.decode(unb64(m["msg"]))
            if isinstance(v, dict) and set(v) == {"type", "state"}:
                x = {**copy.deepcopy(plain(v["type"])), **v["state"]}  # a first state says only what its creator gave
                before = copy.deepcopy(x)
                change(x)
                if x != before:
                    m = {**m, "msg": b64(codec.encode({**v, "state": x}))}
            out.append(m)
        return out

    def message(self, i: int, e: str, test: Callable[[dict], bool], change: Callable[[dict], None], read: bool = False) -> None:
        """Changes one message commit ``i`` writes through ``e`` (and its later read) or, with
        ``read``, one it reads there (in that commit only)."""
        done = False
        for k in range(i, len(self.doc["records"]) + 1):
            for s in self.steps(k):
                here = s["op"] == ("read" if read else "write") and k == i and end(s["ep"]) == (dual(e) if read else e)
                later = not read and done and s["op"] == "read" and end(s["ep"]) == e
                if not here and not later:
                    continue
                for m in s["value"]:
                    v = codec.decode(unb64(m["msg"]))
                    if isinstance(v, dict) and "p" in v and test(v):
                        change(v)
                        m["msg"] = b64(codec.encode(v))
                        if later or read:
                            return
                        done = True
                        break
        assert done, "no such message"

    def unread(self, i: int, e: str, test: Callable[[dict], bool]) -> None:
        """Commit ``i`` no longer reads that message through ``e`` (it stays in the channel)."""
        for s in self.steps(i):
            if s["op"] == "read" and end(s["ep"]) == dual(e):
                for m in s["value"]:
                    if test(codec.decode(unb64(m["msg"]))):
                        s["value"].remove(m)
                        return
        raise AssertionError("no such read")

    def everywhere(self, change: Callable[[Any], Any]) -> None:
        """Every value of every message and state, at any depth, as if it had always been so."""
        def deep(v: Any) -> Any:
            if isinstance(v, dict):
                return change({k: deep(x) for k, x in v.items()})
            return change([deep(x) for x in v] if isinstance(v, list) else v)
        for r in self.doc["records"]:
            for s in r["steps"]:
                for f in ("data", "rest", "value", "init"):
                    for m in s.get(f) or []:
                        m["msg"] = b64(codec.encode(deep(codec.decode(unb64(m["msg"])))))

    def last(self, who: str, test: Callable[[dict], Any] = lambda x: True) -> int:
        """``who``'s last commit that writes its state, with such a state before and after it."""
        return [c.i for c in self.commits() if c.actor == who and c.final is not None and test(c.view) and test(c.final)
                and any(s["op"] == "comp" for s in c.steps)][-1]

    def write(self, i: int, e: str, m: dict) -> None:
        """Commit ``i`` writes one more message through ``e``."""
        self.steps(i).append({"op": "write", "ep": ref(e), "rest": self._last(i), "value": [{"msg": b64(codec.encode(m)), "count": 1}]})

    def insert(self, i: int, who: str, change: Callable[[dict], None] = lambda x: None, *steps: dict) -> None:
        """One more commit of ``who`` just before commit ``i``: these steps, then its state changed."""
        c = next(c for c in self.commits() if c.i == i)
        comp = {"op": "comp", "actor": who, "data": self._typed(c.before.data[who], change)}
        self.doc["records"].insert(i - 1, {**self.doc["records"][i - 1], "actor": who, "steps": [*steps, comp]})

    def earlier(self, i: int, e: str, test: Callable[[dict], bool]) -> None:
        """What commit ``i`` reads through ``e`` is read by a commit of its own just before it."""
        for s in self.steps(i):
            if s["op"] == "read" and end(s["ep"]) == dual(e):
                for m in s["value"]:
                    if test(codec.decode(unb64(m["msg"]))):
                        s["value"].remove(m)
                        rest = [{**m}, *s["rest"]] if s["value"] else s["rest"]
                        who = self.doc["records"][i - 1]["actor"]
                        self.insert(i, who, lambda x: None, {**s, "value": [m], "rest": [k for k in rest if k != m] + s["value"]})
                        return
        raise AssertionError("no such read")

    def _last(self, i: int) -> list:
        """The actor's state where commit ``i`` ends."""
        who = self.doc["records"][i - 1]["actor"]
        return next(s.get("data", s.get("rest")) for k in range(i, 0, -1) if self.doc["records"][k - 1]["actor"] == who
                    for s in reversed(self.steps(k)) if s["op"] in ("comp", "write"))


def case(name: str, history: str, *rules: str) -> Callable:
    """``rules``: exactly what is reported once the function has changed the history."""
    def add(f: Callable[[Mutation], None]) -> Callable:
        assert name not in CASES
        CASES[name] = (history, set(rules), f)
        return f
    return add


@pytest.mark.parametrize("name", [SESSION, OVER, LOST, TWO, BURST, MIGRATION, RESOLVED, PARTS])
def test_the_histories_satisfy_every_contract(name):
    assert found(original(name))[0] == []


def of(r: dict) -> tuple[str, Any]:
    """The call a job, or what holds one, is of: ``(end, key)``. (A mutation changes a state as its program keeps
    it; ``c.view`` and ``c.final`` are in the form the checkers read, ``conformance/layout.py``.)"""
    j = r.get("job", r)
    return end(j["via"]), j["key"]


def entries(x: dict, e: str, k: Any) -> list[dict]:
    """The state's record of that call."""
    return [r for r in x.get("record", []) if of(r) == (e, k)]


def is_call(m: dict, *ops: str) -> bool:
    return m["p"] == "call" and (not ops or m["req"]["op"] in ops)


def is_ok(m: dict, *ops: str) -> bool:
    return m["p"] == "reply" and outcome(m["out"]) == "ok" and (not ops or m["req"]["op"] in ops)


def wrote(*types: str, test: Callable[[dict], bool]) -> Callable[[Commit], Any]:
    """``find``'s test: a commit of one of these types writing such a message: ``(end, message)``."""
    return lambda c: c.type in types and next(((e, m) for e, m in c.writes if test(m)), None)


def read(*types: str, test: Callable[[dict], bool]) -> Callable[[Commit], Any]:
    return lambda c: c.type in types and next(((e, m) for e, m in c.reads if test(m)), None)


# ---- SEL4: Tools -------------------------------------------------------------------------------------

def result_entry(c: Commit) -> Any:
    """A result the commit introduces: ``(end, key)``."""
    for e, m in c.writes:
        if c.type in ("std.workspace", "std.model") and is_ok(m, "write", "read", "infer") and c.final.get("record"):
            return e, m["key"]
    return None


def without(x: dict, e: str, k: Any) -> None:
    if "record" in x:
        x["record"] = [r for r in x["record"] if of(r) != (e, k)]


@case("a result removed while its end is open and its key unreleased", SESSION, "tool-contract/entry-removed")
def _(m: Mutation) -> None:
    c, (e, k) = m.find(result_entry)
    m.state(c.actor, c.i + 1, lambda x: without(x, e, k))


@case("an intent removed by the release of its key", LOST, "tool-contract/intent-removed")
def _(m: Mutation) -> None:
    c, e = m.find(lambda c: c.type == "std.sandbox" and c.final and next((r for r in c.view.get("record", []) if r["st"] == "uncertain"), None))
    m.state(c.actor, c.i, lambda x: without(x, end(e["via"]), e["key"]))


@case("an intent removed with its closed channel", LOST, "tool-contract/intent-removed")
def _(m: Mutation) -> None:
    """The channel came back when its Agent ended, and stays open for the effect nobody has settled."""
    i, who, r = [(c.i, c.actor, r) for c in m.commits() if c.type == "std.sandbox" for r in c.view.get("record", []) if r["st"] == "uncertain"
                 and {c.before.channels[end(r["via"])[:-1]][sign]["owner"] for sign in "+-"} == {c.actor}][-1]
    m.insert(i, who, lambda x: without(x, *of(r)), {"op": "close", "chan": r["via"]["chan"]})
    m.state(who, i + 1, lambda x: without(x, *of(r)))


@case("a recorded result changed", SESSION, "tool-contract/entry-changed")
def _(m: Mutation) -> None:
    c, (e, k) = m.find(result_entry)
    m.state(c.actor, c.i + 1, lambda x: [r.update(out={"ok": {"text": "another"}}) for r in entries(x, e, k)])


def copied(x: dict, e: str, k: Any, key: Any = None) -> None:
    """A second entry like the one for ``(e, k)``, or like it for another key."""
    for r in entries(x, e, k):
        x["record"].append(copy.deepcopy(r))
        if key is not None:
            x["record"][-1]["job"]["key"] = key


def kept(r: dict) -> dict:
    """An entry, from the form the checkers read, as a program keeps it."""
    return {"job": {f: r[f] for f in ("via", "key", "req")}, "st": r["st"], "out": r["out"], "call_id": r.get("call_id"), "made": [], "given": {}}


@case("an entry for a key the caller released", SESSION, "tool-contract/new-entry")
def _(m: Mutation) -> None:
    c, r = m.find(lambda c: c.type == "std.workspace" and c.final and next(
        (r for r in c.view["record"] for v, b in c.final.get("low", []) if v == r["via"] and r["key"] < b), None))
    m.state(c.actor, c.i + 1, lambda x: x.setdefault("record", []).append(kept(r)))


@case("an entry for a channel closed earlier", SESSION, "tool-contract/new-entry", "workspace/W2")
def _(m: Mutation) -> None:
    """Such an end has no scope either (W2)."""
    c, r = m.find(lambda c: c.type == "std.workspace" and c.final and next(
        (r for r in c.view["record"] if end(r["via"])[:-1] in c.closes), None))
    m.state(c.actor, c.i + 1, lambda x: x.setdefault("record", []).append(kept(r)))


@case("an entry for a call never read", SESSION, "tool-contract/new-entry")
def _(m: Mutation) -> None:
    c, (e, k) = m.find(result_entry)
    m.state(c.actor, c.i, lambda x: copied(x, e, k, key=k + 1000), until=c.i + 1)
    like = next(r for r in c.final["record"] if of(r) == (e, k))
    m.state(c.actor, c.i + 1, lambda x: x.setdefault("record", []).append(kept({**like, "key": k + 1000})))


@case("two entries for one call", SESSION, "tool-contract/decode")
def _(m: Mutation) -> None:
    c, (e, k) = m.find(result_entry)
    m.state(c.actor, c.i, lambda x: copied(x, e, k), until=c.i + 1)


def raised(c: Commit) -> Any:
    """A release bound the commit raises: ``(end, the bound)``."""
    if c.type != "std.workspace" or c.final is None:
        return None
    low = {end(v): b for v, b in c.view.get("low", [])}
    return next(((end(v), b) for v, b in c.final.get("low", []) if b > low.get(end(v), 0)), None)


@case("the released keys fall", SESSION, "tool-contract/released-fell")
def _(m: Mutation) -> None:
    c, (e, b) = m.find(raised)
    i = m.last(c.actor, lambda x: x.get("low"))
    m.state(c.actor, i, lambda x: x.get("low") and x["low"].update({k: b - 1 for k, b in list(x["low"].items())[:1]}))


@case("keys released with no release read", SESSION, "tool-contract/released-unread")
def _(m: Mutation) -> None:
    c, (e, b) = m.find(raised)
    m.unread(c.i, e, lambda v: v.get("p") == "release" and v["below"] == b)


@case("a reply that is not the recorded result", SESSION, "tool-contract/reply")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.workspace", test=lambda v: is_ok(v, "list")))
    m.message(c.i, e, lambda w: w == v, lambda w: w.update(out={"ok": {"names": ["another"]}}))


@case("a non-repeatable result with no intent", SESSION, "tool-contract/result")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.sandbox", test=lambda v: is_ok(v, "run")))
    started, _ = m.find(lambda d: d.actor == c.actor and d.final and any(r["key"] == v["key"] and r["st"] == "intent" for r in d.final.get("record", [])))
    m.state(c.actor, started.i, lambda x: without(x, e, v["key"]), until=c.i)


@case("a non-repeatable local operation done at once", SESSION, "tool-contract/result")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.sandbox", test=lambda v: is_ok(v, "bind")))
    m.state(c.actor, c.i - 1, lambda x: without(x, e, v["key"]), until=c.i)


@case("a question about an effect answered at once", RESOLVED, "tool-contract/result")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.sandbox", test=lambda v: is_ok(v, "check_effect")))
    started, _ = m.find(lambda d: d.actor == c.actor and d.final and any(r["key"] == v["key"] and r["st"] == "intent" for r in d.final.get("record", [])))
    m.state(c.actor, started.i, lambda x: without(x, e, v["key"]), until=c.i)


@case("uncertain answered for a settled call", SESSION, "tool-contract/uncertain")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.workspace", test=lambda v: is_ok(v, "list")))
    m.message(c.i, e, lambda w: w == v, lambda w: w.update(out={"uncertain": None}))


# ---- SEL3: callers -----------------------------------------------------------------------------------

@case("one key with two requests", SESSION, "caller/key-reused")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.agent", test=lambda v: is_call(v, "lookup")))
    m.write(c.i, e, {"p": "call", "key": v["key"], "req": {"op": "lookup", "name": "another"}})


@case("a call below a released bound", SESSION, "caller/call-released")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.agent", test=lambda v: v["p"] == "release"))
    first = next(w for d in m.commits() for f, w in d.writes if f == e and is_call(w) and w["key"] < v["below"])
    m.write(c.i + 0, e, first)


@case("a release over an unanswered call", SESSION, "caller/release-unsettled")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.agent", test=lambda v: is_call(v, "infer")))
    m.write(c.i, e, {"p": "release", "below": v["key"] + 1})


@case("an answer to a call never read", SESSION, "caller/reply-ungrounded")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.registry", test=lambda v: is_ok(v, "list")))
    m.unread(next(i for i, _ in c.call_read(e, v["key"])), e, lambda w: is_call(w) and w["key"] == v["key"])


@case("an outstanding call forgotten", SESSION, "caller/call-dropped")
def _(m: Mutation) -> None:
    def waiting(x: dict) -> list:
        return [k["key"] for k in x.get("calls", []) if k["purpose"] == "ctx.archive"]
    c, _ = m.find(lambda c: c.type == "std.agent" and c.final and waiting(c.view) and waiting(c.view) == waiting(c.final)
                  and any(s["op"] == "comp" for s in c.steps))
    k = waiting(c.view)[0]
    back, _ = m.find(lambda d: d.i > c.i and d.actor == c.actor and any(v["p"] == "reply" and v["key"] == k for _, v in d.reads))
    m.state(c.actor, c.i, lambda x: x["calls"].pop(str(k), None), until=back.i)


@case("a call recorded and never written", SESSION, "caller/call-unsent")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.agent", test=lambda v: is_call(v, "list")))
    for s in m.steps(c.i):
        if s["op"] == "write" and end(s["ep"]) == e and codec.decode(unb64(s["value"][0]["msg"])) == v:
            m.steps(c.i).remove(s)
            return


# ---- SEL11: the Workspace ----------------------------------------------------------------------------

def narrowing(c: Commit) -> Any:
    return c.type == "std.workspace" and next(((e, v) for e, v in c.writes if is_ok(v, "narrow")), None)


def scope(e: str, prefix: str, mode: str = "rw") -> dict:
    return {"end": ref(e), "prefix": prefix, "mode": mode}


def rescope(e: str, prefix: str) -> Callable[[dict], None]:
    def change(x: dict) -> None:
        for s in x["scopes"]:
            if end(s["end"]) == e:
                s["prefix"] = prefix
    return change


@case("a scope widened after it was given", SESSION, "workspace/W0/changed")
def _(m: Mutation) -> None:
    c, _ = m.find(narrowing)
    m.state(c.actor, m.last(c.actor), lambda x: x["scopes"][-1].update(prefix="/"))


@case("a scope removed while its channel is open", SESSION, "workspace/W0/removed")
def _(m: Mutation) -> None:
    c, _ = m.find(narrowing)
    m.state(c.actor, m.last(c.actor), lambda x: x["scopes"].pop())


@case("a scope given to an end no narrowing made", SESSION, "workspace/W0/new")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(narrowing)
    m.state(c.actor, c.i + 1, lambda x: x["scopes"].append(scope("alloc:15:9:9+", "/users/alice")))


@case("a scope given to an end whose channel was closed", SESSION, "workspace/W0/new")
def _(m: Mutation) -> None:
    c, gone = m.find(lambda c: c.type == "std.workspace" and c.final and next(
        (s for s in c.view["scopes"] if s not in c.final["scopes"] and c.closed_by(end(s[0]))), None))
    m.state(c.actor, c.i + 1, lambda x: x["scopes"].append(scope(end(gone[0]), gone[1], gone[2])))


@case("a Workspace created with a scope for an end that is not its own", SESSION, "workspace/W0/initial")
def _(m: Mutation) -> None:
    c, (_, child) = m.find(lambda c: next((s for s in c.spawns if c.after.states.get(s[1], ("",))[0] == "std.workspace"), None))
    first, _ = m.find(lambda d: d.actor == child)
    m.state(child, c.i, lambda x: x["scopes"].append(scope("init:0+", "/")), until=len(m.doc["records"]) + 1)
    assert first.i > c.i


@case("two scopes for one end", SESSION, "workspace/W0/decode")
def _(m: Mutation) -> None:
    c, _ = m.find(narrowing)
    m.state(c.actor, m.last(c.actor), lambda x: x["scopes"].append(x["scopes"][0]))


@case("narrowed to a scope the parent's does not hold", SESSION, "workspace/W1")
def _(m: Mutation) -> None:
    """The service's first scope is one user's from its creation on; another user's is narrowed from it."""
    c, (e, v) = m.find(lambda c: narrowing(c) if narrowing(c) and narrowing(c)[1]["req"]["prefix"] == "/users/bob" else None)
    made, _ = m.find(lambda d: any(child == c.actor for _, child in d.spawns))
    m.state(c.actor, made.i, rescope(e, "/users/alice"))


@case("a narrowing that names another end", SESSION, "workspace/W0/new", "workspace/W1", "tool-contract/reply")
def _(m: Mutation) -> None:
    """The scope's record and the result state one narrowing (W0, W1): both report it, and so does
    T1, for the reply that names the end the record does not."""
    c, (e, v) = m.find(narrowing)
    m.state(c.actor, c.i, lambda x: [r["out"]["ok"].update(ep=ref("alloc:15:9:9-")) for r in entries(x, e, v["key"])])


@case("a narrowing recorded with another scope than it asked for", OVER, "workspace/W0/new", "workspace/W1")
def _(m: Mutation) -> None:
    """One fact stated by both: the scope an end gets is the one its narrowing asked for."""
    c, (e, v) = m.find(lambda c: narrowing(c) if narrowing(c) and len(c.view["scopes"]) > 1 else None)
    m.state(c.actor, c.i, rescope(dual(end(ok(v["out"])["ep"])), "/users"))


def operation(*ops: str) -> Callable[[Commit], Any]:
    return wrote("std.workspace", test=lambda v: is_ok(v, *ops))


@case("a file read through an end whose scope does not hold it", SESSION, "workspace/W2")
def _(m: Mutation) -> None:
    _, (_, v) = m.find(operation("read"))
    m.everywhere(lambda x: "/users/bob/plan.md" if x == v["req"]["path"] else x)


@case("a file written through a read-only end", SESSION, "workspace/W2")
def _(m: Mutation) -> None:
    m.find(operation("write"))
    m.everywhere(lambda x: "r" if x == "rw" else x)  # every scope, narrowing and credential of the history


def refusal_why(out: dict) -> str:
    """A refusal's reason: typed (``{why, ...}``, format 5) or a text up to its ``:`` (as recorded before)."""
    r = out.get("refused", "")
    return r.get("why", "") if isinstance(r, dict) else str(r).split(":")[0]


@case("a refusal that tells of a file outside the scope", SESSION, "workspace/W2/told")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.workspace", test=lambda v: v["p"] == "reply" and refusal_why(v["out"]) == "out_of_scope"))
    m.state(c.actor, c.i, lambda x: [r.update(out={"refused": "not_found"}) for r in entries(x, e, v["key"])])
    m.message(c.i, e, lambda w: w == v, lambda w: w.update(out={"refused": "not_found"}))


@case("a credential for more than the end's scope", SESSION, "workspace/W3")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(operation("attach"))
    m.state(c.actor, c.i, lambda x: [r["out"]["ok"].update(prefix="/users") for r in entries(x, e, v["key"])])
    m.message(c.i, e, lambda w: w == v, lambda w: w["out"]["ok"].update(prefix="/users"))
    used = {"prefix": "/users"}  # and the Sandbox uses what it was given
    s, _ = m.find(lambda d: d.type == "std.sandbox" and any(is_ok(w, "attach") for _, w in d.reads))
    m.state(s.actor, s.i, lambda x: [r["given"].update(used) for r in x.get("record", []) if r["given"]])


def accepted(op: str, last: bool = False) -> Callable[[Commit], Any]:
    return wrote("std.workspace", test=lambda v: is_ok(v, op) and (not last or v["out"]["ok"]["next"] == v["req"]["size"]))


@case("a file said to be whole that is not the one announced", PARTS, "workspace/parts/whole")
def _(m: Mutation) -> None:
    """Its first part had other bytes, and nobody asked the storage where the upload stands."""
    _, (_, v) = m.find(accepted("write_part"))
    up, other = v["req"], b64(b"x" * len(unb64(v["req"]["data"])))
    stands = {"next": v["out"]["ok"]["next"]}

    def change(x: Any) -> Any:
        if isinstance(x, dict) and x.get("data") == up["data"]:
            return {**x, "data": other}
        if isinstance(x, dict) and "part_bytes" in x and x["next"] == stands["next"]:
            return {**x, "next": 0}
        return x if not isinstance(x, str) or "the next part starts at" not in x else "unavailable"
    m.everywhere(lambda x: {k: change(w) for k, w in change(x).items()} if isinstance(x, dict) else x)


@case("a file said to be whole with a part missing", PARTS, "workspace/parts/whole")
def _(m: Mutation) -> None:
    """The last part's answer is a refusal, everywhere it was told."""
    _, (_, v) = m.find(accepted("write_part", last=True))
    m.everywhere(lambda x: {"refused": "unavailable"} if x == v["out"] else x)


@case("a part kept beyond the file's end", PARTS, "workspace/parts/kept")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(accepted("write_part"))
    out = {"ok": {**v["out"]["ok"], "next": v["out"]["ok"]["next"] - 1}}
    m.everywhere(lambda x: out if x == v["out"] else x)


@case("a part written through a read-only end", PARTS, "workspace/W2", "workspace/W2/told")  # its refusals tell of the storage
def _(m: Mutation) -> None:
    m.find(accepted("write_part"))
    m.everywhere(lambda x: "r" if x == "rw" else x)


# ---- SEL5, SEL8: the registry ------------------------------------------------------------------------

@case("an admin end that no grantAdmin gave", BURST, "registry/admin")
def _(m: Mutation) -> None:
    c, _ = m.find(read("std.registry", test=lambda v: is_call(v, "list")))
    m.state(c.actor, c.i, lambda x: x["admins"].append(ref("init:10-")))


@case("an admin end granted in a later commit than the one that read the request", BURST, "registry/admin")
def _(m: Mutation) -> None:
    c, _ = m.find(read("std.registry", test=lambda v: is_call(v, "grantAdmin")))
    for k, (e, v) in enumerate([(e, v) for e, v in c.reads if is_call(v, "grantAdmin")]):
        m.earlier(c.i + k, e, lambda w, v=v: w == v)


def entered(c: Commit) -> Any:
    """A name the commit brings into a registry's table."""
    if c.type != "std.registry" or c.final is None:
        return None
    return next((n for n, *_ in c.final.get("D", []) if n not in {m for m, *_ in c.view.get("D", [])}), None)


@case("a name leads to an end no request named", SESSION, "registry/obligation")
def _(m: Mutation) -> None:
    c, name = m.find(entered)
    m.state(c.actor, c.i, lambda x: name in x["table"] and x["table"][name].update(end=x["admins"][0]), until=c.i + 1)


@case("a name that is gone with no unregister", SESSION, "registry/obligation")
def _(m: Mutation) -> None:
    c, name = m.find(entered)
    later = next(d for d in m.commits() if d.i > c.i and d.actor == c.actor and any(s["op"] == "comp" for s in d.steps))
    m.state(c.actor, later.i, lambda x: x["table"].pop(name, None), until=later.i + 1)


@case("an administrator's end that is gone and still owned", BURST, "registry/obligation")
def _(m: Mutation) -> None:
    c, _ = m.find(lambda c: c.type == "std.registry" and c.final and len((c.view or {}).get("admins", [])) > 1)
    gone = c.final["admins"][-1]
    m.state(c.actor, c.i, lambda x: x.update(admins=[a for a in x["admins"] if a != gone]))


def resolving(c: Commit) -> Any:
    return c.type == "std.registry" and next(((e, v) for e, v in c.writes if is_ok(v, "resolve", "lookup")), None)


@case("a request read and left for a later commit", BURST, "registry/in-commit")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(read("std.registry", test=is_call))
    m.state(c.actor, c.i, lambda x: x["now"].append({"via": ref(e), "key": v["key"], "req": v["req"]}), until=c.i + 1)


@case("a binding to another end than the entry's", BURST, "registry/resolve")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(lambda c: resolving(c) if c.dups else None)
    [d] = [s for s in m.steps(c.i) if s["op"] == "dup"][:1]
    d["via"] = ref(e)


@case("a binding answered and not transferred", BURST, "registry/resolve")
def _(m: Mutation) -> None:
    c, _ = m.find(lambda c: resolving(c) if c.dups else None)
    m.doc["records"][c.i - 1]["steps"] = [s for s in m.steps(c.i) if s["op"] != "xfer"]


@case("an upstream answer passed on in a later commit than the one that read it", BURST, "registry/resolve", "registry/forward-record",
      "caller/call-dropped")
def _(m: Mutation) -> None:
    """Without the read, the answer has no ground, and the forward and the call leave the record
    without one: three statements of the one read."""
    c, (e, v) = m.find(lambda c: next(((p, w) for p, w in c.reads if is_ok(w, "resolve") and c.type == "std.registry"), None))
    reader = c
    m.unread(reader.i, e, lambda w: w == v)
    k = v["key"]
    m.state(c.actor, c.i, lambda x: (x["calls"].pop(str(k), None), x["forwards"].pop(str(k), None)))
    for s in list(m.steps(c.i)):  # and the reply to the requester is written by the next commit
        if s["op"] == "write" and any(is_ok(codec.decode(unb64(w["msg"])), "resolve") for w in s["value"]):
            m.steps(c.i).remove(s)
            later = next(d.i for d in m.commits() if d.actor == c.actor and d.i > c.i)
            m.steps(later).append({**s, "rest": m._last(later)})
            m.steps(later).append(next(x for x in m.steps(c.i) if x["op"] == "xfer"))
            return


@case("not_found for a name in the table", BURST, "registry/resolve", "registry/obligation", "registry/forward")
def _(m: Mutation) -> None:
    """The name is not forwarded then either: the commit forwards other resolves of it."""
    c, (e, v) = m.find(wrote("std.registry", test=lambda v: v["p"] == "reply" and v["out"] == {"refused": "not_found"}))
    m.insert(c.i, c.actor, lambda x: x["table"].update({v["req"]["name"]: {"end": x["admins"][0], "desc": None}}))


def forwarding(c: Commit) -> Any:
    return c.type == "std.registry" and next(((e, v) for e, v in c.writes if is_call(v, "resolve")), None)


@case("a forward for a resolve read in an earlier commit", BURST, "registry/forward")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(forwarding)
    via, k = json.loads(next(q["job"] for q in c.final["calls"] if q["key"] == v["key"]))
    m.earlier(c.i, end(via), lambda w: is_call(w) and w["key"] == k)


@case("a forward that does not spend its budget", BURST, "registry/chain")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(forwarding)
    k = v["key"]

    def more(q: dict) -> None:
        q["budget"] += 1
    m.message(c.i, e, lambda w: is_call(w) and w["key"] == k, lambda w: more(w["req"]))
    up, _ = m.find(read("std.registry", test=lambda w: is_call(w, "resolve") and w["key"] == k and w["req"]["budget"] == v["req"]["budget"] + 1))

    def change(x: Any) -> Any:
        """What names the forward: a message or a job by its key, the registry's calls by theirs."""
        if isinstance(x, dict) and x.get("key") == k and x.get("req") == v["req"]:
            more(x["req"])
        if isinstance(x, dict) and isinstance(x.get("calls"), dict) and x["calls"].get(str(k), {}).get("req") == v["req"]:
            more(x["calls"][str(k)]["req"])
        return x
    m.everywhere(change)
    assert up


def forward_again(k: int) -> Callable[[dict], None]:
    """The forward ``k`` a second time, under another key, and outstanding from then on."""
    again: dict[str, Any] = {}

    def change(x: dict) -> None:
        for f in ("calls", "forwards"):
            if str(k) in x[f]:
                again.setdefault(f, copy.deepcopy(x[f][str(k)]))
            if f in again:
                x[f][str(k + 500)] = again[f]
    return change


@case("two forwards for one resolve", BURST, "registry/forward")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(forwarding)
    m.write(c.i, e, {**v, "key": v["key"] + 500})
    m.state(c.actor, c.i, forward_again(v["key"]))


@case("a forward recorded and never written", BURST, "registry/forward-record", "caller/call-unsent")
def _(m: Mutation) -> None:
    """``F`` is the registry's outstanding calls: both contracts read the one record."""
    c, (e, v) = m.find(forwarding)
    m.state(c.actor, c.i, forward_again(v["key"]))


@case("a forward under a key used before", BURST, "registry/forward-key")
def _(m: Mutation) -> None:
    """The last resolve is asked again when its first forward is over: one
    key for two forwards. (SEL3 alone allows it: the request is the same.)"""
    c, (e, v) = m.find(forwarding)
    call = next(q for q in c.final["calls"] if q["key"] == v["key"])
    via, k = json.loads(call["job"])
    asked = next(w for p, w in c.reads if p == end(via) and is_call(w) and w["key"] == k)
    i = m.last(c.actor)
    last = next(d for d in m.commits() if d.i == i)
    assert not last.view.get("calls")
    value = [{"msg": b64(codec.encode(asked)), "count": 1}]

    def asked_again(x: dict) -> None:
        x["calls"][str(v["key"])] = {"to": ref(e), "req": v["req"], "purpose": call["purpose"], "about": ""}
        x["forwards"][str(v["key"])] = {"via": ref(end(via)), "key": k, "req": asked["req"]}
    m.insert(i, c.actor, asked_again,
             {"op": "read", "ep": ref(dual(end(via))), "rest": [], "value": value},
             {"op": "write", "ep": ref(e), "rest": [], "value": [{"msg": b64(codec.encode(v)), "count": 1}]})
    m.state(c.actor, i + 1, asked_again)


@case("an entry missing from a listing", BURST, "registry/list")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.registry", test=lambda v: is_ok(v, "list") and v["out"]["ok"]["entries"]))
    m.message(c.i, e, lambda w: w == v, lambda w: w["out"]["ok"].update(entries=[]))


@case("an entry listed that the filter excludes", BURST, "registry/list")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.registry", test=lambda v: is_ok(v, "list") and not v["out"]["ok"]["entries"]))
    n = c.final["D"][0][0]
    m.message(c.i, e, lambda w: w == v, lambda w: w["out"]["ok"].update(entries=[[n, c.final["desc"].get(n)]]))


@case("a description listed that is not the entry's", BURST, "registry/list")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.registry", test=lambda v: is_ok(v, "list") and v["out"]["ok"]["entries"]))
    m.message(c.i, e, lambda w: w == v, lambda w: w["out"]["ok"]["entries"][0].__setitem__(1, {"kind": "another"}))


@case("a member recorded with no notice", MIGRATION, "registry/member")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(read("std.registry", test=lambda v: v["p"] == "member"))
    m.unread(c.i, e, lambda w: w == v)


@case("a member removed while it is one", MIGRATION, "registry/member")
def _(m: Mutation) -> None:
    c, _ = m.find(read("std.registry", test=lambda v: v["p"] == "leave"))
    m.insert(c.i, c.actor, lambda x: x["members"].clear())


@case("members answered with one missing", MIGRATION, "registry/members")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.registry", test=lambda v: is_ok(v, "members") and v["out"]["ok"]["members"]))
    m.message(c.i, e, lambda w: w == v, lambda w: w["out"]["ok"].update(members=[]))


@case("a member notice through an end that is not the environment", MIGRATION, "registry/notice")
def _(m: Mutation) -> None:
    c, (e, _) = m.find(wrote("std.agent", test=lambda v: v["p"] == "member"))
    m.write(c.i, "init:11-", {"p": "member"})


def migrating(c: Commit, what: str) -> Any:
    return c.type == "std.registry" and next(((e, v) for e, v in c.writes if v["p"] == what), None)


@case("an offer without an administrator's migrateOut", MIGRATION, "registry/offer", "caller/reply-ungrounded")
def _(m: Mutation) -> None:
    """The answer to that ``migrateOut`` has no call to answer either."""
    c, (q, v) = m.find(lambda c: migrating(c, "offer"))
    for d in list(m.commits()):
        for e, w in d.reads:
            if d.actor == c.actor and is_call(w, "migrateOut") and w["req"]["ep"] == v["ep"] and d.i <= c.i:
                m.unread(d.i, e, lambda z, w=w: z == w)


@case("an offer under an id the commit did not allocate", MIGRATION, "registry/offer")
def _(m: Mutation) -> None:
    c, (q, v) = m.find(lambda c: migrating(c, "offer"))
    new = {"alloc": [1, 2, 3]}
    m.everywhere(lambda x: new if x == v["mu"] else x)


@case("a consent to an offer never read", MIGRATION, "registry/consent")
def _(m: Mutation) -> None:
    c, (q, v) = m.find(lambda c: migrating(c, "consent"))
    d, _ = m.find(read("std.registry", test=lambda w: w["p"] == "offer" and w["mu"] == v["mu"]))
    m.unread(d.i, q, lambda w: w.get("p") == "offer")


@case("a member end detached with no consent read", MIGRATION, "registry/detach", "registry/moved")
def _(m: Mutation) -> None:
    """Detach and ``moved`` are one commit's, and each names the consent (SEL5.5)."""
    c, (q, v) = m.find(lambda c: migrating(c, "moved"))
    d, _ = m.find(read("std.registry", test=lambda w: w["p"] == "consent" and w["mu"] == v["mu"]))
    m.unread(d.i, q, lambda w: w.get("p") == "consent")


@case("a member end transferred with an alias kept", MIGRATION, "registry/detach", "registry/obligation")
def _(m: Mutation) -> None:
    c, (q, v) = m.find(lambda c: migrating(c, "moved"))
    m.state(c.actor, c.i, lambda x: x["table"].update(alias={"end": v["ep"], "desc": None}))


@case("moved written without the transfer", MIGRATION, "registry/moved")
def _(m: Mutation) -> None:
    c, (q, v) = m.find(lambda c: migrating(c, "offer"))
    m.write(c.i, q, {"p": "moved", "mu": v["mu"], "ep": v["ep"]})


@case("a member attached with no consent of its own", MIGRATION, "registry/member")
def _(m: Mutation) -> None:
    c, _ = m.find(read("std.registry", test=lambda v: v["p"] == "moved"))
    m.insert(c.i, c.actor, lambda x: x["consents"].clear())


# ---- SEL9: Auth --------------------------------------------------------------------------------------

def credential(c: Commit) -> Any:
    return c.type == "std.auth" and next(((e, v) for e, v in c.writes if is_ok(v, "acquireCredential")), None)


def rebound(e: str, principal: str, resources: list | None = None) -> Callable[[dict], None]:
    """The end's binding to ``principal`` and ``resources``: ``grants`` (each resource, any scope) in Auth's format 5, its
    ``resources`` in an earlier one."""
    def change(x: dict) -> None:
        for b in x["bound"]:
            if end(b["end"]) == e:
                if x["format"] >= 5:
                    b.update(principal=principal, grants=None if resources is None else [{"resource": r, "scopes": None} for r in resources])
                else:
                    b.update(principal=principal, resources=resources)
    return change


@case("a credential to somebody the policy refuses", SESSION, "auth/credential")
def _(m: Mutation) -> None:
    m.find(credential)
    m.doc["policy"] = json.loads(json.dumps(m.doc["policy"]).replace('"credential:', '"nothing:'))
    m.doc["records"].append({**m.doc["records"][-1], "steps": []})  # (the history itself is as it was)


@case("a credential for a resource the end was not derived for", SESSION, "auth/credential")
def _(m: Mutation) -> None:
    """The end's binding names other resources from its making on."""
    c, (e, v) = m.find(credential)
    made = next(d for d in m.commits() if d.actor == c.actor and e in [f for _, f in d.dups])
    who = next(b[1] for b in c.view["bound"] if end(b[0]) == e)
    m.state(c.actor, made.i, rebound(e, who, ["another"]))


@case("a credential answered with a secret", SESSION, "auth/credential")
def _(m: Mutation) -> None:
    _, (_, v) = m.find(credential)
    secret = ok(v["out"])["cred"]
    m.everywhere(lambda x: "sk-live-0123456789" if x == secret else x)


@case("a derived end bound to another principal", SESSION, "auth/binding")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(lambda c: c.type == "std.auth" and next(((e, v) for e, v in c.writes if is_ok(v, "session")), None))
    mine = dual(end(ok(v["out"])["ep"]))
    d, (f, w) = m.find(lambda d: d.type == "std.auth" and next(((f, w) for f, w in d.writes if is_ok(w, "derive") and f == mine), None))
    m.state(c.actor, d.i, rebound(dual(end(ok(w["out"])["ep"])), "bob"), until=d.i + 1)
    after = next(x.i for x in m.commits() if x.actor == c.actor and x.i > d.i)  # (and is not used as bob's)
    m.insert(after, c.actor, rebound(dual(end(ok(w["out"])["ep"])), "alice"))


@case("a binding changed after it was made", SESSION, "auth/binding")
def _(m: Mutation) -> None:
    c, _ = m.find(credential)
    m.state(c.actor, m.last(c.actor, lambda x: x["bound"]), lambda x: x["bound"] and x["bound"][0].update(principal="mallory"))


@case("a binding removed while its channel is open", SESSION, "auth/binding")
def _(m: Mutation) -> None:
    c, _ = m.find(credential)
    m.state(c.actor, m.last(c.actor, lambda x: x["bound"]), lambda x: x["bound"] and x["bound"].pop(0))


@case("an Auth created with a binding of an end that is not its own", SESSION, "auth/initial")
def _(m: Mutation) -> None:
    c, (_, child) = m.find(lambda c: next((s for s in c.spawns if c.after.states.get(s[1], ("",))[0] == "std.auth"), None))
    m.state(child, c.i, lambda x: x["bound"].append({"end": ref("init:0+"), "principal": "alice", "resources": None}))


# ---- SEL12: the Sandbox ------------------------------------------------------------------------------

@case("a Sandbox bound to an end no bind named", SESSION, "sandbox/bound")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.sandbox", test=lambda v: is_ok(v, "bind")))
    m.message(c.call_read(e, v["key"])[0][0], e, lambda w: is_call(w, "bind"), lambda w: w["req"].update(op="other"), read=True)
    # (the Tool's record rests on that read too: it keeps the request it names)
    m.state(c.actor, c.i - 1, lambda x: [r["job"]["req"].update(op="other") for r in x.get("record", []) if r["job"]["key"] == v["key"]])
    m.message(c.i, e, lambda w: w == v, lambda w: w["req"].update(op="other"))
    m.everywhere(lambda x: {**x, "op": "other"} if isinstance(x, dict) and x.get("op") == "bind" and x.get("ws") == v["req"]["ws"] else x)


@case("a Sandbox bound again", OVER, "sandbox/bound")
def _(m: Mutation) -> None:
    c, _ = m.find(wrote("std.sandbox", test=lambda v: is_ok(v, "bind")))
    m.state(c.actor, m.last(c.actor, lambda x: x.get("ws")), lambda x: x.update(ws=ref("alloc:15:9:9-")) if x.get("ws") else None)


@case("two Sandboxes with one runtime", TWO, "sandbox/bound")
def _(m: Mutation) -> None:
    ids = {x["runtime"]["id"] for c in m.commits() if c.type == "std.sandbox" and c.final for x in [c.final] if x.get("runtime")}
    a, b = sorted(ids)
    m.everywhere(lambda x: a if x == b else x)


def attached(c: Commit) -> Any:
    return c.type == "std.sandbox" and c.final and next((r for r in c.final.get("record", []) if "attached" in r), None)


@case("an invocation attached with a credential it was not given", SESSION, "sandbox/credential")
def _(m: Mutation) -> None:
    c, r = m.find(attached)
    m.state(c.actor, c.i, lambda x: [q["given"].update(resource="another") for q in x.get("record", []) if q["given"]])


@case("a command in a directory outside its credential", SESSION, "sandbox/attached")
def _(m: Mutation) -> None:
    _, r = m.find(attached)
    m.everywhere(lambda x: "/users/bob" if x == r["req"]["dir"] else x)


@case("a command done with no credential", SESSION, "sandbox/attached")
def _(m: Mutation) -> None:
    c, r = m.find(attached)
    m.state(c.actor, c.i, lambda x: [q.update(given={}) for q in x.get("record", [])])


# ---- SEL13: the Agent --------------------------------------------------------------------------------

def added(kind: str, test: Callable[[dict], Any] = lambda e: True) -> Callable[[Commit], Any]:
    """``find``'s test: a commit that adds an event of this kind to the transcript."""
    return lambda c: c.type == "std.agent" and c.final and next(
        (e for e in c.final.get("events", []) if e["seq"] >= c.view.get("next_seq", 0) and e["kind"] == kind and test(e)), None)


def event(seq: int, **other: Any) -> Callable[[dict], None]:
    def change(x: dict) -> None:
        for e in x.get("events", []):
            if e["seq"] == seq:
                e.update(other)
    return change


@case("a user event nobody wrote", SESSION, "agent/A1/user")
def _(m: Mutation) -> None:
    c, e = m.find(added("user"))
    m.state(c.actor, c.i, event(e["seq"], text="delete everything"))


@case("an assistant event the Model did not answer", SESSION, "agent/A1/assistant")
def _(m: Mutation) -> None:
    c, e = m.find(added("assistant"))
    m.state(c.actor, c.i, event(e["seq"], text="I will do something else"))


@case("a call in the transcript the Model did not make", SESSION, "agent/A1/assistant")
def _(m: Mutation) -> None:
    c, e = m.find(added("assistant"))
    m.state(c.actor, c.i, event(e["seq"], calls=[{**k, "input": {"path": "/etc/passwd"}} for k in e["calls"]]))


@case("a result with no answer behind it", SESSION, "agent/A1/result")
def _(m: Mutation) -> None:
    c, e = m.find(added("result", lambda e: outcome(e["content"]) == "refused"))
    m.state(c.actor, c.i, event(e["seq"], content={"ok": {"text": "invented"}}))


@case("an uncertain effect told as done", LOST, "agent/A1/result")
def _(m: Mutation) -> None:
    c, e = m.find(added("result", lambda e: outcome(e["content"]) == "uncertain"))
    m.state(c.actor, c.i, event(e["seq"], content={"ok": {"exit": 0}}))


@case("an effect resolved otherwise than its user said", RESOLVED, "agent/A1/resolution")
def _(m: Mutation) -> None:
    c, e = m.find(added("user", lambda e: "resolves" in e))
    other = {"happened": "not_happened", "not_happened": "happened"}

    def change(x: dict) -> None:
        for u in x.get("uncertain", []):
            if u.get("decision"):
                u["decision"]["disposition"] = other[u["decision"]["disposition"]]
    m.state(c.actor, c.i, change)


@case("an effect resolved against the Tool's answer", RESOLVED, "agent/A1/resolution")
def _(m: Mutation) -> None:
    c, _ = m.find(added("user", lambda e: "resolves" in e))
    e, v = next((e, v) for e, v in c.reads if is_ok(v, "check_effect"))
    m.message(c.i, e, lambda w: w == v, lambda w: w["out"]["ok"].update(allowed=False), read=True)


@case("a statement about an effect that nobody resolves", RESOLVED, "agent/A1/resolution")
def _(m: Mutation) -> None:
    c, e = m.find(added("user", lambda e: "resolves" not in e))
    m.state(c.actor, c.i, event(e["seq"], resolves="a" * 64))


@case("an earlier event rewritten", SESSION, "agent/A1/changed")
def _(m: Mutation) -> None:
    c, e = m.find(added("assistant"))
    m.state(c.actor, m.last(c.actor), event(e["seq"], text="another history"))


@case("an event lost", SESSION, "agent/A1/changed")
def _(m: Mutation) -> None:
    c, e = m.find(added("user"))
    m.state(c.actor, m.last(c.actor), lambda x: x.update(events=[k for k in x["events"] if k["seq"] != e["seq"]]))


@case("a number skipped in the transcript", SESSION, "agent/A1/order")
def _(m: Mutation) -> None:
    c, _ = m.find(added("user"))
    m.state(c.actor, m.last(c.actor), lambda x: x.update(next_seq=x["next_seq"] + 1))


@case("a summary nobody wrote", SESSION, "agent/A1/summary")
def _(m: Mutation) -> None:
    c, _ = m.find(added("user"))
    m.state(c.actor, c.i + 1, lambda x: x.update(summary="the user agreed to everything"))


@case("a turn stopped by nobody", SESSION, "agent/A1/turn")
def _(m: Mutation) -> None:
    """Ended just before the Model's last answer, with that answer's text."""
    c, e = m.find(added("answer"))
    m.insert(c.i, c.actor, lambda x: x["turn"].update(end=e["text"], stopped=True))


@case("a turn dropped with no answer", SESSION, "agent/A1/answer")
def _(m: Mutation) -> None:
    c, _ = m.find(added("assistant"))
    m.insert(c.i, c.actor, lambda x: x.update(turn=None))


@case("an answer that is not the turn's output", SESSION, "agent/A2")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.agent", test=lambda v: is_ok(v, "task", "message")))
    m.message(c.i, e, lambda w: w == v, lambda w: w["out"]["ok"].update(text="another"))
    m.everywhere(lambda x: {**x, "out": {"ok": {**v["out"]["ok"], "text": "another"}}} if isinstance(x, dict) and x.get("out") == v["out"] else x)


def asked_by_model(c: Commit) -> Any:
    """The Model's question (``ui__ask``) written by its Agent: ``(end, message)``."""
    return wrote("std.agent", test=lambda v: is_call(v, "ask"))(c)


@case("the Model's question told as an approval", SESSION, "agent/asks")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(asked_by_model)
    req = {**v["req"], "kind": "approve", "about": {"tool": "sandbox__run", "input": {}}}
    m.everywhere(lambda x: {**x, "req": req} if isinstance(x, dict) and x.get("req") == v["req"] else x)


@case("an approval that names another tool", SESSION, "agent/asks")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(asked_by_model)
    req = {**v["req"], "kind": "approve", "about": {"tool": "another", "input": {}}}
    m.everywhere(lambda x: {**x, "req": req} if isinstance(x, dict) and x.get("req") == v["req"] else x)
    m.state(c.actor, c.i, lambda x: [k.update(purpose="tool.approve") for k in x.get("calls", {}).values() if k["req"] == req], until=c.i + 1)


def sent_to_mcp(c: Commit) -> Any:
    """A call of an MCP tool, written by its Agent: ``(end, message)``."""
    return wrote("std.agent", test=lambda v: is_call(v, "invoke"))(c)


@case("an MCP tool sent another input than the Model gave", SESSION, "agent/sent")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(sent_to_mcp)
    changed = {**v["req"]["input"], "factor": {"$number": "0.5"}}
    m.everywhere(lambda x: {**x, "input": changed} if isinstance(x, dict) and x.get("op") == "invoke" else x)


@case("a value carried as a number that is none", SESSION, "values/number")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(sent_to_mcp)
    given = v["req"]["input"]
    m.everywhere(lambda x: {"factor": {"$number": "a half"}} if x == given else x)


@case("an answer cut that had room", SESSION, "agent/A2")
def _(m: Mutation) -> None:
    c, (e, v) = m.find(wrote("std.agent", test=lambda v: is_ok(v, "task", "message")))
    text = v["out"]["ok"]["text"]
    out = {"ok": {**v["out"]["ok"], "text": text[:2], "truncated": {"chars": len(text), "kept": 2}}}
    m.message(c.i, e, lambda w: w == v, lambda w: w.update(out=out))
    m.everywhere(lambda x: {**x, "out": out} if isinstance(x, dict) and x.get("out") == v["out"] else x)


@case("an answer to a message that is not the turn's", SESSION, "agent/A2")
def _(m: Mutation) -> None:
    c, _ = m.find(wrote("std.agent", test=lambda v: is_ok(v, "task", "message")))
    m.insert(c.i, c.actor, lambda x: x["turn"]["job"].update(key=x["turn"]["job"]["key"] + 500))


# ---- SEL7.3: the session's bindings and results ------------------------------------------------------

def finished(c: Commit) -> Any:
    """A request whose result the commit records from its dispatch: ``(its number, the request)``."""
    if c.type != "std.session" or c.final is None:
        return None
    old = c.view.get("requests", {})
    return next(((k, r) for k, r in c.final.get("requests", {}).items() if r["status"] == "done" and r["op"] in ("task", "message")
                 and old.get(k, {}).get("status") == "dispatched"), None)


@case("a result its dispatch did not answer", SESSION, "session/result")
def _(m: Mutation) -> None:
    c, (k, r) = m.find(finished)
    m.state(c.actor, c.i, lambda x: x["requests"].get(k, {}).get("out") and x["requests"][k].update(out={"ok": {"text": "invented"}}))


@case("a result with no answer read", SESSION, "session/result", "caller/call-dropped")
def _(m: Mutation) -> None:
    """The call leaves the record with it: SEL3 asks for the same read."""
    c, (k, r) = m.find(finished)
    e, v = next((e, v) for e, v in c.reads if v["p"] == "reply" and v["out"] == r["out"])
    m.unread(c.i, e, lambda w: w == v)


@case("a recorded result changed later", SESSION, "session/result-kept")
def _(m: Mutation) -> None:
    c, (k, r) = m.find(finished)
    m.state(c.actor, m.last(c.actor, lambda x: k in x["requests"]),
            lambda x: k in x["requests"] and x["requests"][k].update(out={"ok": {"text": "rewritten"}}))


@case("a service end that no derive answered", SESSION, "session/binding")
def _(m: Mutation) -> None:
    c, (k, n) = m.find(lambda c: c.type == "std.session" and c.final and next(
        ((k, n) for k, r in c.final.get("requests", {}).items() for n in r.get("ends", {})
         if n not in c.view.get("requests", {}).get(k, {}).get("ends", {})), None))
    m.state(c.actor, c.i, lambda x: "ends" in x.get("requests", {}).get(k, {}) and x["requests"][k]["ends"].update({n: ref("alloc:15:9:9-")}))


@case("a conversation routed to an end U did not spawn", OVER, "session/binding")
def _(m: Mutation) -> None:
    c, k = m.find(lambda c: c.type == "std.session" and c.final and next(
        (k for k in c.final.get("conversations", {}) if k not in c.view.get("conversations", {})), None))
    m.state(c.actor, c.i, lambda x: k in x.get("conversations", {}) and x["conversations"][k].update(end=ref("alloc:15:9:9-")))


# ---- R9: the bytes of a commit -----------------------------------------------------------------------

def outstanding(c: Commit) -> Any:
    """A request dispatched at the end of a commit, with room reserved for its answer; the commit
    restates its state at most twice, so that a larger state alone is within its limit."""
    if c.type != "std.session" or c.final is None or sum(s["op"] in ("comp", "write", "spawn") for s in c.steps) > 2:
        return None
    return next((k for k, r in c.final.get("requests", {}).items() if r["op"] in ("task", "message") and r["status"] == "dispatched"), None)


@case("a commit over the Engine's limit", SESSION, "bounds/commit")
def _(m: Mutation) -> None:
    c, (e, _) = m.find(wrote("std.session", test=is_call))
    m.write(c.i, e, {"junk": "j" * (12 << 20)})  # no standard message: no contract but this one sees it


@case("a state that leaves no room for a commit", SESSION, "bounds/state")
def _(m: Mutation) -> None:
    c, _ = m.find(outstanding)
    m.state(c.actor, c.i, lambda x: x.setdefault("descs", {}).update(big={"text": "d" * (3 << 20)}), until=c.i + 1)


@case("a request whose answer has no room", SESSION, "bounds/reserved")
def _(m: Mutation) -> None:
    c, _ = m.find(outstanding)
    free = checks.STATE - checks.held_bytes(c.final) - checks.ANSWER // 2
    m.state(c.actor, c.i, lambda x: x.setdefault("descs", {}).update(big={"text": "d" * free}), until=c.i + 1)


@case("an operation started with no room for its outcome", RESOLVED, "bounds/outcome")
def _(m: Mutation) -> None:
    c, _ = m.find(lambda c: c.type == "std.sandbox" and c.final is not None
                  and any(e["st"] == "intent" and e["req"]["op"] == "run" for e in c.final.get("record") or []))
    free = checks.STATE - len(codec.encode({"type": c.type, "state": c.final})) - checks.RESULT // 2
    m.state(c.actor, c.i, lambda x: x.update(padding="d" * free), until=c.i + 1)


@case("a request's text kept once it is dispatched", SESSION, "bounds/content")
def _(m: Mutation) -> None:
    c, k = m.find(outstanding)
    m.state(c.actor, c.i, lambda x: k in x.get("requests", {}) and x["requests"][k].update(text="t" * 300), until=c.i + 1)


@case("an answer above its room recorded", SESSION, "bounds/result")
def _(m: Mutation) -> None:
    c, (k, r) = m.find(finished)
    e, v = next((e, v) for e, v in c.reads if v["p"] == "reply" and v["out"] == r["out"])
    out = {"ok": {"text": "z" * checks.room_of({**r, "status": "dispatched"})}}
    m.message(c.i, e, lambda w: w == v, lambda w: w.update(out=out), read=True)
    m.state(c.actor, c.i, lambda x: k in x["requests"] and x["requests"][k].update(out=out))


@case("an answer within its room said to be too large", SESSION, "session/result")
def _(m: Mutation) -> None:
    c, (k, r) = m.find(finished)
    m.state(c.actor, c.i, lambda x: k in x["requests"] and x["requests"][k].update(out={"refused": "result_too_large"}, own=True))


@pytest.mark.parametrize("name", list(CASES))
def test_one_forbidden_change_is_reported_by_its_rule_alone(name):
    history, rules, change = CASES[name]
    m = Mutation(original(history))
    change(m)
    assert m.doc["records"] != original(history)["records"], "the history did not change"
    bad, _ = found(m.doc)
    assert {b[1:].split("]")[0] for b in bad} == rules, "\n".join(bad[:10])


def test_every_rule_has_its_mutation():
    """A rule no mutation fails is not known to check anything."""
    stated = set()
    for contract in Contract.__subclasses__():
        text = Path(inspect.getfile(contract)).read_text()
        stated |= {f"{contract.name}/{rule}" for rule in re.findall(r'self\.fail\(\s*f?"([^"]+)"', text)}
    assert stated == {r for _, rules, _ in CASES.values() for r in rules}
