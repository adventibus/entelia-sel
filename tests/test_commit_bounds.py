"""Every standard executor whose state or messages carry data of a user's size keeps its commits
within the Engine's ``max_request_bytes`` (programs.md §18; ``entelia_std.bounds``): each is given
more than one commit can hold, every commit is measured as it would be sent, and nothing is left
unanswered. The User executor's own tests are in ``test_session_bounds.py``."""

from __future__ import annotations

import json
import string
from collections import Counter
from types import SimpleNamespace
from typing import Any

import pytest
from entelia_agent import harness
from entelia_interaction import InteractionState, UserInteraction
from entelia_mcp import Mcp, McpState
from entelia_model import Model, ModelState
from entelia_model.protocol import result
from entelia_sandbox.attachment import LISTED, LISTED_BYTES, listed
from entelia_std import bounds, runtime
from entelia_std import protocol as P
from entelia_workspace import Scope, Workspace, WorkspaceState
from inprocess import Bench
from test_agent import AUTH, MCP, SB, SKILL, WS, World, calling, make

LIMIT = 16 << 20


@pytest.fixture(autouse=True)
def worker(effect_ledger):
    yield
    runtime.configure({})


def sent(c: Any) -> int:
    """The bytes of the commit's request."""
    return len(json.dumps({"steps": [s.to_json() for s in c.steps], "view": "v" * 4096}))


def measured_bench(program: Any, make: Any, callers: int) -> Bench:
    """Callers ``0``, ``1``, …, ``a``, …; every commit of the service is measured as it is made."""
    b = Bench(program, make, (string.digits + string.ascii_letters)[:callers])
    apply = b.s.apply

    def apply_measured(act: Any, steps: Any, after: Any, inputs: Any) -> Any:
        if act.name == "it":
            b.largest = max(b.largest, n := sent(SimpleNamespace(steps=steps)))
            assert n <= LIMIT, f"a commit takes {n} bytes"
        return apply(act, steps, after, inputs)
    b.s.apply, b.largest = apply_measured, 0
    b.got = {n: {} for n in b.out}
    return b


def collect(b: Bench) -> dict[str, dict]:
    """Runs to rest; every answer so far, by caller and key."""
    b.s.run()
    for n in b.out:
        b.got[n] |= b.ask(n)
    return b.got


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
    return measured_bench(Workspace, lambda own: WorkspaceState(resource="r", scopes=[
        Scope(e, f"/users/u{i}", "rw") for i, e in vars(own).items()]), callers)


def test_a_workspace_answers_everyone_who_reads_and_writes_at_once(monkeypatch):
    """One Workspace serves every session: a call with no room for its answer waits unread, and is
    answered once others' results are released."""
    b = files(monkeypatch, 1_000_000, 8)
    for i in b.out:
        b.send(i, (1, {"op": "read", "path": f"/users/u{i}/f"}), (2, {"op": "write", "path": f"/users/u{i}/g", "text": "w" * 1_000_000}))
    for _ in range(40):
        if all(len(got) == 2 for got in collect(b).values()):
            break
        for i, got in b.got.items():  # each caller releases what it has read
            b.send(i, P.Release(3 if len(got) == 2 else 2 if 1 in got else 1))
    assert all(P.outcome(got[k]) == "ok" for got in b.got.values() for k in (1, 2))


def test_a_read_above_the_bound_is_refused_with_its_size_and_read_in_parts(monkeypatch):
    b = files(monkeypatch, 3_000_000, 1)
    got = b.ask("0", (1, {"op": "read", "path": "/users/u0/f"}), (2, {"op": "list", "path": "/users/u0/d"}))
    why = got[1]["refused"]
    assert why["why"] == "too_large" and why["size"] == 3_000_000 and 0 < why["most"] < 3_000_000
    page = got[2]["ok"]                     # a long directory is listed in pages (workspace.md §3)
    assert 0 < len(page["names"]) < 20_000 and page["next"]
    at, key, read = 0, 3, 0
    while at < 3_000_000:
        b.send("0", P.Release(key))
        out = b.ask("0", (key, {"op": "read", "path": "/users/u0/f", "offset": at, "length": 1_000_000}))[key]["ok"]
        assert out["size"] == 3_000_000 and out["next"] == at + len(out["text"])
        at, key, read = out["next"], key + 1, read + len(out["text"])
    assert read == 3_000_000


class Echo:
    """A model whose answer is as long as the question."""
    effect = "read"

    def __init__(self, cfg: Any, conn: Any) -> None:
        pass

    def infer(self, model: str, request: dict) -> dict:
        return result("a" * len(request["messages"][0]["text"]))


def test_a_models_answer_above_the_bound_is_refused_and_every_caller_is_served():
    runtime.configure({**runtime.config(), "model_drivers": {"echo": f"{__name__}:Echo"}})
    b = measured_bench(Model, lambda own: ModelState(model="m", target={"driver": "echo"}), 10)
    for i in b.out:
        b.send(i, *((k, {"op": "infer", "messages": [{"role": "user", "text": "q" * (n << 10)}]}) for k, n in ((1, 200), (2, 400))))
    for _ in range(40):
        for i, got in collect(b).items():
            b.send(i, P.Release(min(k for k in (1, 2, 3) if k not in got)))
    for got in b.got.values():
        assert P.outcome(got[1]) == "ok" and got[2]["refused"].startswith("result_too_large")


def test_an_mcp_tools_large_result_is_cut_and_one_outside_the_data_model_told(monkeypatch):
    class Client:
        def session(self, server: Any, requests: list, secret: Any) -> list:
            size = requests[0]["params"]["arguments"].get("size")
            return [{"result": {"content": [{"type": "text", "text": "t" * size if size else "\ud800"}]}}]
    monkeypatch.setattr("entelia_mcp.connect", lambda *a, **k: (Client(), None))
    monkeypatch.setattr("entelia_mcp.credentials.resolve", lambda *a, **k: "secret")
    b = measured_bench(Mcp, lambda own: McpState(server="s", effect="idempotent", ends="open"), 1)
    got = b.ask("0", *((k, {"op": "invoke", "operation": "t", "input": args, "cred": "c"}) for k, args in ((1, {"size": 3 << 20}), (2, {}))))
    assert all(P.outcome(o) == "ok" for o in got.values()), {k: str(o)[:200] for k, o in got.items()}
    cut, odd = got[1]["ok"], got[2]["ok"]  # it ran: never told as a refusal
    assert cut["bytes"] > 3 << 20 and len(cut["truncated"]) < bounds.result()
    assert "ud800" in odd["truncated"]


def test_a_sandboxs_file_lists_are_bounded_and_say_whether_they_are_whole():
    names = [f"d/{i}" for i in range(5000)]
    assert listed(names) == (names[:LISTED], False) and listed(names[:3]) == (names[:3], True)
    cut, whole = listed(["n" * 4000] * 100)
    assert len("".join(cut)) < LISTED_BYTES + 100 and not whole
    assert bounds.representable(listed(["bad\udcff"])[0])


def test_a_question_above_its_bound_is_refused_and_many_notices_fit():
    b = measured_bench(UserInteraction, lambda own: InteractionState(parent=vars(own)["0"]), 2)
    got = b.ask("1", (1, {"op": "ask", "question": "q" * (bounds.prompt() + 1)}),
                *((k, {"op": "ask", "question": "q" * (bounds.prompt() - 200)}) for k in range(2, 60)))
    assert got == {1: P.refused("too_long")}
    assert len(b.s.sent(P.Prompt)) > 30


# ---- the Agent -------------------------------------------------------------------------------------

def measured(sim: Any) -> int:
    for c in sim.commits:
        assert sent(c) <= LIMIT, f"a commit takes {sent(c)} bytes"
    return max(map(sent, sim.commits))


HUGE = {"limits": {k: 1_000_000 for k in harness.LIMITS}}  # what a user's settings may ask for


@pytest.mark.parametrize(("own", "chars"), [({}, 200 << 10), ({}, 15_000), (HUGE, 60_000)],
                         ids=["messages over the limit", "defaults", "every limit set to a million"])
@pytest.mark.bounds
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
    sim = make(script, ends={"workspace": WS, "sandbox": SB}, **own)
    world = sim.world  # type: ignore[attr-defined]
    sim.answer["sandbox"] = lambda req, force=False: P.ok({"stdout": big}) if req["op"] == "run" else world.sandbox(req)
    for k in range(12):
        sim.call(k + 1, {"op": "message", "text": "m" * chars})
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
    world = World(calling(), store=store)
    sim = make(world.script, world, ends={"workspace": WS, "mcp": MCP, "auth": AUTH})
    sim.answer["workspace"] = lambda req, force=False: (
        P.ok({"text": store[req["path"]][:req["length"]], "size": 60_100, "next": req["length"]})
        if req["op"] == "read" and req["path"] in store and "length" in req else world.workspace(req))
    sim.answer["narrowed"] = sim.answer["workspace"]
    sim.answer["mcp"] = lambda req, force=False: P.ok({"tools": [
        {"name": f"t{i}", "description": "x" * 2000, "input_schema": {"type": "object"}} for i in range(120)]}) \
        if req["op"] == "list" else world.mcp(req)
    sim.call(1, {"op": "message", "text": "hi"})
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
