"""SEL's Workspace against workspace.md Part II, in one process without a server, on the filesystem backend: one test
per handler row (H1–H16), the state functions ``serving``, ``closing``, ``handing`` and ``ended`` with a Worker lost
after their commits, conditional changes, the reads (lines, pages, glob, search), the management end, the upload sweep
as a guarded step, attachments and their credential references, lifetime and bounds."""

from __future__ import annotations

import base64
import hashlib
import itertools
import os
import time
from pathlib import Path

import pytest
from entelia.testing.system import Crash, crash_everywhere
from entelia_std import bounds, effects, effects_admin, runtime, timing
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from entelia_workspace import ISSUE, SWEEP, UPLOAD, EffectClass, Limits, Scope, Workspace, WorkspaceState, attachment, parts, targets
from entelia_std.tool import SERVE
from entelia_workspace.backend import Conflict, Done
from entelia_workspace.storage import LocalStorage

from inprocess import Bench, judged, steps

A = "/u/a"
N = itertools.count()


@pytest.fixture
def users(tmp_path, effect_ledger):
    """A stamped filesystem resource ``users`` this Worker binds, and an effect ledger."""
    d = tmp_path / "users"
    d.mkdir()
    cfg = {"storage": {"users": str(d)}}
    store = LocalStorage(cfg)
    targets.stamp(store, "users")
    runtime.configure({**runtime.config(), **cfg})
    yield store
    runtime.configure({k: v for k, v in runtime.config().items() if k != "storage"})


def bench(effect_class="nonrepeatable", conditional=False, mode="rw", prefix=A, **kw) -> Bench:
    """Caller ``a`` holds a scoped end; ``m`` the management end; ``b`` an end with no scope."""
    def make(own):
        return WorkspaceState(resource="users", effect_class=EffectClass(effect_class), conditional=conditional,
                              scopes=[Scope(own.a, prefix, mode)], manage=own.m, **kw)
    return Bench(Workspace, make, callers="abm")


def one(b: Bench, who, key, req) -> dict:
    return b.ask(who, (key, req))[key]


def ok(out: dict) -> dict:
    assert P.outcome(out) == "ok", out
    return out["ok"]


def why(out: dict):
    r = out.get("refused")
    return r.get("why") if isinstance(r, dict) else r


def cid_of(b: Bench, key, who="a") -> str:
    end = b.own[who] if isinstance(who, str) else who
    return next(k.call_id for k in b.state.record if k.job.key == key and k.job.via == end)


def uncertain_write(b: Bench, key: int, monkeypatch, who="a", path=None) -> str:
    """A plain write the storage took and gave no usable answer to."""
    from entelia_workspace.backend import Unknown
    with monkeypatch.context() as m:
        m.setattr(LocalStorage, "write", lambda *a: (_ for _ in ()).throw(Unknown("sent, no answer")))
        m.setattr(runtime, "FAILURES", 1)
        out = one(b, who, key, {"op": "write", "path": path or f"{A}/u{key}.txt", "text": str(key)})
    assert P.outcome(out) == "uncertain" and P.uncertain_call(out), out
    return P.uncertain_call(out)


def check(call: str, disposition: str = "not_happened", **more) -> dict:
    return {"op": "check_effect", "call_id": call, "disposition": disposition, **more}


def decision(call: str, disposition: str = "happened", id_: str = "r1") -> dict:
    return {"op": "record_resolution", "call_id": call, "resolution": {"resolution_id": id_, "disposition": disposition, "by": "alice"}}


# ---- H1–H16: one row each ------------------------------------------------------------------------------------


def test_h1_scope_mode_and_form_are_checked_before_anything_is_recorded(users):
    b = bench(mode="r")
    got = b.ask("a", (1, {"op": "read", "path": "/u/b/x"}), (2, {"op": "write", "path": f"{A}/x", "text": "t"}),
                (3, {"op": "read", "path": 7}), (4, {"op": "read", "path": "/.entelia-resource"}),
                (5, {"op": "read", "path": f"{A}/x", "line": 0, "lines": 1}), (6, {"op": "move", "from": f"{A}/x", "to": "/u/b/y"}),
                (7, {"op": "list", "path": "relative"}), (8, {"op": "write_status", "path": f"{A}/x", "upload": "u", "size": 1,
                                                          "sha256": "0" * 64}))
    assert got[1] == {"refused": {"why": "out_of_scope", "prefix": A}} and got[2] == P.refused("read_only")
    assert got[3] == {"refused": {"why": "bad_request", "field": "path"}} and why(got[4]) == "out_of_scope"
    assert got[5] == {"refused": {"why": "bad_request", "field": "line"}} and why(got[6]) == "out_of_scope"   # scope before mode
    assert why(got[7]) == "out_of_scope" and P.outcome(got[8]) == "ok"     # ``write_status`` is a read
    assert [k.job.key for k in b.state.record] == [8] and users.list("users", "/", "/u") == []


def test_h2_h3_the_management_end_and_an_end_with_no_scope(users):
    b = bench()
    assert ok(one(b, "m", 1, {"op": "holders"})) == {"scopes": [{"prefix": A, "mode": "rw", "count": 1}]}
    assert one(b, "m", 2, {"op": "read", "path": f"{A}/x"}) == P.refused("not_permitted")
    assert one(b, "m", 3, {"op": "unsettled"}) == P.refused("not_permitted")       # only after a close with ``more``
    assert one(b, "a", 1, {"op": "holders"}) == P.refused("not_permitted")
    assert one(b, "a", 2, {"op": "cancel_upload", "id": "0" * 24 + "/" + "0" * 32}) == P.refused("not_permitted")
    got = b.ask("b", (1, {"op": "read", "path": f"{A}/x"}), (2, {"op": "describe"}), (3, {"op": "holders"}),
                (4, {"op": "cancel_upload", "id": "0" * 24 + "/" + "0" * 32}), (5, check("x")))
    assert set(map(why, got.values())) == {"no_scope"}


def test_h4_a_resolver_may_only_settle_its_calls(users, monkeypatch):
    b = bench()
    first, second = uncertain_write(b, 1, monkeypatch), uncertain_write(b, 2, monkeypatch)
    r = P.ep(P.ok_end(one(b, "a", 3, {"op": "resolver", "calls": [first], "rights": ["check"]})))
    got = b.ask(r, (1, {"op": "read", "path": f"{A}/x"}), (2, check(second)), (3, decision(first)), (4, check(first, "happened")))
    assert got[1] == got[3] == P.refused("not_permitted") and got[2] == P.refused("unknown_call")
    assert ok(got[4])["basis"] == "statement"


def test_h5_to_h8_malformed_unknown_too_large_and_released(users):
    users.mkdir("users", "/", A)
    b = bench()
    b.send("a", P.Call("", {"op": "read"}))
    b.s.run()
    assert b.state.strays == 1
    got = b.ask("a", (1, {"op": "frobnicate"}), (2, {"op": "write", "path": f"{A}/x", "text": "x" * (bounds.message() + 1)}),
                (3, {"op": "stat", "path": A}))
    assert got[1] == P.refused("unknown_op") and got[2] == P.refused("too_large") and ok(got[3]) == {"kind": "dir"}
    b.send("a", P.Release(4))
    b.s.run()
    assert one(b, "a", 3, {"op": "stat", "path": A}) == P.refused("released") and b.state.record == []


def test_h9_a_repeat_is_answered_from_the_record_and_another_request_is_a_conflict(users):
    b = bench()
    first = one(b, "a", 1, {"op": "write", "path": f"{A}/x", "text": "1"})
    users.write("users", A, f"{A}/x", "changed by someone")
    assert one(b, "a", 1, {"op": "write", "path": f"{A}/x", "text": "1"}) == first
    assert users.read("users", A, f"{A}/x") == "changed by someone"            # not written again
    assert one(b, "a", 1, {"op": "write", "path": f"{A}/x", "text": "2"}) == P.refused("conflict")


def test_h10_a_call_with_no_room_waits_and_is_taken_once_room_is_made(users):
    users.mkdir("users", "/", A)
    b = bench()
    got = b.ask("a", *((k, {"op": "stat", "path": A}) for k in range(40)))
    assert got == {k: P.ok({"kind": "dir"}) for k in range(40)}
    from entelia_conformance import checks
    assert max(len(checks.Snapshot(h).states["it"][1].get("work", [])) for h in b.s.history) <= 32


def test_h12_h14_h15_h16_releases_replies_notices_and_bytes_are_read(users):
    from entelia.wire import Payload
    b = bench()
    b.ask("a", (1, {"op": "stat", "path": A}), (2, {"op": "stat", "path": A}))
    b.send("a", P.Release(-1), P.Reply(9, {"op": "x"}, P.ok()), P.Stop(), P.Withdraw(key=1))
    b.s.incoming[b.own["a"]] += Payload({b"\xa1\x61\x70\x63no!": 1})
    b.s.run()
    assert b.state.strays == 5 and b.me.read(P.Reply) == []
    b.send("a", P.Release(3))
    b.give_back("a")
    assert b.own["a"] not in b.s.incoming and b.state.scopes == [] and b.state.record == [] and b.state.low == {}


# ---- the file operations ----------------------------------------------------------------------------------------


def test_write_read_stat_delete_and_versions(users):
    b = bench()
    wrote = ok(one(b, "a", 1, {"op": "write", "path": f"{A}/d/x.txt", "text": "hello"}))
    read = ok(one(b, "a", 2, {"op": "read", "path": f"{A}/d/x.txt"}))
    assert read == {"text": "hello", "version": wrote["version"]}
    assert ok(one(b, "a", 3, {"op": "stat", "path": f"{A}/d/x.txt"}))["version"] == wrote["version"]
    assert ok(one(b, "a", 4, {"op": "write", "path": f"{A}/d/y", "encoding": "base64", "data": base64.b64encode(b"\xff").decode()}))
    assert one(b, "a", 5, {"op": "read", "path": f"{A}/d/y"}) == P.refused("not_text")
    assert ok(one(b, "a", 6, {"op": "read", "path": f"{A}/d/y", "encoding": "base64"}))["data"] == "/w=="
    assert one(b, "a", 7, {"op": "write", "path": f"{A}/d/x.txt", "text": "other", "exclusive": True}) == P.refused("exists")
    assert ok(one(b, "a", 8, {"op": "write", "path": f"{A}/d/x.txt", "text": "hello", "exclusive": True})) == {}
    assert ok(one(b, "a", 9, {"op": "delete", "path": f"{A}/d/x.txt"})) == {"deleted": True}
    assert ok(one(b, "a", 10, {"op": "delete", "path": f"{A}/d/x.txt"})) == {"deleted": False}
    assert one(b, "a", 11, {"op": "read", "path": f"{A}/d/x.txt"}) == P.refused("not_found")
    judged(b.s)


def test_reads_by_lines(users):
    b = bench()
    users.write("users", A, f"{A}/l.txt", "".join(f"line {n}\n" for n in range(1, 11)))
    got = ok(one(b, "a", 1, {"op": "read", "path": f"{A}/l.txt", "line": 3, "lines": 2}))
    assert got["text"] == "line 3\nline 4\n" and got["next_line"] == 5 and got["version"]
    assert ok(one(b, "a", 2, {"op": "read", "path": f"{A}/l.txt", "line": 9, "lines": 5}))["next_line"] is None
    assert ok(one(b, "a", 3, {"op": "read", "path": f"{A}/l.txt", "line": 50, "lines": 1})) == \
        {"text": "", "version": got["version"], "next_line": None}
    assert why(one(b, "a", 4, {"op": "read", "path": f"{A}/l.txt", "line": 1, "lines": 1, "offset": 0})) == "bad_request"


def test_a_list_is_cut_into_pages_and_hidden_names_are_never_shown(users):
    b = bench(limits=Limits(list_page=3))
    for n in "edcba":
        users.write("users", A, f"{A}/{n}", n)
    users.write("users", "/", "/.entelia/uploads/x", "staged")
    first = ok(one(b, "a", 1, {"op": "list", "path": A}))
    assert first["names"] == ["a", "b", "c"] and "next" in first
    second = ok(one(b, "a", 2, {"op": "list", "path": A, "cursor": first["next"]}))
    assert second == {"names": ["d", "e"]}
    assert ok(one(b, "a", 3, {"op": "list", "path": A, "limit": 1, "cursor": first["next"]}))["names"] == ["d"]
    assert why(one(b, "a", 4, {"op": "list", "path": A, "limit": 4})) == "bad_request"   # above list_page
    assert why(one(b, "a", 5, {"op": "list", "path": A, "cursor": "nonsense"})) == "bad_request"
    root = bench(prefix="/")
    assert why(one(root, "a", 1, {"op": "list", "path": "/.entelia"})) == "out_of_scope"   # §9: all of /.entelia hidden
    assert ".entelia" not in ok(one(root, "a", 2, {"op": "list", "path": "/"}))["names"]


def test_glob_finds_paths_in_path_order_within_the_scope(users):
    b = bench(limits=Limits(glob_limit=2))
    for p in ("x.py", "src/a.py", "src/b.txt", "src/deep/c.py", "src/.entelia/k.py"):
        users.write("users", A, f"{A}/{p}", "pass\n")
    users.write("users", "/u/b", "/u/b/z.py", "outside")
    first = ok(one(b, "a", 1, {"op": "glob", "pattern": "**/*.py"}))
    assert first["paths"] == [f"{A}/src/.entelia/k.py", f"{A}/src/a.py"] and "next" in first
    rest = ok(one(b, "a", 2, {"op": "glob", "pattern": "**/*.py", "cursor": first["next"]}))
    assert rest["paths"] == [f"{A}/src/deep/c.py", f"{A}/x.py"]
    assert ok(one(b, "a", 3, {"op": "glob", "pattern": "*.txt", "path": f"{A}/src"})) == {"paths": [f"{A}/src/b.txt"]}
    assert ok(one(b, "a", 4, {"op": "glob", "pattern": "s?c/[ab].*"}))["paths"] == [f"{A}/src/a.py", f"{A}/src/b.txt"]
    for bad in ("../b/*", "/abs", "", "a//b"):
        assert why(one(b, "a", 10 + len(bad), {"op": "glob", "pattern": bad})) == "bad_request", bad
    assert why(one(b, "a", 20, {"op": "glob", "pattern": "*", "path": "/u/b"})) == "out_of_scope"


def test_search_pages_by_matches_and_names_files_it_skipped(users):
    b = bench(limits=Limits(search_limit=2, read_bytes=100))
    users.write("users", A, f"{A}/a.txt", "needle one\nhay\nNeedle two\nneedle three\n")
    users.write("users", A, f"{A}/b.bin", b"\xff\xfeneedle")
    users.write("users", A, f"{A}/c.txt", "needle " * 40)
    users.write("users", A, f"{A}/d.md", "a needle\n")
    first = ok(one(b, "a", 1, {"op": "search", "query": "needle"}))
    assert first["matches"] == [{"path": f"{A}/a.txt", "line": 1, "text": "needle one"},
                                {"path": f"{A}/a.txt", "line": 4, "text": "needle three"}] and "next" in first
    rest = ok(one(b, "a", 2, {"op": "search", "query": "needle", "cursor": first["next"]}))
    assert rest["matches"] == [{"path": f"{A}/d.md", "line": 1, "text": "a needle"}] and "next" not in rest
    assert rest["skipped"] == [{"path": f"{A}/b.bin", "why": "not_text"}, {"path": f"{A}/c.txt", "why": "too_large"}]
    folded = ok(one(b, "a", 3, {"op": "search", "query": "NEEDLE T", "case": False, "glob": "*.txt"}))
    assert [m["line"] for m in folded["matches"]] == [3, 4]
    assert [m["line"] for m in ok(one(b, "a", 4, {"op": "search", "query": "^needle (one|two)$", "regex": True}))["matches"]] == [1]
    assert why(one(b, "a", 5, {"op": "search", "query": "(", "regex": True})) == "bad_request"


def test_narrow_derive_and_a_scope_that_goes_with_its_channel(users):
    b = bench()
    sub = P.ep(P.ok_end(one(b, "a", 1, {"op": "narrow", "prefix": f"{A}/sub", "mode": "r"})))
    assert one(b, "a", 2, {"op": "narrow", "prefix": "/u"}) == P.refused("beyond_scope")
    assert one(b, sub, 1, {"op": "narrow", "prefix": f"{A}/sub", "mode": "rw"}) == P.refused("beyond_scope")
    assert one(b, sub, 2, {"op": "write", "path": f"{A}/sub/x", "text": "t"}) == P.refused("read_only")
    same = P.ep(P.ok_end(one(b, "a", 3, {"op": "derive"})))
    assert ok(one(b, same, 1, {"op": "describe"}))["scope"] == {"prefix": A, "mode": "rw"}
    assert sorted((s.prefix, s.mode) for s in b.state.scopes) == [(A, "rw"), (A, "rw"), (f"{A}/sub", "r")]
    b.give_back(sub)
    b.give_back(same)
    assert [(s.prefix, s.mode) for s in b.state.scopes] == [(A, "rw")]
    judged(b.s)


def test_describe_says_the_class_the_abilities_the_limits_and_what_the_end_may_use(users):
    b = bench(conditional=True)
    d = ok(one(b, "a", 1, {"op": "describe"}))
    assert d["scope"] == {"prefix": A, "mode": "rw"} and d["effects"]["class"] == "nonrepeatable"
    assert d["effects"]["fences"] == [] and d["effects"]["reconcile"] is True and d["effects"]["unresolved_limit"] == 64
    assert {"read", "stat", "list", "glob", "search", "mkdir"} <= set(d["effects"]["repeat_safe"])
    assert not {"write", "delete", "edit", "move"} & set(d["effects"]["repeat_safe"])
    assert d["effects"]["supersedable"] == ["delete", "mkdir", "write"] and "read" in d["effects"]["effect_free"]
    assert d["abilities"]["versions_return"] is True and d["abilities"]["conditional"] and d["abilities"]["move"] == "atomic"
    assert d["abilities"]["attachment"] == {"kinds": ["filesystem/v1"], "connections": ["copy", "direct"]}
    assert d["limits"]["list_page"] == 1000 and all(d["ops"][op]["revision"].startswith("sha256:") for op in ("read", "edit"))
    tools = {t["operation"]: t for t in d["offer"]["tools"]}
    assert set(tools) == {"read", "list", "glob", "search", "write", "edit", "delete"}
    assert tools["write"]["files"] == "changes" and tools["read"]["files"] == "none" and tools["read"]["paths"] == ["path"]
    assert tools["edit"]["revision"] == d["ops"]["edit"]["revision"]
    r = bench(mode="r")
    assert {t["operation"] for t in ok(one(r, "a", 1, {"op": "describe"}))["offer"]["tools"]} == {"read", "list", "glob", "search"}
    assert ok(one(bench(effect_class="idempotent"), "a", 1, {"op": "describe"}))["effects"]["class"] == "idempotent"


# ---- conditional changes (§6.3) --------------------------------------------------------------------------------


def test_conditional_writes_and_deletes(users):
    b = bench(conditional=True)
    made = ok(one(b, "a", 1, {"op": "write", "path": f"{A}/c", "text": "1", "expected_version": None}))
    assert one(b, "a", 2, {"op": "write", "path": f"{A}/c", "text": "x", "expected_version": None}) == \
        {"refused": {"why": "version_conflict", "version": made["version"]}}
    again = ok(one(b, "a", 3, {"op": "write", "path": f"{A}/c", "text": "2", "expected_version": made["version"]}))
    assert again["version"] != made["version"] and users.read("users", A, f"{A}/c") == "2"
    assert why(one(b, "a", 4, {"op": "delete", "path": f"{A}/c", "expected_version": made["version"]})) == "version_conflict"
    assert ok(one(b, "a", 5, {"op": "delete", "path": f"{A}/c", "expected_version": again["version"]})) == {"deleted": True}
    assert users.tag_of("users", A, f"{A}/c") is None
    plain = bench()
    assert one(plain, "a", 1, {"op": "write", "path": f"{A}/c", "text": "1", "expected_version": None}) == P.refused("unsupported")
    assert one(plain, "a", 2, {"op": "edit", "path": f"{A}/c", "expected_version": "v", "edits": [{"old": "a", "new": "b"}]}) \
        == P.refused("unsupported")
    assert plain.state.record == [] and users.stat("users", A, f"{A}/c") is None    # refused before any intent
    judged(b.s)


def test_an_edit_applies_exact_unique_replacements_to_the_version_it_names(users):
    b = bench(conditional=True)
    v = ok(one(b, "a", 1, {"op": "write", "path": f"{A}/n.md", "text": "status: draft\nowner: a\nnote: a\n"}))["version"]
    edit = lambda k, edits, version=None: one(b, "a", k, {"op": "edit", "path": f"{A}/n.md", "expected_version": version or v,  # noqa: E731
                                                          "edits": edits})
    assert edit(2, [{"old": "missing", "new": "x"}]) == {"refused": {"why": "no_match", "index": 0}}
    assert edit(3, [{"old": "owner", "new": "o"}, {"old": ": a\n", "new": "x"}]) == {"refused": {"why": "ambiguous", "index": 1, "count": 2}}
    assert edit(4, [{"old": "status: d", "new": "x"}, {"old": "draft", "new": "y"}]) == {"refused": {"why": "overlap", "a": 0, "b": 1}}
    assert edit(5, [{"old": "x", "new": "y"}], version="other") == {"refused": {"why": "version_conflict", "version": v}}
    done = ok(edit(6, [{"old": "status: draft", "new": "status: final"}, {"old": "owner: a", "new": "owner: b"}]))
    assert users.read("users", A, f"{A}/n.md") == "status: final\nowner: b\nnote: a\n" and done["version"] != v
    assert users.tag_of("users", A, f"{A}/n.md") == cid_of(b, 6)           # the proof of this request
    assert why(edit(7, [{"old": "note", "new": "n"}])) == "version_conflict"


def test_two_conditional_writers_of_one_file_at_most_one_wins(users):
    b = bench(conditional=True)
    v = ok(one(b, "a", 1, {"op": "write", "path": f"{A}/f", "text": "0"}))["version"]
    got = b.ask("a", (2, {"op": "write", "path": f"{A}/f", "text": "A", "expected_version": v}),
                (3, {"op": "edit", "path": f"{A}/f", "expected_version": v, "edits": [{"old": "0", "new": "B"}]}))
    assert sorted(P.outcome(o) for o in got.values()) == ["ok", "refused"]
    assert [why(o) for o in got.values() if "refused" in o] == ["version_conflict"]


def test_move_and_mkdir(users):
    b = bench(conditional=True)
    v = ok(one(b, "a", 1, {"op": "write", "path": f"{A}/m1", "text": "m"}))["version"]
    users.write("users", A, f"{A}/m2", "taken")
    assert one(b, "a", 2, {"op": "move", "from": f"{A}/m1", "to": f"{A}/m2"}) == P.refused("exists")
    assert why(one(b, "a", 3, {"op": "move", "from": f"{A}/m1", "to": f"{A}/d/m3", "expected_version": "nope"})) == "version_conflict"
    assert "version" in ok(one(b, "a", 4, {"op": "move", "from": f"{A}/m1", "to": f"{A}/d/m3", "expected_version": v}))
    assert users.read("users", A, f"{A}/d/m3") == "m" and users.stat("users", A, f"{A}/m1") is None
    assert one(b, "a", 5, {"op": "move", "from": f"{A}/m1", "to": f"{A}/m4"}) == P.refused("not_found")
    taken = users.stat("users", A, f"{A}/m2")["version"]
    assert ok(one(b, "a", 6, {"op": "move", "from": f"{A}/d/m3", "to": f"{A}/m2", "to_version": taken}))
    assert why(one(b, "a", 7, {"op": "move", "from": f"{A}/m2", "to": "/u/b/x"})) == "out_of_scope"
    assert ok(one(b, "a", 8, {"op": "mkdir", "path": f"{A}/e/f"})) == {"created": True}
    assert ok(one(b, "a", 9, {"op": "mkdir", "path": f"{A}/e/f"})) == {"created": False}
    assert one(b, "a", 10, {"op": "mkdir", "path": f"{A}/m2/g"}) == P.refused("not_a_directory")


def test_the_lock_does_not_cover_an_outside_writer(users, tmp_path):
    """§6.3: ``ok`` promises nothing against an uncovered writer; a filesystem version can come back (versions_return)."""
    b = bench(conditional=True)
    v = ok(one(b, "a", 1, {"op": "write", "path": f"{A}/o", "text": "same"}))["version"]
    target = tmp_path / "users" / "u" / "a" / "o"
    st = os.stat(target)
    target.write_text("SAME")                       # an outside program, without the lock: same size
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
    now = users.stat("users", A, f"{A}/o")["version"]
    assert now != v                                 # ctime moved, so this time it differs: never a fence either way
    assert ok(one(b, "a", 2, {"op": "write", "path": f"{A}/o", "text": "ours", "expected_version": now}))


# ---- what a failing backend tells (README §3) ------------------------------------------------------------------


@pytest.mark.parametrize("effect_class", ["nonrepeatable", "idempotent"])
def test_no_refused_hides_a_change_that_may_have_landed(users, monkeypatch, effect_class):
    from entelia_workspace.backend import NotSent, Rejected, Unknown
    b = bench(effect_class=effect_class, conditional=effect_class == "nonrepeatable")
    calls: list = []
    users.write("users", A, f"{A}/x", "0")

    def failing(kind):
        def write(*a):
            calls.append(kind)
            raise kind("x") if kind is not Rejected else Rejected("quota")
        return write
    monkeypatch.setattr(runtime, "FAILURES", 1)
    monkeypatch.setattr(LocalStorage, "write", failing(Rejected))
    assert one(b, "a", 1, {"op": "write", "path": f"{A}/x", "text": "1"}) == P.refused("quota")
    monkeypatch.setattr(LocalStorage, "write", failing(Unknown))
    out = one(b, "a", 2, {"op": "write", "path": f"{A}/x", "text": "2"})
    assert out == P.uncertain(cid_of(b, 2))
    monkeypatch.setattr(LocalStorage, "read_version", failing(Unknown))
    assert one(b, "a", 3, {"op": "read", "path": f"{A}/x"}) == P.refused("unavailable")       # a read: nothing changed
    if effect_class == "nonrepeatable":
        monkeypatch.setattr(LocalStorage, "write", failing(NotSent))
        assert one(b, "a", 4, {"op": "write", "path": f"{A}/x", "text": "4"}) == P.refused("unavailable")
        monkeypatch.setattr(LocalStorage, "replace_if", failing(Unknown))
        out = one(b, "a", 5, {"op": "write", "path": f"{A}/x", "text": "5", "expected_version": None})
        assert out == P.uncertain(cid_of(b, 5)) and calls.count(Unknown) == 3      # never applied again


def test_an_uncertain_plain_write_is_not_superseded_or_inspected_on_the_filesystem(users, monkeypatch):
    """§6.3, §6.4: nothing is fenced on the filesystem, so a later ``ok`` settles nothing; the entry stays listed."""
    b = bench()
    cid = uncertain_write(b, 1, monkeypatch, path=f"{A}/w")
    assert ok(one(b, "a", 2, {"op": "write", "path": f"{A}/w", "text": "1"}))
    later = cid_of(b, 2)
    assert ok(one(b, "a", 3, check(cid, "superseded", by=later))) | {"at": 0} == \
        {"allowed": False, "why": "may_still_complete", "fenced": None, "at": 0}
    assert ok(one(b, "a", 4, check(cid, evidence="looked, unchanged")))["why"] == "may_still_complete"
    assert ok(one(b, "a", 5, {"op": "reconcile", "call_id": cid})) == {"disposition": "unknown"}    # a plain write has no tag
    assert [c["call_id"] for c in ok(one(b, "a", 6, {"op": "unsettled"}))["calls"]] == [cid]
    assert one(b, "a", 7, decision(cid)) == P.ok({"recorded": "r1"})
    assert ok(one(b, "a", 1, {"op": "write", "path": f"{A}/w", "text": "1"})) == {"resolved": "happened"}


def test_the_bound_of_unsettled_changes(users, monkeypatch):
    b = bench()
    calls = [uncertain_write(b, k, monkeypatch) for k in range(64)]
    got = b.ask("a", (100, {"op": "write", "path": f"{A}/n", "text": "n"}), (101, {"op": "read", "path": f"{A}/n"}),
                (102, {"op": "narrow", "prefix": A}))
    assert got[100] == P.refused("unresolved_effects") and got[101] == P.refused("not_found") and "ok" in got[102]
    assert one(b, "a", 103, decision(calls[0])) == P.ok({"recorded": "r1"})
    assert "ok" in one(b, "a", 104, {"op": "write", "path": f"{A}/n", "text": "n"})


# ---- a Worker lost after every commit ----------------------------------------------------------------------------


WROTE: list = []


def test_a_worker_lost_after_every_commit_of_serving(users, effect_ledger, monkeypatch):
    """Never invoked twice (nonrepeatable, reads included); every outcome the same or ``uncertain`` with its call's name;
    a recovered read closes on ``no_effect``, a recovered conditional write on its tag (``reconcile``)."""
    real = LocalStorage.replace_if

    def counted(self, *a):
        WROTE.append(a[2])
        return real(self, *a)
    monkeypatch.setattr(LocalStorage, "replace_if", counted)

    def build():
        WROTE.clear()
        path = Path(f"{effect_ledger['effect_ledger']}.{next(N)}")
        effects_admin.create(path, effect_ledger["system_namespace"])
        runtime.configure({**runtime.config(), "effect_ledger": str(path)})
        for f in (Path(users.dirs["users"]) / "u" / "a").glob("*") if (Path(users.dirs["users"]) / "u" / "a").exists() else ():
            f.unlink()
        b = bench(conditional=True)
        b.s.b, b.s.got = b, {}
        b.send("a", (1, {"op": "write", "path": f"{A}/c", "text": "c", "expected_version": None}),
               (2, {"op": "read", "path": f"{A}/c"}), (3, {"op": "narrow", "prefix": f"{A}/s"}))
        return b.s

    def drive(s):
        s.run()
        s.got |= {m.key: m.out for m in s.b.me.read(P.Reply)}
        for key, disposition, op in ((1, "happened", "reconcile"), (2, "not_happened", "check_effect")):
            cid = P.uncertain_call(s.got.get(key, {}))
            if cid and 10 + key not in s.got:
                s.b.send("a", (10 + key, {"op": "reconcile", "call_id": cid} if op == "reconcile" else check(cid, disposition)))
                s.run()
                s.got |= {m.key: m.out for m in s.b.me.read(P.Reply)}

    def holds(s):
        assert {1, 2, 3} <= set(s.got), s.got
        assert WROTE.count(f"{A}/c") <= 1
        assert P.outcome(s.got[1]) in ("ok", "uncertain") and s.got[1] != P.UNCERTAIN
        if "uncertain" in s.got[1]:
            assert s.got[11] in (P.ok({"disposition": "happened"}), P.ok({"disposition": "not_happened"}), P.ok({"disposition": "unknown"}))
            if WROTE:
                assert s.got[11] == P.ok({"disposition": "happened"})
        if "uncertain" in s.got[2]:
            assert ok(s.got[12])["basis"] in ("no_effect", "never_started")
        else:
            assert why(s.got[2]) == "not_found" or ok(s.got[2])["text"] == "c"
        judged(s)
    assert crash_everywhere(build, drive, holds) >= 6


# ---- attachments (attachment.md, the issuer's side) ---------------------------------------------------------


def test_attach_is_local_and_gives_exactly_the_asked_scope(users, effect_ledger):
    b = bench(mode="r", attach_excluded=["**/.entelia", "**/secret"])
    att = ok(one(b, "a", 1, {"op": "attach", "mode": "r", "connection": "copy", "kinds": ["s3/v1", "filesystem/v1"],
                             "prefix": f"{A}/docs"}))["attachment"]
    assert att == {"kind": "filesystem/v1", "connection": "copy", "resource": "users", "scope": {"prefix": f"{A}/docs", "mode": "r"},
                   "excluded": ["/.entelia-resource", "/.entelia", "**/.entelia", "**/secret"], "versions_return": True,
                   "conditional": {"replace": True, "delete": True}, "proof": True, "credential": None, "enforced": "holder"}
    got = b.ask("a", (2, {"op": "attach", "mode": "rw", "connection": "copy", "kinds": ["filesystem/v1"]}),
                (3, {"op": "attach", "mode": "r", "connection": "copy", "kinds": ["s3/v1"]}),
                (4, {"op": "attach", "mode": "r", "connection": "copy", "kinds": ["filesystem/v1"], "prefix": "/u"}),
                (5, {"op": "attach", "mode": "r", "connection": "tunnel", "kinds": ["filesystem/v1"]}))
    assert got[2] == got[4] == P.refused("beyond_scope")
    assert got[3] == {"refused": {"why": "no_common_kind", "offered": ["filesystem/v1"]}}
    assert got[5] == {"refused": {"why": "bad_request", "field": "connection"}}
    direct = ok(one(b, "a", 6, {"op": "attach", "mode": "r", "connection": "direct", "kinds": ["filesystem/v1"]}))["attachment"]
    assert direct["conditional"] == {"replace": False, "delete": False} and direct["proof"] is False
    assert list(Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"]).rows()) == []   # no storage call
    assert one(b, "b", 1, {"op": "attach", "mode": "r", "connection": "copy", "kinds": ["filesystem/v1"]}) == P.refused("no_scope")
    judged(b.s)


def test_a_credential_reference_names_no_holder_and_is_checked_at_every_redemption(users, monkeypatch):
    monkeypatch.setenv("WS_MINT", "k3y")
    runtime.configure({**runtime.config(), "attach_credentials": {"users": {"key_env": "WS_MINT", "lifetime_s": 60, "issuer": "ws1"}}})
    try:
        b = bench()
        att = ok(one(b, "a", 1, {"op": "attach", "mode": "r", "connection": "copy", "kinds": ["filesystem/v1"]}))["attachment"]
    finally:
        runtime.configure({k: v for k, v in runtime.config().items() if k != "attach_credentials"})
    ref, keys, trusted = att["credential"]["ref"], {"ws1": b"k3y"}, {"w1", "w2"}
    assert att["enforced"] == "storage" and "k3y" not in str(b.s.journal)
    claims = attachment.redeem(ref, keys, trusted, "w1")
    assert claims == {"resource": "users", "prefix": A, "mode": "r", "exp": att["credential"]["expires"]}
    assert attachment.redeem(ref, keys, trusted, "w2") == claims             # copied to another trusted Worker: the same
    for bad, why_ in ((ref, "untrusted_worker"), (ref.replace(ref.split(".")[1], attachment._b64(b'{"exp":9999999999,"iss":"ws1",'
                                                                                              b'"mode":"rw","prefix":"/","resource":"users"}')), "bad_seal")):
        with pytest.raises(attachment.Refused, match=why_):
            attachment.redeem(bad, keys, trusted, "w1" if why_ != "untrusted_worker" else "elsewhere")
    with pytest.raises(attachment.Refused, match="bad_seal"):
        attachment.redeem(ref, {"ws1": b"other"}, trusted, "w1")
    with pytest.raises(attachment.Refused, match="expired"):
        attachment.redeem(ref, keys, trusted, "w1", now=att["credential"]["expires"])


# ---- uploads, the sweep, and the management end ------------------------------------------------------------------


def staged_upload(b: Bench, who="a", path=f"{A}/big.bin", upload="u1", key=900) -> None:
    data = b"0123456789"
    assert "ok" in one(b, who, key, {"op": "write_part", "path": path, "upload": upload, "size": 20,
                                     "sha256": hashlib.sha256(data * 2).hexdigest(), "offset": 0,
                                     "data": base64.b64encode(data).decode()})


def test_uploads_are_listed_and_cancelled_through_the_management_end_only(users):
    b = bench()
    staged_upload(b)
    [up] = ok(one(b, "m", 1, {"op": "uploads"}))["uploads"]
    assert up["prefix"] == A and up["bytes"] == 10 and up["age_s"] >= 0
    assert one(b, "a", 1, {"op": "cancel_upload", "id": up["id"]}) == P.refused("not_permitted")
    assert one(b, "b", 1, {"op": "cancel_upload", "id": up["id"]}) == P.refused("no_scope")
    assert why(one(b, "m", 2, {"op": "cancel_upload", "id": "../../etc"})) == "bad_request"
    b.give_back("a")
    assert ok(one(b, "m", 3, {"op": "uploads"}))["uploads"][0]["prefix"] is None     # nobody holds that scope any more
    assert ok(one(b, "m", 4, {"op": "cancel_upload", "id": up["id"]})) == {"cancelled": True}
    assert ok(one(b, "m", 5, {"op": "cancel_upload", "id": up["id"]})) == {"cancelled": False}
    assert ok(one(b, "m", 6, {"op": "uploads"})) == {"uploads": []}


def test_abandoned_uploads_are_swept_by_a_guarded_step_with_swept_at_committed(users, monkeypatch, tmp_path):
    clock = [1_000_000]
    monkeypatch.setattr(timing, "clock", lambda: clock[0] * 1000)
    b = bench(limits=Limits(upload_ttl_s=100))
    one(b, "a", 0, {"op": "stat", "path": A})
    assert b.state.swept_at == 0 and not b.state.staged      # nothing staged: no sweep is pending (README §8a)
    staged_upload(b)
    assert b.state.swept_at == clock[0] and b.state.staged   # swept after the first ``write_part``; it is not old yet
    old = time.time() - 1000
    for f in (tmp_path / "users" / ".entelia" / "uploads").rglob("*"):
        os.utime(f, (old, old))
    clock[0] += 10
    one(b, "a", 1, {"op": "stat", "path": A})
    assert len(ok(one(b, "m", 1, {"op": "uploads"}))["uploads"]) == 1     # not due yet: within the hour
    clock[0] += 3600
    one(b, "a", 2, {"op": "stat", "path": A})
    assert b.state.swept_at == clock[0] and ok(one(b, "m", 2, {"op": "uploads"})) == {"uploads": []}
    assert not b.state.staged                                # nothing left staged: no sweep pending any more
    clock[0] += 3600
    one(b, "a", 3, {"op": "stat", "path": A})
    assert b.state.swept_at == clock[0] - 3600
    staged_upload(b, upload="u2", key=901)
    monkeypatch.setattr(parts, "sweep", lambda *a: (_ for _ in ()).throw(OSError("away")))
    clock[0] += 3600
    one(b, "a", 4, {"op": "stat", "path": A})
    assert b.state.swept_at == clock[0] and b.state.staged   # a failed sweep is committed all the same


# ---- ending: CLOSING, HANDING, ENDED --------------------------------------------------------------------------


def test_close_hands_the_unsettled_entries_over_and_ends(users, monkeypatch):
    b = bench()
    first, second = uncertain_write(b, 1, monkeypatch), uncertain_write(b, 2, monkeypatch)
    assert "ok" in one(b, "a", 3, {"op": "write", "path": f"{A}/ok", "text": "fine"})
    b.send("m", (1, {"op": "close"}))
    b.send("a", (4, {"op": "read", "path": f"{A}/ok"}))
    b.s.run()
    closed = {m.key: m.out for m in b.me.read(P.Reply, b.out["m"])}[1]
    out = ok(closed)
    assert [u["call_id"] for u in out["unknown"]] == [first, second] and "more" not in out
    assert out["unknown"][0]["what"] == {"tool": "std.workspace", "op": "write", "request": {"path": f"{A}/u1.txt"}}
    [r] = out["resolvers"]
    assert r["calls"] == [first, second]
    assert {m.key: m.out for m in b.me.read(P.Reply, b.out["a"])}[4] in (P.refused("ending"), P.ok({"text": "fine", "version": ANY}))
    assert "it" not in b.s.executors
    assert users.read("users", A, f"{A}/ok") == "fine"                      # files are untouched


def test_ended_skips_an_end_closed_with_its_other_end_just_before(users):
    """``ENDED`` (b): a channel whose other end came back is closed at its ``+`` end, which closes both; the ``-`` end met
    after it in the same pass is no longer owned and is skipped, never transferred (``endpoint_not_owned``)."""
    b = Bench(Workspace, lambda own: WorkspaceState(resource="users", scopes=[Scope(own.a, A, "rw")], manage=own.m,
                                                    step="ENDED", stage="closing"), callers="abm")
    for who in "abm":                                 # every caller gives its end back before the Workspace runs
        b.me.give(b.out[who], via=b.out[who])
    b.s.run()
    assert "it" not in b.s.executors and not any(b.out[w] in b.me.endpoints for w in "abm")


class _Any:
    def __eq__(self, other):
        return True


ANY = _Any()


def test_after_close_repeats_and_settlement_are_served_and_new_calls_refused_ending(users, monkeypatch):
    """H1/H4/H9/H11 while the rest is not handed over: a repeat gets its recorded answer, an entry not handed over is
    settled by its caller, anything else is ``ending``."""
    b = Bench(Workspace, two_ends, callers="abm")
    calls = [uncertain_write(b, k, monkeypatch) for k in range(64)] + [uncertain_write(b, 0, monkeypatch, who="b", path="/u/b/0")]
    assert ok(one(b, "m", 1, {"op": "close"}))["more"] is True and b.state.step == "HANDING"
    got = b.ask("a", (1, {"op": "write", "path": f"{A}/u1.txt", "text": "1"}), (103, {"op": "stat", "path": A}),
                (104, {"op": "describe"}), (105, {"op": "close"}), (3, {"op": "stat", "path": A}))
    assert got[1] == P.uncertain(calls[1]) and got[103] == got[104] == P.refused("ending") and got[3] == P.refused("conflict")
    assert why(got[105]) in ("ending", "not_permitted")
    assert ok(one(b, "b", 2, check(calls[64], "happened")))["basis"] == "statement"
    assert one(b, "m", 2, {"op": "close"}) == P.refused("ending")


def two_ends(own):
    return WorkspaceState(resource="users", scopes=[Scope(own.a, A, "rw"), Scope(own.b, "/u/b", "rw")], manage=own.m)


def test_a_close_with_more_than_one_answer_holds_hands_the_rest_over_through_the_management_end(users, monkeypatch):
    """B2: one answer with ``more``; ``HANDING`` until every entry is settled or handed over; then the end."""
    def make(own):
        return WorkspaceState(resource="users", scopes=[Scope(own.a, A, "rw"), Scope(own.b, "/u/b", "rw")], manage=own.m)
    b = Bench(Workspace, make, callers="abm")
    calls = [uncertain_write(b, k, monkeypatch) for k in range(40)] + \
        [uncertain_write(b, k, monkeypatch, who="b", path=f"/u/b/{k}") for k in range(30)]
    assert one(b, "m", 1, {"op": "unsettled"}) == P.refused("not_permitted")
    closed = ok(one(b, "m", 2, {"op": "close"}))
    assert closed["more"] is True and len(closed["unknown"]) == 64 and closed["resolvers"][0]["calls"] == calls[:64]
    assert b.state.step == "HANDING"
    rest = ok(one(b, "m", 3, {"op": "unsettled"}))
    assert [c["call_id"] for c in rest["calls"]] == calls[64:]
    page = ok(one(b, "m", 4, {"op": "unsettled", "limit": 2}))
    assert len(page["calls"]) == 2 and "next" in page
    assert one(b, "m", 5, {"op": "resolver", "calls": [calls[0]], "rights": ["check", "settle"]}) == P.refused("unknown_call")
    assert one(b, "b", 100, decision(calls[64])) == P.ok({"recorded": "r1"})       # a caller settles its own meanwhile
    assert one(b, "a", 100, {"op": "stat", "path": A}) == P.refused("ending")
    assert b.state.step == "HANDING"
    assert P.ok_end(one(b, "m", 6, {"op": "resolver", "calls": calls[65:], "rights": ["check", "settle"]}))
    assert "it" not in b.s.executors                    # all handed over: every end given back, terminated


def test_handing_never_ends_while_an_entry_is_unhanded_also_after_the_management_end_is_gone(users, monkeypatch):
    def make(own):
        return WorkspaceState(resource="users", scopes=[Scope(own.a, A, "rw"), Scope(own.b, "/u/b", "rw")], manage=own.m)
    b = Bench(Workspace, make, callers="abm")
    calls = [uncertain_write(b, k, monkeypatch) for k in range(40)] + \
        [uncertain_write(b, k, monkeypatch, who="b", path=f"/u/b/{k}") for k in range(30)]
    assert ok(one(b, "m", 1, {"op": "close"}))["more"] is True
    b.give_back("m")
    assert b.state.step == "HANDING"
    for k, c in enumerate(calls[64:]):
        assert b.state.step == "HANDING"
        assert one(b, "b", 200 + k, decision(c, id_=f"r{k}")) == P.ok({"recorded": f"r{k}"})
    assert "it" not in b.s.executors


def test_a_worker_lost_in_closing_and_ending(users, effect_ledger, monkeypatch):
    from entelia_workspace.backend import Unknown

    def build():
        path = Path(f"{effect_ledger['effect_ledger']}.{next(N)}")
        effects_admin.create(path, effect_ledger["system_namespace"])
        runtime.configure({**runtime.config(), "effect_ledger": str(path)})
        b = bench()
        b.s.b, b.s.got = b, {}
        b.send("a", (1, {"op": "write", "path": f"{A}/x", "text": "boom"}), (2, {"op": "stat", "path": A}))
        b.send("m", (1, {"op": "close"}))
        return b.s

    def drive(s):
        with monkeypatch.context() as m:
            real = LocalStorage.write
            m.setattr(runtime, "FAILURES", 1)
            m.setattr(LocalStorage, "write", lambda self, *a: (real(self, *a), (_ for _ in ()).throw(Unknown("lost")))[1])
            s.run()
        s.got |= {(m.key, "m" if m.req["op"] == "close" else "a"): m.out for m in s.b.me.read(P.Reply)}

    def holds(s):
        out = s.got.get((1, "m"))
        assert out is not None and "ok" in out, s.got
        w = s.got.get((1, "a"))
        assert w is not None and "uncertain" in w
        unsure = {P.uncertain_call(o) for (k, who), o in s.got.items() if who == "a" and "uncertain" in o}
        assert P.uncertain_call(w) in unsure and {u["call_id"] for u in out["ok"]["unknown"]} == unsure
        assert "it" not in s.executors or s.state("it").step == "ENDED"
        judged(s)
    assert crash_everywhere(build, drive, holds) >= 3


# ---- lifetime ----------------------------------------------------------------------------------------------------


def test_many_scopes_and_keys_come_and_go_and_the_state_returns_to_its_rest_size(users):
    b = bench()
    rest = bounds.size(b.state.to_value())
    for k in range(20):
        sub = P.ep(P.ok_end(one(b, "a", k, {"op": "narrow", "prefix": f"{A}/s{k}"})))
        assert "ok" in one(b, sub, 1, {"op": "write", "path": f"{A}/s{k}/f", "text": "x"})
        b.give_back(sub)
    b.send("a", P.Release(20))
    b.s.run()
    assert b.state.record == [] and len(b.state.scopes) == 1
    assert bounds.size(b.state.to_value()) - rest < 200     # the ledger's binding and the sweep's time


# ---- smoke ------------------------------------------------------------------------------------------------------


def test_write_then_read_through_a_scoped_end(users):
    b = bench()
    got = b.ask("a", (1, {"op": "write", "path": "/u/a/x.txt", "text": "hello"}))
    assert P.outcome(got[1]) == "ok", got
    got = b.ask("a", (2, {"op": "read", "path": "/u/a/x.txt"}))
    assert ok(got[2])["text"] == "hello" and ok(got[2])["version"]
    judged(b.s)


# ---- workspace.md Part II §9: the changes of v0.1 ------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    """The Workers' clock (``timing.clock``): the system's time, from 10^10 ms (an hour's sweep is due at once); ``now``
    overrides it."""
    at = {"b": None, "now": None}

    def clock() -> int:
        if at["now"] is not None:
            return at["now"]
        return 10_000_000_000 + (at["b"].s.time if at["b"] is not None else 0)
    monkeypatch.setattr(timing, "clock", clock)
    return at


def age_uploads(tmp_path, by_s: int = 100_000) -> None:
    old = time.time() - by_s
    for f in (tmp_path / "users" / ".entelia" / "uploads").rglob("*"):
        os.utime(f, (old, old))


def test_describe_repeats_the_sweep_setting(users):
    """change 1: ``describe.timed`` repeats the committed setting beside ``adopt_ms``; it is fixed at creation."""
    assert ok(one(bench(), "a", 1, {"op": "describe"}))["timed"] == {"adopt_ms": 60_000, "sweep_ms": 3_600_000}
    assert ok(one(bench(sweep_ms=None), "a", 1, {"op": "describe"}))["timed"] == {"adopt_ms": 60_000, "sweep_ms": None}
    w, s = Workspace(), WorkspaceState(resource="users")
    assert w.check(None, s) and not w.check(None, WorkspaceState(resource="users", sweep_ms=0))
    assert not w.check(s, WorkspaceState(resource="users", sweep_ms=5)) and "sweep_ms" in Workspace.INIT


def test_a_null_sweep_never_sweeps(users, clock, tmp_path):
    """change 1: ``sweep_ms: null`` is off: staged parts stay until ``write_cancel`` or ``cancel_upload``; no Wait."""
    b = clock["b"] = bench(sweep_ms=None, limits=Limits(upload_ttl_s=1))
    staged_upload(b)
    age_uploads(tmp_path)
    b.s.time += 10 * 3_600_000
    one(b, "a", 1, {"op": "stat", "path": A})
    assert SWEEP not in steps(b.s) and b.state.swept_at == 0 and b.state.waits == [] and b.s.named("std.wait") == []
    assert len(ok(one(b, "m", 1, {"op": "uploads"}))["uploads"]) == 1


def test_a_staged_upload_is_swept_on_a_waits_woke_with_no_other_traffic(users, clock, tmp_path):
    """change 2 (Pattern B): the first part's commit makes the sweep a duty; ``SWEEP`` sweeps when due and keeps a Wait
    (``sweep:<n>``) for ``swept_at · 1000 + sweep_ms``; that Wait's ``woke`` alone wakes the Workspace, which sweeps
    the abandoned upload, has no due left and so keeps no Wait. It never rests with a hint."""
    b = clock["b"] = bench(limits=Limits(upload_ttl_s=100))
    staged_upload(b)
    [w] = b.state.waits
    assert w.id == "sweep:1" and w.until_ms == b.state.swept_at * 1000 + 3_600_000 and len(b.s.named("std.wait")) == 1
    assert len(ok(one(b, "m", 1, {"op": "uploads"}))["uploads"]) == 1      # swept at its first due: not old then
    age_uploads(tmp_path)
    b.s.time = w.until_ms - 10_000_000_000      # nothing arrives: the Wait's time comes
    b.s.run()
    assert b.state.swept_at * 1000 >= w.until_ms and not b.state.staged
    assert b.state.waits == [] and b.s.named("std.wait") == [] and len(b.s.sent(P.Woke)) == 1
    assert ok(one(b, "m", 2, {"op": "uploads"})) == {"uploads": []} and "it" not in b.s.rested_at
    judged(b.s)


def test_an_early_or_stale_woke_sweeps_nothing(users, clock, tmp_path, monkeypatch):
    """change 2: a wake is never proof. A ``woke`` over an end that is no Wait's, or with an id no longer tracked, is a
    stray; a Wait's ``woke`` read on a Worker whose clock is behind sweeps nothing, and the due gets a new Wait."""
    import entelia_workspace as ws
    b = clock["b"] = bench(limits=Limits(upload_ttl_s=100))
    staged_upload(b)
    [w] = b.state.waits
    swept = b.state.swept_at
    age_uploads(tmp_path)
    b.send("b", P.Woke(id=w.id))
    b.send("b", P.Woke(id="sweep:99"))
    b.s.run()
    assert b.state.strays == 2 and b.state.waits == [w] and b.state.swept_at == swept

    class Behind:                           # this Worker's clock, ten seconds behind the Wait's
        def __getattr__(self, name):
            return getattr(timing, name)

        @staticmethod
        def clock() -> int:
            return timing.clock() - 10_000
    monkeypatch.setattr(ws, "timing", Behind())
    [first] = b.s.named("std.wait")
    real = b.s.sleeping
    b.s.sleeping = lambda n: n in b.s.named("std.wait") and n != first or real(n)     # only the first Wait wakes now
    b.s.time = w.until_ms - 10_000_000_000
    b.s.run()
    assert b.state.swept_at == swept and b.state.staged and len(ok(one(b, "m", 1, {"op": "uploads"}))["uploads"]) == 1
    [w2] = b.state.waits
    assert w2.id == "sweep:2" and w2.until_ms == w.until_ms     # the same due, a new Wait: none was tracked any more
    monkeypatch.setattr(ws, "timing", timing)                   # the clocks agree again: that Wait's woke sweeps
    b.s.sleeping = real
    b.s.run()
    assert not b.state.staged and ok(one(b, "m", 2, {"op": "uploads"})) == {"uploads": []} and b.state.waits == []
    judged(b.s)


def test_close_drops_the_sweep_and_gives_back_its_wait(users, clock):
    """change 2: at ``close`` the sweep has no due; ``ENDED`` gives back every tracked Wait, which ends with no
    ``woke``; the staged parts are left as they are."""
    b = clock["b"] = bench()
    staged_upload(b)
    assert len(b.state.waits) == 1
    b.send("m", (1, {"op": "close"}))
    b.s.run()
    assert "it" not in b.s.executors and b.s.named("std.wait") == [] and b.s.sent(P.Woke) == []
    assert parts.staged(users, "users")


def test_sweep_killed_before_its_commit_sweeps_again_harmlessly(users, effect_ledger, clock, tmp_path):
    """change 2: ``SWEEP`` killed before C5s: the next activation sweeps again (removing again finds nothing) and plans
    its Wait again; never two live Waits for the one due."""
    def build():
        for f in sorted((tmp_path / "users" / ".entelia").rglob("*"), reverse=True) if (tmp_path / "users" / ".entelia").exists() else ():
            f.unlink() if f.is_file() else f.rmdir()
        path = Path(f"{effect_ledger['effect_ledger']}.{next(N)}")
        effects_admin.create(path, effect_ledger["system_namespace"])
        runtime.configure({**runtime.config(), "effect_ledger": str(path)})
        b = clock["b"] = bench(limits=Limits(upload_ttl_s=100))
        staged_upload(b)
        age_uploads(tmp_path)
        b.s.b = b
        b.s.time = b.state.waits[0].until_ms - 10_000_000_000
        return b.s

    def drive(s):
        s.run()

    def holds(s):
        b = s.b
        assert not b.state.staged and parts.staged(users, "users") == {}
        assert b.state.waits == [] and s.named("std.wait") == []
        judged(s)
    assert crash_everywhere(build, drive, holds) >= 2


def test_upload_calls_are_served_by_upload_alone(users, clock):
    """change 3: the upload calls and the management ``uploads``/``cancel_upload`` are served in ``UPLOAD``; ``SERVE``
    serves none of them; the staged mark is set in the part's commit there."""
    b = clock["b"] = bench()
    seen = []
    real = Workspace.serve_call

    def watched(self, ctx, job):
        seen.append((ctx.state.step, job.req["op"]))
        return real(self, ctx, job)
    Workspace.serve_call = watched
    try:
        staged_upload(b)
        one(b, "a", 1, {"op": "stat", "path": A})
        one(b, "m", 1, {"op": "uploads"})
        b.ask("a", (2, {"op": "write_status", "path": f"{A}/big.bin", "upload": "u1", "size": 20, "sha256": "0" * 64}),
              (3, {"op": "write", "path": f"{A}/w", "text": "w"}))
    finally:
        Workspace.serve_call = real
    assert {op: step for step, op in seen} == {"write_part": UPLOAD, "stat": SERVE, "uploads": UPLOAD, "write_status": UPLOAD,
                                               "write": SERVE}
    assert steps(b.s)[:3] == [SERVE, UPLOAD, SERVE]
    judged(b.s)


def test_a_worker_lost_after_every_commit_of_uploading(users, effect_ledger, tmp_path):
    """change 3: a part is immutable and a repeated ``write_end`` finds its ``ended`` answer; ``nonrepeatable``: an
    intent found by a later activation is ``uncertain``, never invoked again; the file is whole or absent."""
    data = b"0123456789" * 2
    up = {"path": f"{A}/big.bin", "upload": "u1", "size": 20, "sha256": hashlib.sha256(data).hexdigest()}

    def build():
        for f in sorted((tmp_path / "users").rglob("*"), reverse=True):
            if f.name != ".entelia-resource":
                f.unlink() if f.is_file() else f.rmdir()
        path = Path(f"{effect_ledger['effect_ledger']}.{next(N)}")
        effects_admin.create(path, effect_ledger["system_namespace"])
        runtime.configure({**runtime.config(), "effect_ledger": str(path)})
        b = bench()
        b.s.b, b.s.got = b, {}
        b.send("a", (1, {"op": "write_part", **up, "offset": 0, "data": base64.b64encode(data[:10]).decode()}),
               (2, {"op": "write_part", **up, "offset": 10, "data": base64.b64encode(data[10:]).decode()}),
               (3, {"op": "write_end", **up}), (4, {"op": "stat", "path": A}))
        return b.s

    def drive(s):
        s.run()
        s.got |= {m.key: m.out for m in s.b.me.read(P.Reply)}

    def holds(s):
        assert {1, 2, 3, 4} <= set(s.got), s.got
        assert all(P.outcome(o) in ("ok", "uncertain", "refused") for o in s.got.values())
        now = users.read_bytes("users", A, f"{A}/big.bin")
        assert now in (None, data)
        if P.outcome(s.got[3]) == "ok":
            assert now == data
        judged(s)
    assert crash_everywhere(build, drive, holds) >= 6


def test_attach_is_issued_by_issue_alone_and_is_local(users, effect_ledger, clock):
    """change 4: ``attach`` is served in ``ISSUE`` with no storage call and no ledger row; ``SERVE`` never issues."""
    b = clock["b"] = bench()
    seen = []
    real = Workspace.serve_call

    def watched(self, ctx, job):
        seen.append((ctx.state.step, job.req["op"]))
        return real(self, ctx, job)
    Workspace.serve_call = watched
    try:
        got = b.ask("a", (1, {"op": "attach", "mode": "rw", "connection": "copy", "kinds": ["filesystem/v1"]}))
        assert list(Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"]).rows()) == []   # no ledger row
        got |= b.ask("a", (2, {"op": "stat", "path": A}))
    finally:
        Workspace.serve_call = real
    assert ok(got[1])["attachment"]["scope"] == {"prefix": A, "mode": "rw"} and why(got[2]) == "not_found"
    assert dict((op, step) for step, op in seen) == {"attach": ISSUE, "stat": SERVE}
    assert ISSUE in steps(b.s)
    judged(b.s)


def test_a_worker_without_the_minting_key_commits_nothing(users, monkeypatch):
    """change 4: a Worker whose configuration names a minting key it lacks leaves the ``attach`` to another Worker:
    nothing is recorded or answered; a Worker with the key then issues it."""
    monkeypatch.delenv("WS_MINT", raising=False)
    runtime.configure({**runtime.config(), "attach_credentials": {"users": {"key_env": "WS_MINT", "lifetime_s": 60}}})
    try:
        b = bench()
        b.send("a", (1, {"op": "attach", "mode": "r", "connection": "copy", "kinds": ["filesystem/v1"]}))
        before = len(b.commits)
        with pytest.raises(runtime.NotHere):
            b.s.run()
        assert b.state.record == [] and b.me.read(P.Reply) == []
        assert all(not c for c in b.commits[before:]) or b.state.step in (SERVE, ISSUE)
        monkeypatch.setenv("WS_MINT", "k3y")
        b.s.run()
        [out] = [m.out for m in b.me.read(P.Reply)]
        assert ok(out)["attachment"]["credential"] is not None and "k3y" not in str(b.s.journal)
    finally:
        runtime.configure({k: v for k, v in runtime.config().items() if k != "attach_credentials"})


def test_handing_rests_without_a_hint_and_adopts_on_a_waits_woke(users, effect_ledger, clock, monkeypatch):
    """change 5: in ``HANDING`` with orphans left unhanded, the Workspace rests with no hint; ``ADOPT`` keeps a Wait for
    ``adopt_next``, whose ``woke`` alone brings the adoption of the operator's resolutions; then it ends."""
    b = clock["b"] = Bench(Workspace, two_ends, callers="abm")
    calls = [uncertain_write(b, k, monkeypatch) for k in range(64)] + [uncertain_write(b, 0, monkeypatch, who="b", path="/u/b/0")]
    assert ok(one(b, "m", 1, {"op": "close"}))["more"] is True and b.state.step == "HANDING"
    b.give_back("b")                        # its one entry is now an orphan: nobody can settle it through the protocol
    [w] = b.state.waits
    assert w.id == "adopt:1" and b.state.step == "HANDING" and "it" not in b.s.rested_at
    ledger = Ledger(effect_ledger["effect_ledger"], effect_ledger["system_namespace"])
    ledger.resolve(calls[64], {"resolution_id": "op-1", "call_id": calls[64], "disposition": "happened", "by": "operator",
                               "at": 1, "basis": "statement", "retry": "none"})
    b.s.time = w.until_ms - 10_000_000_000  # nothing arrives: the Wait's time comes
    b.s.run()
    assert len(b.s.sent(P.Woke)) == 1 and "it" not in b.s.executors and "it" not in b.s.rested_at


def test_move_onto_an_existing_target_without_to_version_is_exists(users):
    """change 6: without ``to_version`` the target must be absent; ``replace`` is no field any more."""
    b = bench(conditional=True)
    ok(one(b, "a", 1, {"op": "write", "path": f"{A}/m1", "text": "m"}))
    users.write("users", A, f"{A}/m2", "taken")
    assert one(b, "a", 2, {"op": "move", "from": f"{A}/m1", "to": f"{A}/m2"}) == P.refused("exists")
    assert one(b, "a", 3, {"op": "move", "from": f"{A}/m1", "to": f"{A}/m2", "replace": True}) == \
        {"refused": {"why": "bad_request", "field": "replace"}}
    assert users.read("users", A, f"{A}/m2") == "taken" and users.read("users", A, f"{A}/m1") == "m"


def test_move_onto_a_changed_target_is_a_version_conflict_never_an_overwrite(users):
    """change 6: with ``to_version`` the target must be at that version; another version (or none) is
    ``version_conflict`` with the target's current version, and nothing moves."""
    b = bench(conditional=True)
    ok(one(b, "a", 1, {"op": "write", "path": f"{A}/m1", "text": "m"}))
    seen = ok(one(b, "a", 2, {"op": "write", "path": f"{A}/m2", "text": "old"}))["version"]
    users.write("users", A, f"{A}/m2", "changed by another writer")
    now = users.stat("users", A, f"{A}/m2")["version"]
    assert one(b, "a", 3, {"op": "move", "from": f"{A}/m1", "to": f"{A}/m2", "to_version": seen}) == \
        {"refused": {"why": "version_conflict", "version": now}}
    assert one(b, "a", 4, {"op": "move", "from": f"{A}/m1", "to": f"{A}/m3", "to_version": seen}) == \
        {"refused": {"why": "version_conflict", "version": None}}
    assert users.read("users", A, f"{A}/m2") == "changed by another writer" and users.read("users", A, f"{A}/m1") == "m"
    assert "version" in ok(one(b, "a", 5, {"op": "move", "from": f"{A}/m1", "to": f"{A}/m2", "to_version": now}))
    assert users.read("users", A, f"{A}/m2") == "m" and users.stat("users", A, f"{A}/m1") is None
    judged(b.s)


def test_workspace_states_are_its_own():
    """change 8: every ``step`` is a state function of ``Workspace`` itself; none is inherited from the library."""
    import entelia_workspace as ws
    mine = {k[1]: f for k, f in Workspace._table.items() if k[0] == "state"}
    assert sorted(mine) == sorted([SERVE, ws.RECOVER, ws.ADOPT, UPLOAD, ISSUE, SWEEP, ws.CLOSING, ws.HANDING, ws.ENDED])
    for f in mine.values():
        assert f in vars(Workspace), f      # defined by the Workspace, not inherited
    assert Workspace.control_field == "step" and not hasattr(ws, "TICK_MS") and not hasattr(ws, "SWEEP_S")


def test_a_worker_lost_after_every_commit_of_each_state(users, effect_ledger, clock, tmp_path, monkeypatch):
    """change 8: a scenario through ``SERVE``, ``UPLOAD``, ``ISSUE``, ``SWEEP``, ``ADOPT``, ``CLOSING`` and ``ENDED``, a
    Worker lost after each commit: every call answered once, never invoked twice, and the Workspace ends."""
    from entelia_workspace.backend import Unknown

    def build():
        for f in sorted((tmp_path / "users").rglob("*"), reverse=True):
            if f.name != ".entelia-resource":
                f.unlink() if f.is_file() else f.rmdir()
        path = Path(f"{effect_ledger['effect_ledger']}.{next(N)}")
        effects_admin.create(path, effect_ledger["system_namespace"])
        runtime.configure({**runtime.config(), "effect_ledger": str(path)})
        b = clock["b"] = bench()
        b.s.b, b.s.got = b, {}
        data = b"0123456789"
        b.send("a", (1, {"op": "write", "path": f"{A}/x", "text": "boom"}),
               (2, {"op": "write_part", "path": f"{A}/big", "upload": "u", "size": 20,
                    "sha256": hashlib.sha256(data * 2).hexdigest(), "offset": 0, "data": base64.b64encode(data).decode()}),
               (3, {"op": "attach", "mode": "r", "connection": "copy", "kinds": ["filesystem/v1"]}),
               (4, {"op": "stat", "path": A}))
        b.send("m", (1, {"op": "close"}))
        return b.s

    def drive(s):
        with monkeypatch.context() as m:
            real = LocalStorage.write
            m.setattr(runtime, "FAILURES", 1)
            m.setattr(LocalStorage, "write", lambda self, *a: (real(self, *a), (_ for _ in ()).throw(Unknown("lost")))[1]
                      if a[2] == f"{A}/x" else real(self, *a))
            s.run()
        s.got |= {(m.key, "m" if m.req["op"] == "close" else "a"): m.out for m in s.b.me.read(P.Reply)}

    def holds(s):
        assert {(1, "a"), (2, "a"), (3, "a"), (4, "a"), (1, "m")} <= set(s.got), s.got
        assert "uncertain" in s.got[(1, "a")] and "ok" in s.got[(1, "m")]
        assert P.outcome(s.got[(3, "a")]) in ("ok", "uncertain")
        assert "it" not in s.executors or s.state("it").step == "ENDED"
        assert s.named("std.wait") == [] or all(s.context(n).closed() for n in s.named("std.wait"))
        judged(s)
    assert crash_everywhere(build, drive, holds) >= 8
