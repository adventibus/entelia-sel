"""Workspace, Part I (docs/spec/executors/workspace.md; README for the shared rules), from outside only.

Roles (contract_impls): ``manage``; ``rw`` = scope ``{/, rw}``; ``r`` = scope ``{/pub, r}``.
"""

from __future__ import annotations

import base64
import hashlib

import pytest

import contract_impls
from contract_forms import detail, kind, ok, reason, refused

IMPLS = contract_impls.of("workspace")


@pytest.fixture(params=IMPLS, ids=repr)
def ws(request, contract):
    return contract(request.param)


# ---- §4.2 ok shapes ----------------------------------------------------------------------------------------------


def test_describe_shape(ws):
    d = ok(ws.ask(ws.end("rw"), {"op": "describe"}))
    assert {"scope", "effects", "ops", "abilities", "limits", "timed", "offer"} <= set(d), sorted(d)
    assert d["scope"] == {"prefix": "/", "mode": "rw"}
    assert d["effects"]["class"] == "nonrepeatable"                     # §6.1: shared paths, conditional changes
    assert all(isinstance(v.get("revision"), str) for v in d["ops"].values())
    assert {"read", "write", "edit"} <= set(d["ops"])
    assert isinstance(d["offer"]["tools"], list) and d["offer"]["tools"]
    assert "sweep_ms" in d["timed"]                                       # §8: describe.timed.sweep_ms
    for k in ("read_bytes", "list_page", "glob_limit", "search_limit", "search_bytes", "max_file_bytes",
              "upload_bytes", "upload_ttl_s"):
        assert isinstance(d["limits"][k], int), k
    r = ok(ws.ask(ws.end("r"), {"op": "describe"}))
    assert r["scope"] == {"prefix": "/pub", "mode": "r"}
    offered = {t.get("operation") for t in r["offer"]["tools"]}
    assert "write" not in offered and "read" in offered                  # §4.2: write, edit, delete only for rw


def test_file_operations_ok_shapes(ws):
    rw = ws.end("rw")
    w = ok(ws.ask(rw, {"op": "write", "path": "/a/b.txt", "text": "one\ntwo\nthree\n"}))
    assert set(w) <= {"version"}
    st = ok(ws.ask(rw, {"op": "stat", "path": "/a/b.txt"}))
    assert st["kind"] == "file" and st.get("size") == 14
    assert ok(ws.ask(rw, {"op": "stat", "path": "/a"}))["kind"] == "dir"
    whole = ok(ws.ask(rw, {"op": "read", "path": "/a/b.txt"}))
    assert whole["text"] == "one\ntwo\nthree\n" and whole.get("version") == w.get("version")
    lines = ok(ws.ask(rw, {"op": "read", "path": "/a/b.txt", "line": 2, "lines": 1}))
    assert lines["text"].startswith("two") and lines["next_line"] == 3 and "version" in lines
    last = ok(ws.ask(rw, {"op": "read", "path": "/a/b.txt", "line": 3, "lines": 5}))
    assert last["next_line"] is None
    part = ok(ws.ask(rw, {"op": "read", "path": "/a/b.txt", "offset": 0, "length": 4}))
    assert part["text"] == "one\n" and part["next"] == 4
    raw = ok(ws.ask(rw, {"op": "read", "path": "/a/b.txt", "encoding": "base64"}))
    assert base64.b64decode(raw["data"]) == b"one\ntwo\nthree\n"
    assert ok(ws.ask(rw, {"op": "list", "path": "/a"}))["names"] == ["b.txt"]
    assert ok(ws.ask(rw, {"op": "glob", "pattern": "**/*.txt"}))["paths"] == ["/a/b.txt"]
    found = ok(ws.ask(rw, {"op": "search", "query": "two"}))
    assert [(m["path"], m["line"]) for m in found["matches"]] == [("/a/b.txt", 2)] and "skipped" in found
    assert ok(ws.ask(rw, {"op": "mkdir", "path": "/d"})) == {"created": True}
    assert ok(ws.ask(rw, {"op": "delete", "path": "/a/b.txt"})) == {"deleted": True}
    assert ok(ws.ask(rw, {"op": "delete", "path": "/a/b.txt"})) == {"deleted": False}   # nothing was there


def test_list_pages_with_next(ws):
    rw = ws.end("rw")
    for n in ("a", "b", "c"):
        ok(ws.ask(rw, {"op": "write", "path": f"/l/{n}", "text": n}))
    first = ok(ws.ask(rw, {"op": "list", "path": "/l", "limit": 2}))
    assert first["names"] == ["a", "b"] and isinstance(first["next"], str)         # README §7: next iff cut
    rest = ok(ws.ask(rw, {"op": "list", "path": "/l", "limit": 2, "cursor": first["next"]}))
    assert rest["names"] == ["c"] and "next" not in rest


def test_conditional_changes(ws):
    rw = ws.end("rw")
    v1 = ok(ws.ask(rw, {"op": "write", "path": "/c.txt", "text": "status: draft\n"}))["version"]
    v2 = ok(ws.ask(rw, {"op": "edit", "path": "/c.txt", "expected_version": v1,
                        "edits": [{"old": "draft", "new": "final"}]}))["version"]
    assert ok(ws.ask(rw, {"op": "read", "path": "/c.txt"}))["text"] == "status: final\n"
    stale = ws.ask(rw, {"op": "write", "path": "/c.txt", "text": "x", "expected_version": v1})
    assert reason(stale) == "version_conflict" and detail(stale).get("version") == v2   # §5: the current version
    absent = ws.ask(rw, {"op": "write", "path": "/new.txt", "text": "n", "expected_version": None})
    assert set(ok(absent)) <= {"version"}                                                # null: only if absent
    again = ws.ask(rw, {"op": "write", "path": "/new.txt", "text": "m", "expected_version": None})
    assert reason(again) == "version_conflict"
    moved = ok(ws.ask(rw, {"op": "move", "from": "/c.txt", "to": "/moved.txt", "expected_version": v2}))
    assert set(moved) <= {"version"}
    onto = ws.ask(rw, {"op": "move", "from": "/moved.txt", "to": "/new.txt"})           # §4.2: never replaces silently
    assert reason(onto) == "exists"


def test_exclusive_write(ws):
    rw = ws.end("rw")
    ok(ws.ask(rw, {"op": "write", "path": "/x", "text": "same", "exclusive": True}))
    ok(ws.ask(rw, {"op": "write", "path": "/x", "text": "same", "exclusive": True}))     # the same content again is ok
    assert reason(ws.ask(rw, {"op": "write", "path": "/x", "text": "other", "exclusive": True})) == "exists"


def test_edit_refusals(ws):
    rw = ws.end("rw")
    v = ok(ws.ask(rw, {"op": "write", "path": "/e", "text": "aa bb aa\n"}))["version"]
    no = ws.ask(rw, {"op": "edit", "path": "/e", "expected_version": v, "edits": [{"old": "zz", "new": "y"}]})
    assert reason(no) == "no_match" and detail(no).get("index") == 0
    amb = ws.ask(rw, {"op": "edit", "path": "/e", "expected_version": v, "edits": [{"old": "aa", "new": "y"}]})
    assert reason(amb) == "ambiguous" and detail(amb).get("count") == 2
    over = ws.ask(rw, {"op": "edit", "path": "/e", "expected_version": v,
                       "edits": [{"old": "aa bb", "new": "1"}, {"old": "bb aa", "new": "2"}]})
    assert reason(over) == "overlap"
    assert ok(ws.ask(rw, {"op": "read", "path": "/e"}))["text"] == "aa bb aa\n"          # nothing changed
    assert reason(ws.ask(rw, {"op": "edit", "path": "/none", "expected_version": v,
                              "edits": [{"old": "a", "new": "b"}]})) in ("not_found", "version_conflict")


def test_upload_in_parts(ws):
    rw = ws.end("rw")
    body = b"0123456789" * 10
    up = {"path": "/big.bin", "upload": "u-1", "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    # Part I names `data` without its encoding; programs.md §10.1 and every other byte field use base64 (GAPS.md G2)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    gap = ws.ask(rw, {"op": "write_part", **up, "offset": 60, "data": b64(body[60:])})
    assert reason(gap) == "wrong_order" and detail(gap).get("next") == 0
    assert ok(ws.ask(rw, {"op": "write_part", **up, "offset": 0, "data": b64(body[:60])}))["next"] == 60
    status = ok(ws.ask(rw, {"op": "write_status", **up}))
    assert status["next"] == 60 and status["ended"] is False and {"part_bytes", "max_bytes"} <= set(status)
    assert ok(ws.ask(rw, {"op": "write_part", **up, "offset": 60, "data": b64(body[60:])}))["next"] == 100
    end = ok(ws.ask(rw, {"op": "write_end", **up}))
    assert end["size"] == 100
    assert base64.b64decode(ok(ws.ask(rw, {"op": "read", "path": "/big.bin", "encoding": "base64"}))["data"]) == body
    # §9: /.entelia-resource and /.entelia/uploads are no caller's path: never listed. /.entelia itself is not named
    # hidden (GAPS.md G5), so it may show, but empty of the staging place.
    names = ok(ws.ask(rw, {"op": "list", "path": "/"}))["names"]
    assert "big.bin" in names and ".entelia-resource" not in names and set(names) <= {"big.bin", ".entelia"}
    if ".entelia" in names:
        inner = ws.ask(rw, {"op": "list", "path": "/.entelia"})
        assert reason(inner) == "out_of_scope" if kind(inner) == "refused" else "uploads" not in ok(inner)["names"]


def test_management_operations(ws):
    m = ws.end("manage")
    held = ok(ws.ask(m, {"op": "holders"}))
    assert sorted((s["prefix"], s["mode"]) for s in held["scopes"]) == [("/", "rw"), ("/pub", "r")]
    assert all(set(s) == {"prefix", "mode", "count"} for s in held["scopes"])             # no end named
    assert ok(ws.ask(m, {"op": "uploads"}))["uploads"] == []
    assert reason(ws.ask(m, {"op": "read", "path": "/x"})) == "not_permitted"           # it reads and writes no file
    assert reason(ws.ask(ws.end("rw"), {"op": "holders"})) == "not_permitted"


# ---- §5 refusals -------------------------------------------------------------------------------------------------


def test_common_refusals(ws):
    rw = ws.end("rw")
    assert reason(ws.ask(rw, {"op": "no_such_op"})) == "unknown_op"
    assert reason(ws.ask(rw, {"op": "read"})) == "bad_request"                          # no path
    assert reason(ws.ask(rw, {"op": "read", "path": "/nothing"})) == "not_found"
    assert reason(ws.ask(rw, {"op": "read", "path": "relative"})) in ("bad_request", "out_of_scope")


def test_repeat_and_conflict(ws):
    rw = ws.end("rw")
    req = {"op": "write", "path": "/k", "text": "1"}
    first = ws.ask(rw, req, key=41)
    ok(ws.ask(rw, {"op": "write", "path": "/k", "text": "2"}))                           # another writer meanwhile
    ws.call(rw, req, key=41)                                                              # the same key and request
    assert ws.answer(rw, 41, nth=2) == first                                              # the recorded answer
    assert ok(ws.ask(rw, {"op": "read", "path": "/k"}))["text"] == "2"                  # nothing done again
    assert reason(ws.ask(rw, {"op": "write", "path": "/k", "text": "3"}, key=41, nth=3)) == "conflict"


def test_released_key(ws):
    rw = ws.end("rw")
    ok(ws.ask(rw, {"op": "stat", "path": "/"}, key=1))
    ws.send(rw, {"p": "release", "below": 10})
    assert reason(ws.ask(rw, {"op": "stat", "path": "/"}, key=5)) == "released"


# ---- §3 authority, ends ------------------------------------------------------------------------------------------


def test_scope_and_mode(ws):
    r = ws.end("r")
    assert reason(ws.ask(r, {"op": "write", "path": "/pub/x", "text": "a"})) == "read_only"
    out = ws.ask(r, {"op": "read", "path": "/secret"})
    assert reason(out) == "out_of_scope" and detail(out).get("prefix") in (None, "/pub")
    assert reason(ws.ask(ws.end("rw"), {"op": "read", "path": "/.entelia-resource"})) == "out_of_scope"   # §9 hidden
    assert reason(ws.ask(ws.end("rw"), {"op": "list", "path": "/.entelia/uploads"})) == "out_of_scope"


def test_duplicate_carries_no_scope(ws):
    plain = ws.dup(ws.end("rw"))
    for req in ({"op": "read", "path": "/x"}, {"op": "write", "path": "/x", "text": "a"}, {"op": "derive"}):
        assert reason(ws.ask(plain, req)) == "no_scope", req


def test_narrowed_end_refuses_out_of_scope(ws):
    rw = ws.end("rw")
    ok(ws.ask(rw, {"op": "write", "path": "/team/a.txt", "text": "a"}))
    ok(ws.ask(rw, {"op": "write", "path": "/other.txt", "text": "o"}))
    got = ok(ws.ask(rw, {"op": "narrow", "prefix": "/team", "mode": "r"}))
    narrow = got["ep"]
    assert set(got) == {"ep"}
    assert ok(ws.ask(narrow, {"op": "describe"}))["scope"] == {"prefix": "/team", "mode": "r"}
    assert ok(ws.ask(narrow, {"op": "read", "path": "/team/a.txt"}))["text"] == "a"
    assert reason(ws.ask(narrow, {"op": "read", "path": "/other.txt"})) == "out_of_scope"
    assert reason(ws.ask(narrow, {"op": "write", "path": "/team/a.txt", "text": "b"})) == "read_only"
    assert reason(ws.ask(narrow, {"op": "narrow", "prefix": "/", "mode": "r"})) == "beyond_scope"
    assert reason(ws.ask(narrow, {"op": "narrow", "prefix": "/team", "mode": "rw"})) == "beyond_scope"
    assert reason(ws.ask(ws.dup(narrow), {"op": "read", "path": "/team/a.txt"})) == "no_scope"   # never regained
    derived = ok(ws.ask(narrow, {"op": "derive"}))["ep"]
    assert ok(ws.ask(derived, {"op": "describe"}))["scope"] == {"prefix": "/team", "mode": "r"}


def test_settlement_through_a_scoped_end(ws):
    rw = ws.end("rw")
    assert ok(ws.ask(rw, {"op": "unsettled"}))["calls"] == []
    out = ws.ask(rw, {"op": "check_effect", "call_id": "no-such-call", "disposition": "happened"})
    assert reason(out) == "unknown_call"
    out = ws.ask(rw, {"op": "resolver", "calls": ["no-such-call"], "rights": ["check"]})
    assert reason(out) == "unknown_call"


# ---- §8 lifecycle: close, ending, late answers ---------------------------------------------------------------------


def test_stop_notice_is_ignored(ws):
    ws.send(ws.end("manage"), {"p": "stop"})
    ws.send(ws.end("rw"), {"p": "stop"})
    ok(ws.ask(ws.end("rw"), {"op": "write", "path": "/still", "text": "here"}))


def test_close_hands_over_and_refuses_new_calls(ws):
    rw = ws.end("rw")
    assert kind(ws.ask(rw, {"op": "write", "path": "/kept", "text": "k"})) == "ok"
    closed = ok(ws.ask(ws.end("manage"), {"op": "close"}))
    assert set(closed) <= {"unknown", "resolvers", "more"}                               # README §5 shape
    assert closed["unknown"] == [] and closed["resolvers"] == [] and not closed.get("more")
    # §8: a new call is refused `ending`; once the hand-over is done the executor ends and gives every end back, so a
    # call still sent comes back to its sender unread
    out = ws.answered_or_returned(rw, ws.call(rw, {"op": "read", "path": "/kept"}))
    assert out is None or refused(out, "ending"), out
    ws.wait_gone("ws")


def test_call_with_the_close_is_answered_or_returned(ws):
    """§8, README §8c: a call read with the `close` is still answered (`ok`, or `ending` if taken as new); none is
    lost: unread, it comes back to its sender with the end."""
    rw, m = ws.end("rw"), ws.end("manage")
    ws.do(ws.send_step(rw, {"p": "call", "key": 9, "req": {"op": "write", "path": "/late", "text": "x"}}),
          ws.send_step(m, {"p": "call", "key": 1, "req": {"op": "close"}}))
    assert ok(ws.answer(m, 1))["unknown"] == []
    out = ws.answered_or_returned(rw, 9)
    assert out is None or kind(out) == "ok" or refused(out, "ending"), out
