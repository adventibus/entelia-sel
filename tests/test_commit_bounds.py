"""Every standard executor whose state or messages carry data of a user's size keeps its commits
within the Engine's ``max_request_bytes`` (programs.md §18; ``entelia_std.bounds``): each is given
more than one commit can hold, every commit is measured as it would be sent, and nothing is left
unanswered. The User executor's own tests are in ``test_session_bounds.py``."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pytest
from entelia.execution import check
from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_agent import harness
from entelia_interaction import InteractionState, UserInteraction
from entelia_mcp import Mcp, McpState
from entelia_model import Model, ModelState
from entelia_model.protocol import result
from entelia_sandbox.attachment import LISTED, LISTED_BYTES, listed
from entelia_std import bounds, runtime
from entelia_std import protocol as P
from entelia_workspace import Workspace, WorkspaceState
from test_agent import SKILL, calling, make, workspace

LIMIT = 16 << 20


@pytest.fixture(autouse=True)
def worker(effect_ledger):
    yield
    runtime.configure({})


def sent(c: Any) -> int:
    """The bytes of the commit's request."""
    return len(json.dumps({"steps": [s.to_json() for s in c.steps], "view": "v" * 4096}))


class Bench:
    """A program and the ends it owns; what is written to it stays unread until it reads it."""

    def __init__(self, program: Any, state: Any, ends: int) -> None:
        self.p, self.s, self.n, self.largest = program, state, 1, 0
        self.ends = [Endpoint(Init(i), "+") for i in range(ends)]
        self.incoming: dict[Endpoint, Payload] = {e: Payload() for e in self.ends}
        self.written: list[tuple[Endpoint, Any]] = []

    def put(self, i: int, m: Any) -> None:
        self.incoming[self.ends[i]] = self.incoming[self.ends[i]] + m.payload()

    def settle(self, limit: int = 500) -> None:
        for _ in range(limit):
            view = View(self.p.typed_state(self.s), self.incoming)
            c = translate(self.p, view, x=7, n=self.n, trace=True)
            if c.kind != "step":
                return
            size = sent(c)
            self.largest = max(self.largest, size)
            assert size <= LIMIT, f"a commit takes {size} bytes"
            after = check(view, self.n, c.steps)
            self.n, self.s = self.n + 1, c.states[-1]
            self.incoming = dict(after.endpoints)
            for st in c.steps:
                if type(st).__name__ == "Write":
                    self.written += [(st.ep, m) for m, n in st.value.items() for _ in range(n)]
        raise AssertionError("no rest")

    def replies(self, i: int) -> dict:
        got = [P.Reply.from_bytes(m) for e, m in self.written if e == self.ends[i]]
        return {r.key: r.out for r in got if type(r) is P.Reply}


class Files:
    """A storage of one large file."""

    def __init__(self, size: int) -> None:
        self.data = b"f" * size

    def stat(self, *a: Any) -> dict:
        return {"kind": "file", "size": len(self.data)}

    def read_bytes(self, *a: Any) -> bytes:
        return self.data

    def read_range(self, r: str, p: str, path: str, offset: int, length: int) -> bytes:
        return self.data[offset:offset + length]

    def write(self, r: str, p: str, path: str, text: str, **k: Any) -> bool:
        return True

    def list(self, *a: Any) -> list[str]:
        return [f"name-{i:06}" * 8 for i in range(20_000)]


def files(monkeypatch, size: int, callers: int) -> Bench:
    monkeypatch.setattr("entelia_workspace.targets.resolve", lambda *a, **k: Files(size))
    b = Bench(Workspace(), None, callers)
    b.s = WorkspaceState(resource="r", scopes=[[P.ref(e), f"/users/u{i}", "rw"] for i, e in enumerate(b.ends)])
    return b


def test_a_workspace_answers_everyone_who_reads_and_writes_at_once(monkeypatch):
    """One Workspace serves every session: a call with no room for its answer waits unread, and is
    answered once others' results are released."""
    b = files(monkeypatch, 1_000_000, 8)
    for i in range(8):
        b.put(i, P.Call(1, {"op": "read", "path": f"/users/u{i}/f"}))
        b.put(i, P.Call(2, {"op": "write", "path": f"/users/u{i}/g", "text": "w" * 1_000_000}))
    for _ in range(40):
        b.settle()
        if all(len(b.replies(i)) == 2 for i in range(8)):
            break
        for i in range(8):  # each caller releases what it has read
            done = b.replies(i)
            b.put(i, P.Release(3 if len(done) == 2 else 2 if 1 in done else 1))
    assert all(P.outcome(out) == "ok" for i in range(8) for out in b.replies(i).values())
    assert all(len(b.replies(i)) == 2 for i in range(8))


def test_a_read_above_the_bound_is_refused_with_its_size_and_read_in_parts(monkeypatch):
    b = files(monkeypatch, 3_000_000, 1)
    b.put(0, P.Call(1, {"op": "read", "path": "/users/u0/f"}))
    b.put(0, P.Call(2, {"op": "list", "path": "/users/u0/d"}))
    b.settle()
    why = b.replies(0)[1]["refused"]
    assert why.startswith("too_large: 3000000 bytes, at most ") and "offset and length" in why
    assert b.replies(0)[2] == P.refused("too_large: 20000 names in one directory")
    at, key, got = 0, 3, 0
    while at < 3_000_000:
        b.put(0, P.Release(key))
        b.put(0, P.Call(key, {"op": "read", "path": "/users/u0/f", "offset": at, "length": 1_000_000}))
        b.settle()
        out = b.replies(0)[key]["ok"]
        assert out["size"] == 3_000_000 and out["next"] == at + len(out["text"])
        at, key, got = out["next"], key + 1, got + len(out["text"])
    assert got == 3_000_000


def test_a_models_answer_above_the_bound_is_refused_and_every_caller_is_served(monkeypatch):
    class Big:
        def infer(self, model: str, request: dict) -> dict:
            return result("a" * len(request["messages"][0]["text"]))
    monkeypatch.setattr("entelia_model.targets.resolve", lambda *a, **k: Big())
    b = Bench(Model(), ModelState(model="m"), 10)
    for i in range(10):
        b.put(i, P.Call(1, {"op": "infer", "messages": [{"role": "user", "text": "q" * (200 << 10)}]}))
        b.put(i, P.Call(2, {"op": "infer", "messages": [{"role": "user", "text": "q" * (400 << 10)}]}))
    for _ in range(40):
        b.settle()
        for i in range(10):
            b.put(i, P.Release(min(k for k in (1, 2, 3) if k not in b.replies(i))))
    for i in range(10):
        assert P.outcome(b.replies(i)[1]) == "ok" and b.replies(i)[2]["refused"].startswith("result_too_large")


def test_an_mcp_tools_large_result_is_cut_and_one_outside_the_data_model_told(monkeypatch):
    class Client:
        def session(self, server: Any, requests: list, secret: Any) -> list:
            size = requests[0]["params"]["arguments"].get("size")
            return [{"result": {"content": [{"type": "text", "text": "t" * size if size else "\ud800"}]}}]
    monkeypatch.setattr("entelia_mcp.connect", lambda *a, **k: (Client(), None))
    monkeypatch.setattr("entelia_mcp.credentials.resolve", lambda *a, **k: "secret")
    b = Bench(Mcp(), McpState(server="s", effect="idempotent"), 1)
    for k, args in ((1, {"size": 3 << 20}), (2, {})):
        b.put(0, P.Call(k, {"op": "invoke", "operation": "t", "input": args, "cred": {}}))
    b.settle()
    assert all(P.outcome(o) == "ok" for o in b.replies(0).values()), {k: str(o)[:200] for k, o in b.replies(0).items()}
    cut, odd = b.replies(0)[1]["ok"], b.replies(0)[2]["ok"]  # it ran: never told as a refusal
    assert cut["bytes"] > 3 << 20 and len(cut["truncated"]) < bounds.result()
    assert "ud800" in odd["truncated"]


def test_a_sandboxs_file_lists_are_bounded_and_say_how_many_more():
    names = [f"d/{i}" for i in range(5000)]
    assert listed(names) == [*names[:LISTED], f"({5000 - LISTED} more)"] and listed(names[:3]) == names[:3]
    assert len("".join(listed(["n" * 4000] * 100))) < LISTED_BYTES + 100
    assert bounds.representable(listed(["bad\udcff"]))


def test_a_question_above_its_bound_is_refused_and_many_notices_fit():
    b = Bench(UserInteraction(), None, 3)
    b.s = InteractionState(parent=b.ends[0])
    b.put(1, P.Call(1, {"op": "ask", "question": "q" * (bounds.prompt() + 1)}))
    for k in range(2, 60):
        b.put(1, P.Call(k, {"op": "ask", "question": "q" * (bounds.prompt() - 200)}))
    b.settle()
    assert b.replies(1)[1] == P.refused("too_long")
    asked = [m for e, m in b.written if type(P.Prompt.from_bytes(m)) is P.Prompt]
    assert len(asked) > 30


# ---- the Agent -------------------------------------------------------------------------------------

def measured(sim: Any) -> int:
    for c in sim.commits:
        assert sent(c) <= LIMIT, f"a commit takes {sent(c)} bytes"
    return max(map(sent, sim.commits))


HUGE = {"limits": {k: 1_000_000 for k in harness.LIMITS}}  # what a user's settings may ask for


@pytest.mark.parametrize(("own", "chars"), [({}, 200 << 10), ({}, 15_000), (HUGE, 60_000)],
                         ids=["messages over the limit", "defaults", "every limit set to a million"])
def test_an_agent_that_is_given_too_much_keeps_its_commits_in_bounds(own, chars):
    """Long messages, large tool results, five calls at once, long answers, turn after turn."""
    big = "r" * (250 << 10)
    n = {"i": 0}

    def script(req: dict) -> dict:
        n["i"] += 1
        if n["i"] % 4:
            return result("thinking " * 2000, calls=[{"id": f"x{n['i']}-{j}", "name": "sandbox__run",
                                                      "input": {"argv": ["cat", "v" * 20_000, str(j)]}} for j in range(5)])
        return result("e" * (200 << 10))
    sim = make(script, **own)
    sim.answer["sandbox"] = lambda req, force=False: P.ok({"stdout": big})
    for k in range(12):
        sim.user(k + 1, {"op": "message", "text": "m" * chars})
        if k % 3 == 2:
            sim.settle(3000)
    sim.settle(3000)
    assert len(sim.replies) == 12, "every message answered"
    measured(sim)
    if chars < 200 << 10:  # within the limits: each turn ran
        assert n["i"] >= 12 * 2, sorted({str(r["out"])[:80] for r in sim.replies})
        assert all(P.outcome(r["out"]) == "ok" for r in sim.replies)
    else:
        assert {str(r["out"]) for r in sim.replies} == {str(P.refused("too_long"))}
    said = [r["out"]["ok"] for r in sim.replies if P.outcome(r["out"]) == "ok"]
    assert all(bounds.size(a) <= bounds.answer() for a in said)
    assert all("truncated" in a for a in said if len(a["text"]) > 50_000)


def test_large_skills_and_tools_do_not_fill_the_agent():
    store = {f"/u/skills/s{i}/SKILL.md": f"---\nname: s{i}\ndescription: {'d' * 60_000}\n---\n" for i in range(60)}
    store["/u/skills/review/SKILL.md"] = SKILL
    sim = make(calling(), store=store)
    sim.answer["workspace"] = lambda req, force=False, f=workspace(store): (
        P.ok({"text": store[req["path"]][:req["length"]], "size": 60_100, "next": req["length"]})
        if req["op"] == "read" and req["path"] in store and "length" in req else f(req))
    sim.answer["mcp"] = lambda req, force=False: P.ok({"tools": [
        {"name": f"t{i}", "description": "x" * 2000, "input_schema": {"type": "object"}} for i in range(120)]}) \
        if req["op"] == "list" else P.ok()
    sim.user(1, {"op": "message", "text": "hi"})
    sim.settle(2000)
    assert [P.outcome(r["out"]) for r in sim.replies] == ["ok"], sim.replies
    measured(sim)
    assert bounds.size(sim.s.to_value()) < bounds.state() // 2


def test_the_parts_of_a_commit_add_up_to_the_limit():
    """What ``bounds`` gives each part, for any limit a deployment sets."""
    for limit in (1 << 20, 4 << 20, 16 << 20):
        cfg = {"max_request_bytes": limit}
        whole = (bounds.payload(cfg) + 2) // 3 * 4 + (64 << 10)
        assert whole <= limit + 4
        assert 4 * bounds.state(cfg) + 2 * (bounds.message(cfg) // 2) <= bounds.payload(cfg) * 1.03
    assert Counter(bounds.cut("é" * 10, 5)) == {"é": 2}
