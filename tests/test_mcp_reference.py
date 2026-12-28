"""SEL's MCP executor against docs/spec/executors/mcp.md, in one process without a server: one test per handler row
(X1–X15), the state functions ``serve`` and ``stopping`` with a Worker lost after each of their commits, and each
outcome of the outcomes table against the repository's stdio test server (``mcp_server.py --faults``), plus protocol
checks from Part I alone: listing, narrowing, ending and identity."""

from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from entelia.testing.system import crash_everywhere
from entelia_mcp import Bound, Limits, Mcp, McpState, client
from entelia_std import bounds, credentials, effects, effects_admin, runtime
from entelia_std import protocol as P
from entelia_std.effects import Ledger
from entelia_std.keyed import Job
from entelia_std.record import Kept, St
from inprocess import Bench, judged, steps

HERE = Path(__file__).resolve().parent
N = itertools.count()       # a ledger and a directory for each run of a scenario
ALL = ["word_stats", "fails", "no_method", "bad_params", "internal", "drop", "garbage", "parts", "slow"]


@pytest.fixture
def world(tmp_path, effect_ledger):
    """The stdio test server with its fault tools, a vault, and two principals' references."""
    client._end_all()               # a server process of another test is not this one's
    w = SimpleNamespace(tmp=tmp_path, ledger=effect_ledger)
    configure(w, tmp_path / "w")
    w.alice, w.bob = credentials.issue("mcp", "alice"), credentials.issue("mcp", "bob")
    w.alice2 = credentials.issue("mcp", "alice")       # renewed: the same principal and scope
    yield w
    client._end_all()
    runtime.configure({**effect_ledger})


def configure(w, d: Path, **server) -> None:
    """The server's files in ``d``; no server process of an earlier configuration is reused."""
    client._end_all()
    d.mkdir(parents=True, exist_ok=True)
    (d / "secrets.json").write_text(json.dumps({"mcp": "s3cret"}))
    w.dir = d
    runtime.configure({**w.ledger, "vault_dir": str(w.tmp / "vault"), "resource_secrets_file": str(d / "secrets.json"),
                       "mcp_servers": {"tools": {"command": [sys.executable, str(HERE / "mcp_server.py"), str(d / "secrets.json"),
                                                             "--faults"], **server}}})


def log(w, name: str) -> list:
    path = w.dir / name
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def sent(w) -> list[str]:
    """The tools the server ran, in order."""
    return [e["tool"] for e in log(w, "mcp.log")]


def methods(w) -> list[str]:
    return [e["method"] for e in log(w, "mcp-methods.log") if e["method"] != "initialize"]


def bench(make=None, **state) -> Bench:
    """End ``a`` is the one its creator named; ``b`` is a plain end; ``m``, the management end, if asked for."""
    return Bench(Mcp, make or (lambda own: McpState(server="tools", narrowed=[Bound(own.a)], **state)), callers="abm")


def managed(**state) -> Bench:
    return bench(lambda own: McpState(server="tools", narrowed=[Bound(own.a)], manage=own.m, **state))


def invoke(tool: str, cred, **more) -> dict:
    return {"op": "invoke", "operation": tool, "input": more.pop("input", {}), "cred": cred, **more}


def one(b: Bench, who, key, req) -> dict:
    return b.ask(who, (key, req))[key]


def end_of(out: dict):
    return P.ep(P.ok_end(out))


def text(out: dict) -> str:
    return out["ok"]["content"][0]["text"]


# ---- handler rows -----------------------------------------------------------------------------------------------


def test_x1_a_plain_end_of_a_bound_executor_carries_nothing_describe_included(world):
    """§3, D1: a plain duplicate (or a Registry ``lookup``) is ``unbound`` for every operation; nothing recorded or sent.
    An executor created without ``ends`` is ``bound``."""
    assert McpState().ends == "bound"
    b = bench()
    got = b.ask("b", (1, {"op": "list"}), (2, invoke("word_stats", world.alice)), (3, {"op": "describe"}),
                (4, {"op": "narrow", "tools": ["word_stats"]}), (5, {"op": "derive"}), (6, {"op": "unsettled"}))
    assert got == {k: P.refused("unbound") for k in range(1, 7)}
    assert b.state.record == [] and methods(world) == []
    judged(b.s)


def test_x2_a_malformed_call_or_a_tool_outside_the_ends_list_is_refused_by_the_handler(world):
    b = bench(lambda own: McpState(server="tools", narrowed=[Bound(own.a, ["word_stats"])]))
    got = b.ask("a", (1, {"op": "invoke", "operation": 3, "cred": world.alice}),
                (2, {"op": "invoke", "operation": "word_stats", "input": [1], "cred": world.alice}),
                (3, invoke("fails", world.alice)), (4, {"op": "list", "limit": 0}), (5, {"op": "list", "cursor": "elsewhere"}),
                (6, invoke("word_stats", world.alice, expect=7)))
    assert got == {1: P.refused("bad_request"), 2: P.refused("bad_request"), 3: P.refused("not_permitted"),
                   4: P.refused("bad_request"), 5: P.refused("bad_request"), 6: P.refused("bad_request")}
    assert b.state.record == [] and methods(world) == []


def test_x5_narrow_and_derive_are_bound_only_and_typed(world):
    opened = bench(lambda own: McpState(server="tools", ends="open"))
    assert opened.ask("b", (1, {"op": "narrow", "tools": ["word_stats"]}), (2, {"op": "derive"})) == \
        {1: P.refused("unsupported"), 2: P.refused("unsupported")}
    assert "ok" in one(opened, "b", 3, invoke("word_stats", world.alice, input={"text": "a b"}))   # open: every end
    b = bench()
    assert b.ask("a", (1, {"op": "narrow", "tools": []}), (2, {"op": "narrow", "tools": ["x", "x"]}),
                 (3, {"op": "narrow", "tools": "x"}), (4, {"op": "narrow"})) == {k: P.refused("bad_request") for k in range(1, 5)}


def test_x7_x9_x11_an_unknown_op_and_a_stray_reply_are_read(world):
    b = bench()
    assert one(b, "a", 1, {"op": "reconcile", "call_id": "x"}) == P.refused("unknown_op")
    b.send("a", P.Reply(9, {"op": "x"}, P.ok()))
    b.s.run()
    assert b.state.strays == 1 and b.me.read(P.Reply) == []


def test_x10_a_stop_through_any_end_but_manage_and_other_notices_change_nothing(world):
    b = managed()
    b.send("a", P.Stop())
    b.send("b", P.Stop(), P.Withdraw(key=1))
    b.s.run()
    assert not b.state.stopping and b.state.strays == 3
    b.send("b", P.Withdraw(key=2))
    b.give_back("b")                # a notice read never keeps a given-back channel open
    assert b.own["b"] not in b.s.incoming and "ok" in one(b, "a", 1, {"op": "describe"})


def test_x13_the_management_end_may_only_describe_and_stop(world):
    b = managed()
    got = b.ask("m", (1, {"op": "describe"}), (2, {"op": "list"}), (3, invoke("word_stats", world.alice)),
                (4, {"op": "derive"}))
    assert "ok" in got[1] and "narrowed" not in got[1]["ok"]
    assert got[2] == got[3] == got[4] == P.refused("not_permitted") and methods(world) == []


def gone(b: Bench) -> bool:
    """The executor has ended: it holds no end, and every end it held came back to its holder."""
    it = b.s.executors.get("it")
    return (it is None or not it.endpoints) and all(e.dual in b.me.endpoints for e in b.out.values())


def fresh_ledger(w) -> None:
    path = Path(f"{w.ledger['effect_ledger']}.{next(N)}")
    effects_admin.create(path, w.ledger["system_namespace"])
    runtime.configure({**runtime.config(), "effect_ledger": str(path)})


def test_x12_stop_through_manage_ends_it_with_every_end_given_back(world):
    """II.8 trace 4: ``Stop`` through the management end; with nothing owed every end goes back and it terminates. The
    unsettled call stays in the effect ledger, for the operator."""
    b = managed(timeout_s=2)
    cid = P.uncertain_call(one(b, "a", 1, invoke("drop", world.alice)))
    b.send("m", P.Stop())
    b.s.run()
    assert gone(b)
    led = Ledger(world.ledger["effect_ledger"], world.ledger["system_namespace"])
    assert led.row(cid)["resolution"] is None and led.row(cid)["results"][-1][0] == "uncertain"


def test_x14_x15_after_stop_a_new_call_is_ending_and_a_repeat_or_settlement_is_served(world):
    b = managed(timeout_s=2)
    unknown = one(b, "a", 1, invoke("drop", world.alice))
    cid = P.uncertain_call(unknown)
    left = b.state
    left.stopping = True            # as X12 leaves it; the channels of a new Bench are those of the first
    b = bench(lambda own: left)
    b.send("a", (1, invoke("drop", world.alice)), (2, {"op": "check_effect", "call_id": cid, "disposition": "happened"}),
           (3, invoke("word_stats", world.alice)), (4, {"op": "unsettled"}), (5, {"op": "describe"}),
           (6, {"op": "narrow", "tools": ["fails"]}), (7, {"op": "resolver", "calls": [cid], "rights": ["check"]}),
           (8, {"op": "reconcile", "call_id": cid}))
    b.send("b", (1, {"op": "list"}))
    b.send("m", (1, {"op": "describe"}), (2, {"op": "list"}))
    b.s.run()
    a = {m.key: m.out for m in b.me.read(P.Reply, b.out["a"])}
    assert a[1] == unknown and a[2]["ok"]["allowed"] is True and a[4]["ok"]["calls"][0]["call_id"] == cid
    assert a[3] == a[5] == a[6] == a[7] == P.refused("ending") and a[8] == P.refused("unknown_op")
    assert {m.key: m.out for m in b.me.read(P.Reply, b.out["b"])} == {1: P.refused("ending")}
    assert {m.key: m.out for m in b.me.read(P.Reply, b.out["m"])} == {1: P.refused("ending"), 2: P.refused("not_permitted")}
    assert sent(world) == ["drop"] and gone(b)       # nothing unread was left to keep an end from going back


def test_stopping_with_a_worker_lost_after_each_commit(world):
    """II.5a item 10: whatever commit the Worker is lost after, every call is answered once (served if read before
    ``Stop``, else ``ending``), the tool runs at most once, and the executor ends with every end given back."""
    def build():
        configure(world, world.tmp / f"run{next(N)}")
        fresh_ledger(world)
        b = managed()
        b.s.b, b.s.got, b.s.w = b, {}, SimpleNamespace(dir=world.dir)
        b.send("a", (1, invoke("word_stats", world.alice, input={"text": "a b c"})))
        b.send("m", P.Stop())
        b.send("a", (2, invoke("word_stats", world.alice)))
        return b.s

    def drive(s):
        s.run()
        s.got |= {m.key: m.out for m in s.b.me.read(P.Reply, s.b.out["a"])}

    def holds(s):
        assert set(s.got) == {1, 2}, s.got
        assert s.got[1] in (P.ok({"content": [{"type": "text", "text": "words: 3"}], "error": False}), P.refused("ending")) \
            or P.uncertain_call(s.got[1]), s.got
        assert len(log(s.w, "mcp.log")) <= 2 and gone(s.b)
    assert crash_everywhere(build, drive, holds) >= 3


# ---- serve: listing --------------------------------------------------------------------------------------------


def test_list_follows_the_servers_pages_with_a_digest_per_tool_and_a_fingerprint(world):
    b = bench()
    out = one(b, "a", 1, {"op": "list"})["ok"]
    assert [t["name"] for t in out["tools"]] == ALL and "next" not in out
    assert all(t["digest"].startswith("sha256:") and set(t) >= {"name", "description", "input_schema", "digest"} for t in out["tools"])
    assert methods(world).count("tools/list") == 3            # three pages, followed
    again = one(b, "a", 2, {"op": "list"})["ok"]
    assert again["fingerprint"] == out["fingerprint"]
    (world.dir / "mcp-version").write_text("v2")              # the server changes one tool
    changed = one(b, "a", 3, {"op": "list"})["ok"]
    assert changed["fingerprint"] != out["fingerprint"]
    assert [t["digest"] for t in changed["tools"]][1:] == [t["digest"] for t in out["tools"]][1:]
    assert changed["tools"][0]["digest"] != out["tools"][0]["digest"]


def test_list_with_limit_is_cut_at_a_tool_and_goes_on_from_next(world):
    b = bench()
    seen, cursor, k = [], None, 0
    while True:
        k += 1
        out = one(b, "a", k, {"op": "list", "limit": 2, **({"cursor": cursor} if cursor else {})})["ok"]
        assert len(out["tools"]) <= 2
        seen += [t["name"] for t in out["tools"]]
        cursor = out.get("next")
        if cursor is None:
            break
    assert seen == ALL


def test_list_as_the_callers_credential_and_through_a_narrowed_end(world):
    """The server may show each principal other tools: without ``cred`` the connection's own (none here)."""
    b = bench()
    mine = [t["name"] for t in one(b, "a", 1, {"op": "list", "cred": world.alice})["ok"]["tools"]]
    assert "private" in mine and "private" not in [t["name"] for t in one(b, "a", 2, {"op": "list"})["ok"]["tools"]]
    assert one(b, "a", 3, {"op": "list", "cred": "cred-000000000000000000000000"}) == P.refused("bad_credential")
    narrow = end_of(one(b, "a", 4, {"op": "narrow", "tools": ["parts", "fails", "nothing"]}))
    assert [t["name"] for t in one(b, narrow, 1, {"op": "list"})["ok"]["tools"]] == ["fails", "parts"]


def test_a_tool_no_state_can_hold_is_left_out_and_the_others_listed(world):
    (world.dir / "mcp-deep").write_text("1")
    out = one(bench(), "a", 1, {"op": "list"})["ok"]
    assert out["left_out"] == {"deep": "nested more than 64 levels"} and [t["name"] for t in out["tools"]] == ALL


def test_a_list_larger_than_an_answer_is_cut_with_next(world, monkeypatch):
    monkeypatch.setattr(Mcp, "answer_room", lambda self, req: 1200)
    b = bench()
    seen, cursor, k = [], None, 0
    while True:
        k += 1
        out = one(b, "a", k, {"op": "list", **({"cursor": cursor} if cursor else {})})["ok"]
        seen += [t["name"] for t in out["tools"]]
        if (cursor := out.get("next")) is None:
            break
    assert seen == ALL and k > 2


# ---- serve: outcomes (the outcomes table, II.10) -------------------------------------------------------------------


def test_every_outcome_of_a_tool_call_by_name(world):
    b = bench(timeout_s=3)
    got = b.ask("a", *((k, invoke(t, world.alice)) for k, t in enumerate(
        ["fails", "no_method", "bad_params", "internal", "parts"], 1)))
    assert got[1] == P.ok({"content": [{"type": "text", "text": "quota exceeded"}], "error": True})
    assert got[2] == P.refused("unsupported") and got[3] == P.refused("invalid_params", message="unknown argument")
    assert got[4] == P.ok({"content": [{"type": "text", "text": "boom"}], "error": True, "rpc_error": {"code": -32603, "message": "boom"}})
    assert got[5] == P.ok({"content": [{"type": "text", "text": "two parts"},
                                       {"type": "resource_link", "uri": "file:///a", "name": "a", "mime_type": "text/plain"},
                                       {"type": "resource", "uri": "file:///b", "mime_type": "text/plain", "text": "bee"}],
                           "structured": {"n": 1}, "error": False,
                           "omitted": [{"index": 1, "type": "image", "bytes": 3}, {"index": 4, "type": "resource", "bytes": 3},
                                       {"index": 5, "type": "audio", "bytes": 3}]})
    for k, t in ((6, "drop"), (7, "garbage"), (8, "slow")):    # sent, no usable answer: it may have run
        assert P.uncertain_call(one(b, "a", k, invoke(t, world.alice))), t
    assert sorted(sent(world)) == sorted(["fails", "no_method", "bad_params", "internal", "parts", "drop", "garbage", "slow"])
    assert one(b, "a", 9, invoke("word_stats", "cred-000000000000000000000000")) == P.refused("bad_credential")
    assert one(b, "a", 10, invoke("word_stats", None)) == P.refused("bad_credential")
    judged(b.s)


def test_a_server_not_started_or_not_initialized_is_unavailable_with_nothing_sent(world):
    configure(world, world.dir, command=["/nonexistent/mcp-server"])
    b = bench()
    assert b.ask("a", (1, invoke("word_stats", world.alice)), (2, {"op": "list"})) == \
        {1: P.refused("unavailable"), 2: P.refused("unavailable")}
    configure(world, world.dir)
    client._end_all()
    (world.dir / "mcp-init-error").write_text("1")
    assert one(b, "a", 3, invoke("word_stats", world.alice)) == P.refused("unavailable") and sent(world) == []


def test_timeout_s_is_the_executors_not_the_workers(world):
    """§9: the wait is committed at creation; a Worker's ``mcp_timeout_s`` does not change it."""
    runtime.configure({**runtime.config(), "mcp_timeout_s": 60})
    b = bench(timeout_s=1)
    import time
    t0 = time.monotonic()
    out = one(b, "a", 1, invoke("slow", world.alice, input={"s": 5}))
    assert P.uncertain_call(out) and time.monotonic() - t0 < 4


# ---- serve: expect and fixed tools ------------------------------------------------------------------------------


def test_expect_with_a_changed_tool_sends_no_call(world):
    b = bench()
    [stats] = [t for t in one(b, "a", 1, {"op": "list"})["ok"]["tools"] if t["name"] == "word_stats"]
    assert text(one(b, "a", 2, invoke("word_stats", world.alice, input={"text": "a"}, expect=stats["digest"]))) == "words: 1"
    (world.dir / "mcp-version").write_text("v2")
    out = one(b, "a", 3, invoke("word_stats", world.alice, input={"text": "a"}, expect=stats["digest"]))
    assert out["refused"]["why"] == "tool_changed" and out["refused"]["digest"].startswith("sha256:") \
        and out["refused"]["digest"] != stats["digest"]
    assert sent(world) == ["word_stats"]
    [late] = [t for t in one(b, "a", 4, {"op": "list"})["ok"]["tools"] if t["name"] == "slow"]   # on the third page
    assert P.uncertain_call(one(bench(timeout_s=1), "a", 1, invoke("slow", world.alice, input={"s": 3}, expect=late["digest"])))
    assert one(b, "a", 5, invoke("word_stats", world.alice, expect="sha256:other"))["refused"]["why"] == "tool_changed"


def test_with_fixed_tools_expect_sends_no_listing(world):
    b = bench()
    listed = {t["name"]: t["digest"] for t in one(b, "a", 1, {"op": "list"})["ok"]["tools"]}
    fixed = bench(fixed_tools=listed)
    before = methods(world).count("tools/list")
    assert text(one(fixed, "a", 1, invoke("word_stats", world.alice, input={"text": "a b"}, expect=listed["word_stats"]))) == "words: 2"
    assert one(fixed, "a", 2, invoke("word_stats", world.alice, expect="sha256:x")) == P.refused("tool_changed", digest=listed["word_stats"])
    assert one(fixed, "a", 3, invoke("gone", world.alice, expect="sha256:x")) == P.refused("tool_changed", digest=None)
    assert methods(world).count("tools/list") == before and sent(world) == ["word_stats"]
    assert one(fixed, "a", 4, {"op": "describe"})["ok"]["tools_fixed"] is True


# ---- describe ---------------------------------------------------------------------------------------------------


def test_describe_says_what_a_client_needs(world):
    b = bench(limits=Limits(effect_deadline_ms=5000, dedup_ttl_ms=6000, repeat_safe_invoke=True))
    d = one(b, "a", 1, {"op": "describe"})["ok"]
    assert d == {"server": "tools", "resource": "mcp", "list_needs_cred": True, "ends": "bound", "tools_fixed": False,
                 "effects": {"class": "nonrepeatable", "repeat_safe": ["invoke", "list"], "effect_free": ["list"], "supersedable": [],
                             "fences": ["deadline", "process_gone"], "reconcile": False, "unresolved_limit": 64,
                             "retain_results": True, "dedup_ttl_ms": 6000, "effect_deadline_ms": 5000},
                 "listing": {"list_op": "list", "operation": "invoke", "name_field": "operation", "input_field": "input",
                             "expect_field": "expect", "answer": "content", "credential": {"resource": "mcp", "field": "cred"}},
                 "timed": {"adopt_ms": 60_000},                 # mcp.md §4.1: the shared adoption setting only
                 "sizes": {"request_bytes": min(bounds.message(), bounds.state() * 2 // 3) - bounds.SMALL - bounds.result(),
                           "result_bytes": bounds.result()}}  # tool.md §4.3 (C8): no request within it is too_large
    plain = one(bench(), "a", 1, {"op": "describe"})["ok"]["effects"]
    assert plain["repeat_safe"] == ["list"] and plain["fences"] == ["process_gone"] and "effect_deadline_ms" not in plain


def test_describe_through_a_narrowed_end_names_its_tools(world):
    b = bench()
    mine = end_of(one(b, "a", 1, {"op": "narrow", "tools": ["word_stats", "fails"]}))
    assert one(b, mine, 1, {"op": "describe"})["ok"]["narrowed"] == ["fails", "word_stats"]
    assert "narrowed" not in one(b, "a", 2, {"op": "describe"})["ok"]


# ---- narrowing (protocol) ----------------------------------------------------------------------------------------


def test_a_narrowed_end_cannot_see_or_call_other_tools_and_a_narrower_one_is_never_wider(world):
    b = bench()
    mine = end_of(one(b, "a", 1, {"op": "narrow", "tools": ["word_stats", "fails"]}))
    assert [x.tools for x in b.state.narrowed] == [None, ["fails", "word_stats"]]
    assert one(b, mine, 1, invoke("internal", world.alice)) == P.refused("not_permitted")
    assert one(b, mine, 2, invoke("fails", world.alice))["ok"]["error"] is True
    narrower = end_of(one(b, mine, 3, {"op": "narrow", "tools": ["fails", "parts"]}))
    derived = end_of(one(b, narrower, 1, {"op": "derive"}))
    for e in (narrower, derived):
        assert [t["name"] for t in one(b, e, 7, {"op": "list"})["ok"]["tools"]] == ["fails"]
        assert one(b, e, 8, invoke("word_stats", world.alice)) == P.refused("not_permitted")
    b.give_back(derived)
    assert len(b.state.narrowed) == 3 and derived.dual not in b.s.incoming       # an end leaves with its channel
    judged(b.s)


def test_a_narrowed_end_is_recorded_before_any_message_can_arrive_on_it(world):
    """II.5 step 7: the new end, its record and the answer are one commit, wherever the Worker is lost."""
    def build():
        configure(world, world.tmp / f"n{next(N)}")
        b = bench()
        b.s.b, b.s.got = b, {}
        b.send("a", (1, {"op": "narrow", "tools": ["word_stats"]}))
        return b.s

    def drive(s):
        s.run()
        s.got |= {m.key: m.out for m in s.b.me.read(P.Reply, s.b.out["a"])}
        if 1 in s.got and "mine" not in s.got:
            s.got["mine"] = end_of(s.got[1])
            s.b.send(s.got["mine"], (1, {"op": "describe"}))
            s.run()
        if "mine" in s.got:
            s.got |= {("mine", m.key): m.out for m in s.b.me.read(P.Reply, s.got["mine"])}

    def holds(s):
        assert s.got[("mine", 1)]["ok"]["narrowed"] == ["word_stats"]
        judged(s)
    assert crash_everywhere(build, drive, holds) >= 2


# ---- identity ----------------------------------------------------------------------------------------------------


def test_a_renewed_reference_of_the_same_principal_is_the_same_call_another_principals_a_conflict(world):
    b = bench()
    first = one(b, "a", 1, invoke("word_stats", world.alice, input={"text": "a"}))
    assert one(b, "a", 1, invoke("word_stats", world.alice2, input={"text": "a"})) == first
    assert one(b, "a", 1, invoke("word_stats", world.bob, input={"text": "a"})) == P.refused("conflict")
    assert sent(world) == ["word_stats"]
    [row] = Ledger(world.ledger["effect_ledger"], world.ledger["system_namespace"]).rows()
    assert row["identity"]["target"]["principal"] == "alice" and row["identity"]["target"]["scope"] == "use"
    again = bench()         # the state from before the call, restored: the ledger knows it, by principal
    assert P.uncertain_call(one(again, "a", 1, invoke("word_stats", world.alice2, input={"text": "a"})))
    assert "ok" in one(bench(), "a", 1, invoke("word_stats", world.bob, input={"text": "a"}))
    assert sent(world) == ["word_stats", "word_stats"]


# ---- serve: a Worker lost after each commit ----------------------------------------------------------------------


@pytest.mark.parametrize("effect", ["nonrepeatable", "deduplicated"])
def test_a_worker_lost_after_every_commit_of_list_and_invoke(world, effect):
    """II.5 item 10: one answer per key, the tool run at most once (``nonrepeatable``) or under one key
    (``deduplicated``), every outcome the same or ``uncertain`` with its call's name."""
    def build():
        configure(world, world.tmp / f"c{next(N)}")
        path = Path(f"{world.ledger['effect_ledger']}.{next(N)}")
        effects_admin.create(path, world.ledger["system_namespace"])
        runtime.configure({**runtime.config(), "effect_ledger": str(path)})
        b = bench(effect=effect, limits=Limits(dedup_ttl_ms=60_000))
        b.s.b, b.s.got, b.s.w = b, {}, SimpleNamespace(dir=world.dir)
        b.send("a", (1, {"op": "list", "limit": 2}), (2, invoke("word_stats", world.alice, input={"text": "a b"})))
        return b.s

    def drive(s):
        s.run()
        s.got |= {m.key: m.out for m in s.b.me.read(P.Reply, s.b.out["a"])}

    def holds(s):
        assert set(s.got) == {1, 2}
        assert "ok" in s.got[1] or P.uncertain_call(s.got[1])
        assert s.got[2] == P.ok({"content": [{"type": "text", "text": "words: 2"}], "error": False}) or P.uncertain_call(s.got[2])
        keys = [e["key"] for e in log(s.w, "mcp.log")]
        assert len(keys) <= 1 if effect == "nonrepeatable" else len(set(keys)) <= 1
        judged(s)
    assert crash_everywhere(build, drive, holds) >= 3


def test_an_unknown_list_is_closed_not_happened_with_no_effect(world):
    """§6: ``list`` is effect-free; a Worker lost after its reservation leaves it ``uncertain``, and it is closed with
    basis ``no_effect``."""
    def left(own):
        job = Job(own.a, 1, {"op": "list"})
        call = effects.Call(Mcp(), McpState(server="tools"), job, "nonrepeatable", [1, 0])
        call.reserve()
        return McpState(server="tools", narrowed=[Bound(own.a)], record=[Kept(job, St.INTENT, call_id=call.call_id, made=[1, 0])])
    b = bench(left)
    cid = b.state.record[0].call_id
    assert one(b, "a", 1, {"op": "list"}) == P.uncertain(cid)
    out = one(b, "a", 2, {"op": "check_effect", "call_id": cid, "disposition": "not_happened"})["ok"]
    assert out["allowed"] is True and out["basis"] == "no_effect"
    assert one(b, "a", 3, {"op": "record_resolution", "call_id": cid,
                           "resolution": {"resolution_id": "r", "disposition": "not_happened", "by": "alice"}}) == P.ok({"recorded": "r"})


def test_an_invoke_is_superseded_only_where_the_definition_says_so(world):
    """§6: fenced (a stdio server's process ended), a later call through the same end with the same operation, input,
    principal and scope, whose result is no failure; and only with ``supersedable_invoke``."""
    for says in (False, True):
        configure(world, world.tmp / f"s{says}")
        fresh_ledger(world)
        b = bench(timeout_s=2, limits=Limits(supersedable_invoke=says))
        cid = P.uncertain_call(one(b, "a", 1, invoke("drop", world.alice, input={"n": 1})))
        assert one(b, "a", 2, invoke("drop", world.alice, input={"n": 2}))  # another input: covers nothing
        (world.dir / "mcp-no-drop").write_text("1")
        got3 = one(b, "a", 3, invoke("drop", world.alice, input={"n": 1}))
        assert got3.get("ok", {}).get("error") is False, got3
        [later] = [k.call_id for k in b.state.record if k.job.key == 3]
        out = one(b, "a", 4, {"op": "check_effect", "call_id": cid, "disposition": "superseded", "by": later})
        assert "ok" in out, out
        out = out["ok"]
        assert out["fenced"] == "process_gone"
        assert (out["allowed"], out.get("why")) == ((True, None) if says else (False, "not_superseding"))


def test_stop_is_ended_by_ending_after_serve_has_answered_what_was_read(world):
    b = managed(timeout_s=2)
    b.send("a", (1, invoke("word_stats", world.alice, input={"text": "a b"})))
    b.send("m", P.Stop())
    b.s.run()
    assert steps(b.s) == ["SERVE", "ENDING", "ENDED"] and gone(b)
    assert [m.key for m in b.me.read(P.Reply, b.out["a"])] == [1]
    last = b.commits[-1]
    assert [type(x).__name__ for x in last] == ["Term"]     # ENDED: its activation's one step


# ---- mcp.md §II.9: its own states, the adoption Wait, ending, timeout_s, requests from the server ----------------


@pytest.fixture
def clock(monkeypatch):
    """The Workers' clock (``timing.clock``): the system's time, from 1 000 000 ms."""
    from entelia_std import timing
    at = {"b": None}
    monkeypatch.setattr(timing, "clock", lambda: 1_000_000 + (at["b"].s.time if at["b"] is not None else 0))
    return at


def orphan(world, b) -> str:
    """An ``invoke`` that may have run (the server ended after it), whose caller then gave its end back: an orphan."""
    cid = P.uncertain_call(one(b, "a", 1, invoke("drop", world.alice)))
    assert cid
    b.give_back("a")
    return cid


def operator_says(world, cid: str) -> None:
    Ledger(world.ledger["effect_ledger"], world.ledger["system_namespace"]).resolve(cid, {
        "resolution_id": "op-1", "call_id": cid, "disposition": "happened", "by": "operator", "at": 1,
        "basis": "statement", "retry": "none"})


def test_mcp_states_are_its_own():
    """change 1: every state ``McpState.step`` names is a function of ``Mcp`` itself."""
    own = {k[1]: name for k, name in Mcp._table.items() if k[0] == "state"}
    assert sorted(own) == sorted(["SERVE", "RECOVER", "ADOPT", "ENDING", "ENDED"])
    assert all(name in vars(Mcp) for name in own.values()) and Mcp.control_field == "step" and McpState().step == "SERVE"
    assert not hasattr(Mcp, "after_serving")


def test_adoption_wait_is_kept_by_adopt_and_given_back_when_no_orphan_is_left(world, clock):
    """change 1: ``ADOPT`` keeps a ``std.wait`` for the next look at an orphan; once the operator's resolution is
    adopted and no orphan is left, ``ADOPT`` gives the Wait's end back (it ends with no ``woke``)."""
    b = clock["b"] = bench()
    cid = orphan(world, b)
    [w] = b.state.waits
    assert w.id == "adopt:1" and w.until_ms == b.state.adopt_next and len(b.s.named("std.wait")) == 1
    assert "it" not in b.s.rested_at                                      # no hint: the Wait wakes it
    late = lambda n: not b.s.context(n).closed()     # noqa: E731  # a slow Worker: the Wait has not woken yet
    b.s.sleeping = lambda n: n in b.s.named("std.wait") and late(n)
    operator_says(world, cid)
    b.s.time = w.until_ms - 1_000_000
    assert one(b, "b", 1, {"op": "describe"}) == P.refused("unbound")    # any message wakes it: this activation adopts
    assert [k for k in b.state.record if k.st is St.UNCERTAIN] == [] and b.state.waits == []
    assert b.s.named("std.wait") == [] and b.s.sent(P.Woke) == [] and "ADOPT" in steps(b.s)
    judged(b.s)


def test_ending_with_a_live_adoption_wait_gives_it_back_before_every_end(world, clock):
    """change 2: after ``Stop``, ``ENDING`` gives back the live adoption Wait in one commit, then every end; the Wait
    ends with no ``woke``; the orphan stays in the ledger for the operator."""
    from entelia.wire import Xfer
    b = clock["b"] = managed()
    cid = orphan(world, b)
    [w] = b.state.waits
    b.send("m", P.Stop())
    b.s.run()
    assert b.s.named("std.mcp") == [] and {b.own["b"], b.own["m"]} <= b.me.endpoints
    assert b.s.named("std.wait") == [] and b.s.sent(P.Woke) == []
    given = {x.ep: i for i, (name, _, done) in enumerate(b.s.journal) if name == "it" for x in done if isinstance(x, Xfer)}
    assert given[w.ep] < given[b.own["m"]]
    assert steps(b.s)[-2:] == ["ENDING", "ENDED"]
    assert Ledger(world.ledger["effect_ledger"], world.ledger["system_namespace"]).row(cid)["resolution"] is None
    judged(b.s)


def test_creation_with_timeout_s_above_300_is_refused():
    """change 3: one request's wait stays inside an activation's budget: ``timeout_s`` is 1..300."""
    from entelia import initialization
    m = Mcp()
    assert m.check(None, McpState(timeout_s=300)) and not m.check(None, McpState(timeout_s=301))
    assert not m.check(None, McpState(timeout_s=0))
    schema = Mcp.descriptor()["params"]["timeout_s"]
    initialization.check(schema, 300)
    with pytest.raises(initialization.InitError):
        initialization.check(schema, 301)


def test_a_server_ping_during_a_call_is_answered_and_the_call_completes(world):
    """change 4: a ``ping`` the server sends while the client waits for ``tools/call`` (with the call's own id) is
    answered with an empty result, never taken for the response, and the call completes."""
    b = bench(timeout_s=5)
    out = one(b, "a", 1, invoke("ping_me", world.alice))
    got = json.loads(text(out))
    assert out["ok"]["error"] is False and set(got) == {"jsonrpc", "id", "result"} and got["result"] == {}
    judged(b.s)


def test_a_sampling_request_from_the_server_is_refused_with_method_not_found(world):
    """change 4: a request the client offers no capability for is answered with -32601; the call completes."""
    b = bench(timeout_s=5)
    out = one(b, "a", 1, invoke("sample_me", world.alice))
    got = json.loads(text(out))
    assert out["ok"]["error"] is False and got["error"]["code"] == -32601 and "result" not in got
    judged(b.s)
