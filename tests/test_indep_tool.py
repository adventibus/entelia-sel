"""The notes Tool's own tests (quick tier): its states, commit boundaries and faults, in the SDK's in-process
system. Contract tests from outside are in tests/contract/test_contract_tool.py."""

from __future__ import annotations

import json
import sqlite3
import time

import pytest

from entelia import codec
from entelia.testing.system import System, crash_everywhere

from indep_tool import Notes, NotesState
from indep_tool.store import WorkerLost


class Raw:
    def __init__(self, v):
        self.v = v

    @classmethod
    def from_bytes(cls, m):
        return cls(codec.decode(m))


class Bench:
    def __init__(self, store, **init):
        self.sys = System([Notes])
        self.use, tool_use = self.sys.channel()
        self.manage, tool_manage = self.sys.channel()
        self.sys.add("notes", Notes, NotesState(store=str(store), manage=tool_manage, **init), [tool_use, tool_manage])
        self.out = self.sys.outside("caller", [self.use, self.manage])
        self.inbox: list = []
        self.store = store

    def run(self):
        self.sys.run()
        for p in sorted(self.out.endpoints, key=lambda e: e.sort_key()):
            self.inbox += [(p, x.v) for x in self.out.read(Raw, p)]

    def call(self, key, req, end=None):
        self.out.send(end or self.use, codec.encode({"p": "call", "key": key, "req": req}))

    def replies(self, key, end=None):
        return [m["out"] for p, m in self.inbox if p == (end or self.use) and m.get("p") == "reply" and m["key"] == key]

    def ask(self, key, req, end=None):
        self.call(key, req, end)
        self.run()
        got = self.replies(key, end)
        assert len(got) == 1, got
        return got[0]


def faults(store, *items):
    (store / "faults.json").write_text(json.dumps(list(items)))


def test_put_get_list_delete(tmp_path):
    b = Bench(tmp_path)
    assert b.ask(1, {"op": "put", "name": "a", "value": "x"})["ok"]["name"] == "a"
    assert b.ask(2, {"op": "get", "name": "a"})["ok"]["value"] == "x"
    assert b.ask(3, {"op": "get", "name": "b"}) == {"refused": "not_found"}
    b.ask(4, {"op": "put", "name": "b", "value": "y"})
    page = b.ask(5, {"op": "list", "limit": 1})["ok"]
    assert [n["name"] for n in page["notes"]] == ["a"] and page["next"] == "a"
    assert [n["name"] for n in b.ask(6, {"op": "list", "cursor": page["next"]})["ok"]["notes"]] == ["b"]
    assert b.ask(7, {"op": "delete", "name": "a"})["ok"]["deleted"] is True
    assert b.ask(8, {"op": "describe"})["ok"]["effects"]["class"] == "nonrepeatable"


def test_every_commit_is_re_enterable(tmp_path):
    """A Worker lost after any commit: each call answered once, its effect made once."""
    n = [0]

    def build():
        n[0] += 1
        d = tmp_path / f"s{n[0]}"
        b = Bench(d)
        b.call(1, {"op": "put", "name": "a", "value": "1"})
        b.call(2, {"op": "put", "name": "b", "value": "2"})
        b.call(3, {"op": "delete", "name": "c"})       # calls read together have no order (README §1)
        built.append(b)
        return b.sys

    built: list[Bench] = []

    def holds(s):
        b = built[-1]
        b.run()
        assert [len(b.replies(k)) for k in (1, 2, 3)] == [1, 1, 1]
        assert all("ok" in b.replies(k)[0] for k in (1, 2, 3)), b.inbox
        db = sqlite3.connect(b.store / "notes.sqlite")             # read outside: holds adds no commit
        assert sorted(db.execute("select name, version from notes").fetchall()) in ([("a", 1), ("b", 2)],
                                                                                  [("a", 2), ("b", 1)])

    assert crash_everywhere(build, lambda s: s.run(), holds) > 3


def test_lost_worker_after_the_store_is_uncertain_and_never_sent_again(tmp_path):
    b = Bench(tmp_path, effect_deadline_ms=200)
    faults(tmp_path, {"op": "put", "when": "lost"})
    b.call(1, {"op": "put", "name": "a", "value": "x"})
    with pytest.raises(WorkerLost):
        b.run()
    b.run()                                                   # another Worker goes on from the committed intent
    out = b.replies(1)
    assert len(out) == 1 and "uncertain" in out[0]
    cid = out[0]["uncertain"]["call_id"]
    assert b.ask(2, {"op": "unsettled"})["ok"]["calls"][0]["call_id"] == cid
    assert b.ask(3, {"op": "reconcile", "call_id": cid}) == {"ok": {"disposition": "happened"}}
    assert b.ask(4, {"op": "unsettled"})["ok"]["calls"] == []
    b.call(1, {"op": "put", "name": "a", "value": "x"})        # asked again under its key
    b.run()
    assert b.replies(1)[-1] == {"ok": {"resolved": "happened"}}


def test_answer_lost_before_the_store_reconciles_not_happened_after_the_deadline(tmp_path):
    b = Bench(tmp_path, effect_deadline_ms=200)
    faults(tmp_path, {"op": "put", "when": "before"})
    cid = b.ask(1, {"op": "put", "name": "a", "value": "x"})["uncertain"]["call_id"]
    assert b.ask(2, {"op": "reconcile", "call_id": cid}) == {"ok": {"disposition": "unknown"}}
    time.sleep(0.3)
    assert b.ask(3, {"op": "reconcile", "call_id": cid}) == {"ok": {"disposition": "not_happened"}}
    assert b.ask(4, {"op": "get", "name": "a"}) == {"refused": "not_found"}


def test_stop_waits_for_unsettled_calls_then_gives_every_end_back(tmp_path):
    b = Bench(tmp_path)
    faults(tmp_path, {"op": "delete", "when": "after"})
    cid = b.ask(1, {"op": "delete", "name": "a"})["uncertain"]["call_id"]
    b.out.send(b.manage, codec.encode({"p": "stop"}))
    b.run()
    assert b.ask(2, {"op": "put", "name": "a", "value": "x"}) == {"refused": "ending"}
    assert "notes" in b.sys.executors                         # an unsettled call keeps it
    r = {"resolution_id": "r1", "call_id": cid, "disposition": "happened", "by": "me", "at": 1,
         "basis": "statement", "retry": "none"}
    assert b.ask(3, {"op": "record_resolution", "call_id": cid, "resolution": r}) == {"ok": {"recorded": "r1"}}
    b.run()
    assert "notes" not in b.sys.executors
