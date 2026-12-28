"""Every commit the User executor makes fits in the Engine's ``max_request_bytes`` (R9), whatever
its clients, its Agents and its services do: a session is filled in every way, judged by the size of
each commit as it would be sent, and then still releases, responds, stops and ends."""

from __future__ import annotations

import json

import pytest
from entelia.wire import Endpoint, Init, Payload
from entelia_conformance import checks
from entelia_conformance.contracts import checked
from entelia_interaction import UserInteraction  # noqa: F401 — the service of the world
from entelia_session import lanes as L
from entelia_session.state import Conversation, Stage, prompt_id
from entelia_std import bounds, runtime
from entelia_std import protocol as P
from entelia_std.record import St
from test_interaction_lifecycle import ALLOW, CTRL, LANE, World, req

LIMIT = 16 << 20
ALLOWED = {**ALLOW, "alice": ALLOW["alice"] + [f"session:{op}" for op in ("open", "message", "stop", "close", "end", "file")]}


class Full(World):
    """The world of test_interaction_lifecycle, with a Workspace and a conversation's Agent that are
    no programs: both answer when told, with what they are told."""

    def __init__(self) -> None:
        self.largest = 0
        super().__init__()
        self.files, self.agent = Endpoint(Init(3), "+"), Endpoint(Init(4), "+")  # U's ends
        for e, o in ((self.files, "W"), (self.agent, "A")):
            self.own[e], self.inc[e], self.own[e.dual], self.inc[e.dual] = "U", Payload(), o, Payload()
        self.u.scoped["workspace"] = self.files
        self.u.descs["workspace"] = {"kind": "workspace"}
        self.u.conversations["c1"] = Conversation(self.agent)
        self.history, self.records, self.saved = [self.snapshot()], [], []
        self.next = {LANE: 0, CTRL: 1024}

    def save(self) -> None:
        """No test here restores: the copies would only take time."""

    def apply(self, name: str, c) -> None:
        size = len(json.dumps({"steps": [s.to_json() for s in c.steps], "inputs": [1] * len(c.inputs), "view": "v" * 4096}))
        self.largest = max(self.largest, size)
        assert size <= LIMIT, f"a commit of {name} takes {size} bytes"
        super().apply(name, c)

    def send(self, op: str, lane: str = LANE, **x) -> int:
        seq = self.next[lane]
        self.next[lane] += 1
        self.submit(req(op, lane=lane, seq=seq, **x))
        return seq

    def calls(self, end: Endpoint) -> list:
        """The calls waiting at the peer of U's ``end``, taken from it."""
        got = [v for m, n in self.inc[end.dual].items() for v in [P.Call.from_bytes(m)] * n if type(v) is P.Call]
        self.inc[end.dual] = Payload()
        return got

    def answer(self, end: Endpoint, out: dict) -> int:
        calls = self.calls(end)
        for q in calls:
            self.put(end.dual, P.Reply(q.key, q.req, out))
        return len(calls)

    def finish(self, files: dict | None = None, said: dict | None = None) -> None:
        """Everything outstanding answered, until nothing is."""
        for _ in range(150):
            self.settle()
            if not self.answer(self.files, files or P.ok({"size": 1})) + self.answer(self.agent, said or P.ok({"text": "done"})):
                return
        raise AssertionError("never finished")

    def violations(self, settled: int = checks.SETTLED_PROMPTS) -> list[str]:
        """The peers here are no programs: what their own commits break is not judged."""
        may = lambda u, q: q in ALLOWED.get(u, ())  # noqa: E731
        return checks.interaction(self.history, self.records, settled) + checks.ingress(self.history, may) \
            + [p for p in checked(self.history, self.records, may)[0] if "] J≤" in p and p.split()[2] in ("U:", "UI:")]

    def told(self, seq: int) -> dict:
        """What GET says of a request of its lane: its status, or that it was refused."""
        lane = next(ln for ln in self.u.lanes.values() if ln.start <= seq < ln.to)
        return self.seen(seq) if str(seq) in self.u.requests else \
            {"status": "refused"} if L.marked(lane, seq) else {"status": "unknown"}


@pytest.fixture(autouse=True)
def worker(tmp_path):
    (tmp_path / "key").write_text("k")
    runtime.configure({"assertion_key_file": str(tmp_path / "key"), "policy": {"allow": ALLOWED}})
    yield
    runtime.configure({})


def full() -> Full:
    w = Full()
    w.submit(req("reserve", lane=LANE, at=0))
    w.settle("U")
    w.submit(req("reserve", lane=CTRL, at=1024, kind="control"))
    w.settle("U")
    return w


BIG = "x" * (760 << 10)


def files_in_a_row(w: Full) -> None:
    for n in range(12):
        w.send("file", action="write", path=f"/f{n}", text=BIG)
        w.finish()


def files_at_once(w: Full) -> None:
    for n in range(12):
        w.send("file", action="write", path=f"/f{n}", text=BIG)
    w.settle()


def reads_at_once(w: Full) -> None:
    for n in range(12):
        w.send("file", action="read", path=f"/f{n}")
    w.finish(files=P.ok({"text": "y" * (1 << 20), "size": 1 << 20}))


def reads_that_never_return(w: Full) -> None:
    for n in range(12):
        w.send("file", action="read", path=f"/f{n}")
    w.settle()


def messages(w: Full) -> None:
    for _ in range(40):
        w.send("message", conversation="c1", text="m" * (200 << 10))
    w.settle()


def answers(w: Full) -> None:
    for _ in range(40):
        w.send("message", conversation="c1", text="hi")
    w.finish(said=P.ok({"text": "z" * (100 << 10)}))


def answers_beyond_their_room(w: Full) -> None:
    for n in range(8):
        w.send("message", conversation="c1", text="hi")
        w.send("file", action="write", path=f"/f{n}", text="a")
    w.finish(files=P.ok({"text": "y" * (200 << 10)}), said=P.ok({"text": "z" * (200 << 10)}))
    # carried out, and too large to keep: U says so itself, as ``ok`` (session.md §5)
    assert all(r.own and set(r.out["ok"]) == {"result_too_large"} for r in w.u.requests.values()), [r.out for r in w.u.requests.values()]


def many_small(w: Full) -> None:
    for n in range(150):
        w.send("file", action="stat", path=f"/f{n}" + "p" * 9000)
    w.settle(limit=1000)


def questions(w: Full) -> None:
    """In a session of less than half the default room, so that the session is full of them before the
    service is, which keeps room for an answer to each it has asked."""
    w.u.limits = {"bytes": 1_200_000}      # as if it had been made so (session.md §9: committed at creation)
    for _ in range(120):
        w.ask("q" * (30 << 10))
    w.settle(limit=1000)


def too_large(w: Full) -> None:
    for _ in range(4):
        w.send("message", conversation="c1", text="m" * (900 << 10))
        w.send("file", action="write", path="/f", text="m" * (1300 << 10))
    w.settle()


WAYS = [files_in_a_row, files_at_once, reads_at_once, reads_that_never_return, messages, answers,
        answers_beyond_their_room, many_small, questions, too_large]


@pytest.mark.bounds
@pytest.mark.parametrize("way", WAYS, ids=lambda f: f.__name__)
def test_a_full_session_still_responds_stops_releases_and_ends(way):
    w = full()
    w.ask("ok?")
    w.settle()
    asked = prompt_id(w.prompt().iota)
    way(w)
    work = range(w.next[LANE])
    assert all(w.told(s)["status"] in ("accepted", "dispatched", "done", "refused") for s in work), "nothing silent"

    r = w.send("respond", CTRL, prompt=asked, answer="yes")
    stop = w.send("stop", CTRL, conversation="c1")
    w.settle(limit=1000)
    assert w.told(r)["status"] == "done" and P.outcome(w.told(r)["result"]) == "ok", w.told(r)
    assert w.told(stop)["status"] in ("dispatched", "done")
    w.finish()
    assert all(x.status is Stage.DONE for x in w.u.requests.values())

    w.submit(req("release", lane=LANE, below=w.next[LANE]))
    w.settle(limit=1000)
    assert w.u.lanes[LANE].low == w.next[LANE]
    again = w.send("file", action="write", path="/again", text=BIG)  # usable again
    w.finish()
    if way is questions:  # the questions not answered yet hold the room
        assert w.told(again)["status"] == "refused"
    else:
        assert w.told(again)["result"] == P.ok({"size": 1}), w.told(again)

    end = w.send("end", CTRL)
    w.finish()
    assert w.told(end)["status"] == "done"
    assert w.violations() == []


def test_a_refusal_for_room_is_told_and_the_same_number_is_taken_later():
    w = full()
    seqs = [w.send("file", action="write", path=f"/f{n}", text=BIG) for n in range(6)]
    w.settle()
    refused = [s for s in seqs if w.told(s)["status"] == "refused"]
    assert refused and refused[0] > 0
    w.finish()
    w.submit(req("file", lane=LANE, seq=refused[0], action="write", path="/late", text=BIG))
    w.finish()
    assert w.told(refused[0])["status"] == "done" and w.told(refused[-1])["status"] == "refused"
    assert w.violations() == []


@pytest.mark.bounds
def test_questions_that_the_service_has_no_room_for_wait_and_are_shown_later():
    """The service asks only what it has room for with its answer; the others stay unread with it, and
    are shown as the earlier ones are answered, each with a long answer. None is lost. With an Engine
    limit of 2 MiB: every bound follows it."""
    runtime.configure({**runtime.config(), "max_request_bytes": 2 << 20})
    w = full()
    first = w.next_key
    for _ in range(200):
        w.ask("q" * (bounds.prompt() - bounds.SMALL))
    w.settle(limit=1000)
    assert 30 <= len(w.u.prompts) < 200, len(w.u.prompts)
    assert bounds.held(w.view("UI")) + sum(k.st is St.INTENT for k in w.ui.record) * bounds.prompt() <= bounds.state()
    answered = 0
    while pending := [p for p in w.u.prompts if p.status == "pending"]:
        for p in pending:
            n = w.send("respond", CTRL, prompt=prompt_id(p.iota), answer="a" * (bounds.prompt() // 2 - bounds.SMALL))
            w.settle(limit=1000)
            assert P.outcome(w.told(n)["result"]) == "ok", w.told(n)
            assert bounds.held(w.view("UI")) <= bounds.state()
            w.history, w.records = w.history[-1:], []  # not judged here, and large
            answered += 1
        w.put(w.asker, P.Release(first + answered))  # the asker has read them
        w.submit(req("release", lane=CTRL, below=w.next[CTRL]))
        w.settle(limit=1000)
    assert answered == 200 and w.largest <= 2 << 20


def test_a_file_is_held_once_and_not_after_it_is_dispatched():
    w = full()
    s = w.send("file", action="write", path="/f", text=BIG)
    w.settle()
    assert w.u.requests[str(s)].file["text"]["chars"] == len(BIG)
    assert bounds.held(w.view("U")) < len(BIG) + (64 << 10)  # in the outstanding call only
    w.finish()
    assert bounds.held(w.view("U")) < 64 << 10
    w.submit(req("file", lane=LANE, seq=s, action="write", path="/f", text=BIG))  # a retry changes nothing
    w.submit(req("file", lane=LANE, seq=s, action="write", path="/f", text=BIG[1:]))  # another request: a conflict
    w.settle()
    assert w.u.conflicts == [str(s)] and w.violations() == []
