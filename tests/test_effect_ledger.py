"""The effect ledger by itself (proposals/external-effects.md X1, X2, X7, C-b, C-e–C-g): reservation
by real processes, killed at the points that matter; completeness; recovery; retention.

Each mechanism's test also runs once without the mechanism, and then has to see the violation."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from entelia_core.configurator import ConfiguratorState
from entelia_std import effects, effects_admin, process, runtime
from entelia_std.effects import Ledger, NeverAgain, Unusable
from entelia_std.jcs import jcs, sha256
from entelia_std.record import St
from fixtures.effect_process import END, call, entry, job, state, tool

HERE = Path(__file__).resolve().parent


def start(settings: dict, tmp_path: Path, **a) -> subprocess.Popen:
    given = {"ledger": settings["effect_ledger"], "ns": settings["system_namespace"], "service": str(tmp_path / "service"), **a}
    return subprocess.Popen([sys.executable, "-m", "fixtures.effect_process", json.dumps(given)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(HERE)})


def executed(tmp_path: Path) -> list[str]:
    return (tmp_path / "service").read_text().split() if (tmp_path / "service").exists() else []


def held(settings: dict) -> Ledger:
    return Ledger(settings["effect_ledger"], settings["system_namespace"])


def refused(f) -> str:
    with pytest.raises(Unusable) as e:
        f()
    return e.value.why


# ---- X1: the identity ------------------------------------------------------------------------------------


def test_jcs_is_rfc_8785():
    """The RFC's own example (§3.2.3), keys by UTF-16 code units, numbers as ECMAScript writes them."""
    value = {"numbers": [333333333.33333329, 1E30, 4.50, 2e-3, 0.000000000000000000000000001],
             "string": "\u20ac$" + chr(0x0f) + "\nA'B" + '"' + "\\\\" + '"/', "literals": [None, True, False]}
    assert jcs(value) == (r'{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],'
                          r'"string":"' + "\u20ac" + r"$\u000f\nA'B" + r'\"\\\\\"/"}')
    assert jcs({"\U0001f600": 1, "דּ": 2, "1": 3}) == '{"1":3,"\U0001f600":1,"דּ":2}'  # surrogates before U+FB33
    for x in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            jcs(x)


def test_ef08_another_system_target_caller_or_request_is_another_call(effect_ledger):
    """EF-08, and D1's root: the same ``(end, κ)`` with another request is another ``call_id``."""
    base = {"ns": "ns-1", "tool": "t", "end": END, "key": 1, "op": "add", "target": {"url": "a"}, "req": {"op": "add"}}
    ids = {sha256(effects.identity(**{**base, **other})) for other in (
        {}, {"ns": "ns-2"}, {"target": {"url": "b"}}, {"end": {**END, "sign": "-"}}, {"tool": "u"}, {"key": 2},
        {"req": {"op": "add", "n": 1}})}
    assert len(ids) == 7
    assert sha256(effects.identity(**base)) == sha256(effects.identity(**json.loads(json.dumps(base))))


# ---- X2: one reservation ---------------------------------------------------------------------------------


@pytest.mark.parametrize("broken", [False, True])
def test_ef01_two_processes_reserve_one_call(effect_ledger, tmp_path, broken):
    """EF-01: the same calls reserved by four processes at once: each starts at most once."""
    go, keys = tmp_path / "go", range(5)
    ps = [start(effect_ledger, tmp_path, key=k, go=str(go), broken=broken) for k in keys for _ in range(4)]
    go.touch()
    said = [p.communicate(timeout=60) for p in ps]
    assert all(p.returncode == 0 for p in ps), said
    done = executed(tmp_path)
    if broken:
        return_count = len(done)
        assert return_count == 20  # without the rule every process invokes: the test can fail
    else:
        assert len(done) == len(set(done)) == 5 and sum("never_again" in out for out, _ in said) == 15


@pytest.mark.parametrize("crash, ran", [("reserved", 0), ("called", 1)])
def test_ef02_ef03_a_worker_killed_around_the_call_is_never_repeated(effect_ledger, tmp_path, crash, ran):
    """EF-02, EF-03: killed after the reservation, or right after the external success. The row
    survives without an end; nothing invokes it again; the next commit tells ``uncertain``."""
    p = start(effect_ledger, tmp_path, key=1, crash=crash)
    p.communicate(timeout=60)
    assert p.returncode == -9 and len(executed(tmp_path)) == ran
    c = call(1, commit=(9, 1))
    row = held(effect_ledger).row(c.call_id)
    assert row["state"] == "reserved" and [a["outcome"] for a in row["attempts"]] == [None]
    with pytest.raises(NeverAgain):
        c.reserve()
    c.unsettled([9, 1])
    row = held(effect_ledger).row(c.call_id)
    assert row["results"] == [["uncertain", 9, 1]] and row["attempts"][0]["outcome"] == "lost"
    assert "never_started" not in row and row["state"] == "reserved"  # it claims no more than is known


def test_the_classes_in_the_ledger(effect_ledger, monkeypatch):
    """C-f: every ``idempotent`` attempt is recorded; a ``nonrepeatable`` second attempt is impossible;
    EF-09: a ``deduplicated`` one only within ``dedup_ttl_ms``, and never without a declared one."""
    ok = {"ok": 1}
    for _ in range(3):
        c = call(1, "idempotent")
        c.reserve()
        c.run(lambda: ok, [7, 1])
    assert [a["outcome"] for a in held(effect_ledger).row(c.call_id)["attempts"]] == ["finished"] * 3
    c = call(2, "nonrepeatable")
    c.reserve()
    c.run(lambda: ok, [7, 2])
    with pytest.raises(NeverAgain):
        call(2, "nonrepeatable", commit=(8, 1)).reserve()
    c = call(3, "deduplicated", dedup_ttl_ms=1000)
    c.reserve()
    call(3, "deduplicated", dedup_ttl_ms=1000).reserve()
    now = effects.now_ms()
    monkeypatch.setattr(effects, "now_ms", lambda: now + 1500)
    with pytest.raises(NeverAgain):
        call(3, "deduplicated", dedup_ttl_ms=1000).reserve()
    call(4, "deduplicated").reserve()
    with pytest.raises(NeverAgain):
        call(4, "deduplicated").reserve()


def test_the_fence_is_checked_in_the_reservation(effect_ledger):
    c, ledger = call(1), held(effect_ledger)
    effects_admin.fence(ledger, "op", "restore")
    assert refused(c.reserve) == "fenced" and ledger.row(c.call_id) is None
    assert refused(c.unfenced) == "fenced"
    effects_admin.unfence(ledger, "op")
    c.reserve()


# ---- X2, C-b: complete, or not used -----------------------------------------------------------------------


def test_ef06_missing_foreign_damaged_or_stale_is_refused_and_nothing_is_made(effect_ledger, tmp_path):
    path = Path(effect_ledger["effect_ledger"])
    call(1).reserve()
    bound = held(effect_ledger).meta()["ledger_id"]
    good, good_head = path.read_bytes(), effects.head_path(path).read_bytes()

    def put(data: bytes, head: bytes = good_head) -> None:  # a new file each time, as a restore makes one
        for p, d in ((path, data), (effects.head_path(path), head)):
            p.unlink(missing_ok=True)
            p.write_bytes(d)

    # missing: refused, and still missing
    path.unlink()
    assert refused(lambda: call(2)) == "ledger_unavailable" and not path.exists()
    # no setting names one
    runtime.configure({})
    assert refused(lambda: call(2)) == "ledger_unavailable"
    runtime.configure(effect_ledger)
    # another system's
    put(good)
    assert refused(lambda: Ledger(path, "ns-other").usable()) == "ledger_unavailable"
    # another ledger than the Tool is bound to: an empty new one is no safety
    other = tmp_path / "other.sqlite"
    effects_admin.create(other, effect_ledger["system_namespace"])
    put(other.read_bytes(), effects.head_path(other).read_bytes())
    assert refused(lambda: call(2, s=state(bound, 0))) == "ledger_unavailable"
    # damaged: a row changed behind the chain, a row removed, bytes overwritten
    for sql in ("UPDATE reservations SET class = 'idempotent'", "DELETE FROM attempts", "DELETE FROM reservations",
                "UPDATE log SET digest = 'x' WHERE seq = 2", "DELETE FROM log WHERE seq = 1"):
        put(good)
        db = sqlite3.connect(path)
        assert db.execute(sql).rowcount == 1
        db.commit()
        db.close()
        assert refused(lambda: held(effect_ledger).usable()) == "ledger_unavailable", sql
    put(good[:100] + os.urandom(len(good) - 100))
    assert refused(lambda: held(effect_ledger).usable()) == "ledger_unavailable"
    # below what the Tool has committed
    put(good)
    assert refused(lambda: call(2, s=state(bound, 99))) == "ledger_unavailable"
    # without its head file nothing proves it complete
    effects.head_path(path).unlink()
    assert refused(lambda: held(effect_ledger).usable()) == "ledger_incomplete"
    put(good)
    assert held(effect_ledger).usable(bound, 2) == bound  # and the good one is accepted again


def test_cb_a_reservation_lost_before_its_commit_is_detected(effect_ledger, tmp_path):
    """C-b: reserved, invoked, and lost with a ledger put back to the Tool's committed ``ledger_seq``:
    the watermark sees nothing, the head file does."""
    path = Path(effect_ledger["effect_ledger"])
    c = call(1)
    s = state(c.ledger_id, c.reserve())
    c.run(lambda: {"ok": 1}, [7, 1])
    call(2, s=s).reserve()  # anything: so that copy's end is sealed
    s.ledger_seq = held(effect_ledger).meta()["seq"]
    copy = path.read_bytes()
    p = start(effect_ledger, tmp_path, key=3, crash="called")
    p.communicate(timeout=60)
    assert len(executed(tmp_path)) == 1
    path.unlink()
    path.write_bytes(copy)
    db = effects.connect(path)
    assert effects.chain_head(db)[0] >= s.ledger_seq and effects.problem(db) is None  # X2's checks pass
    db.close()
    assert refused(lambda: call(3, s=s)) == "ledger_incomplete"
    with pytest.raises(Unusable):
        held(effect_ledger).row(c.call_id)


@pytest.mark.parametrize("at", ["head_written", "committed", "sealed"])
def test_a_crash_at_any_point_of_a_write_leaves_a_usable_ledger(effect_ledger, tmp_path, at):
    """The head file is written before the commit and again after it: a process killed in between
    (``os._exit`` at that very point) leaves a ledger that ends where its head file says."""
    code = f"""
import os, sys
from entelia_std import effects, runtime
from fixtures.effect_process import call
runtime.configure({effect_ledger!r})
c = call(1)
write, n = effects.write_head, [0]
def stop(path, head, following):
    n[0] += 1
    if {at!r} == "committed" and n[0] == 2: os._exit(3)
    write(path, head, following)
    if {at!r} == "head_written" and n[0] == 1 or {at!r} == "sealed" and n[0] == 2: os._exit(3)
effects.write_head = stop
c.reserve()
"""
    p = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(HERE)}, timeout=60)
    assert p.returncode == 3
    row = held(effect_ledger).row(call(1).call_id)
    assert (row is None) == (at == "head_written")
    if row is None:
        call(1).reserve()
    else:
        with pytest.raises(NeverAgain):
            call(1).reserve()


# ---- C-g -----------------------------------------------------------------------------------------------------


def test_cg_bodies_bounded_or_not_kept(effect_ledger, caplog):
    """``retain_results = False`` stores no body, only its digest; a body over 64 KiB neither; none is
    logged."""
    def row(key, out, **declared):
        c = call(key, **declared)
        c.reserve()
        c.run(lambda: out, [7, 1])
        return held(effect_ledger).row(c.call_id)

    private = {"ok": {"text": "private-result"}}
    kept = row(1, private)
    assert json.loads(kept["body"]) == private and kept["result"]["digest"] == sha256(private)
    digest = row(2, private, retain_results=False)
    assert digest["body"] is None and digest["result"] == kept["result"]
    big = row(3, {"ok": "x" * (65 << 10)})
    assert big["body"] is None and big["result"]["size"] > 64 << 10
    assert "private-result" not in caplog.text
    ledger2 = Path(effect_ledger["effect_ledger"])
    assert ledger2.read_bytes().count(b"private-result") == 1
    assert oct(ledger2.stat().st_mode & 0o777) == "0o600"


# ---- recovery and retention, against a stand-in for the Engine ---------------------------------------------------


class FakeEngine:
    """The Engine as ``effects_admin`` reads it: outcomes by commit, a horizon, snapshots."""

    def __init__(self, outcomes=None, horizon=0, length=100, states=None) -> None:
        self.outcomes, self.horizon, self.length = outcomes or {}, horizon, length
        self.states = states or (lambda prefix: {"executors": {}, "channels": {}})

    def point(self):
        return {"generation": 3, "journal_length": self.length, "horizon": self.horizon}

    def snapshot(self, prefix):
        return self.states(prefix)

    def outcome(self, x, n):
        status, record = self.outcomes.get((x, n), ("not_applied", None))
        return {"status": status, "record": record, "generation": 1}


def typed(type_: str, s: dict) -> list:
    from entelia import codec
    return codec.typed(type_, s).to_json()


def tool_at(ledger_id: str, seq: int, record=(), low=None, ns="") -> dict:
    """A snapshot with one Tool (``local``) holding ``END``."""
    return {"executors": {"local": {"data": typed("test.tool", {"record": list(record), "low": low or {},
                                                                "ledger_id": ledger_id, "ledger_seq": seq})},
                          "conf": {"data": typed("std.configurator", {"format": ConfiguratorState().format, "namespace": ns})}},
            "channels": {"init:1": {"+": {"owner": "local"}, "-": {"owner": "x"}}}}


def test_a_new_ledger_only_where_nothing_can_be_missing(effect_ledger, tmp_path):
    ns, path = effect_ledger["system_namespace"], tmp_path / "new.sqlite"
    intent = entry(1, made=[1, 1], call_id="c")
    for snap in (tool_at("", 0, [intent], ns=ns), tool_at("led-old", 4, ns=ns), tool_at("", 0)):
        with pytest.raises(effects_admin.Refused):
            effects_admin.init(path, None, snap)
        assert not path.exists()
    assert effects_admin.init(path, None, tool_at("", 0, ns=ns))["namespace"] == ns
    with pytest.raises(effects_admin.Refused):  # never over another
        effects_admin.init(path, None, tool_at("", 0, ns=ns))


def test_recovery_from_a_gap_is_decided_and_accounted(effect_ledger, tmp_path):
    """C-b: a backup set is taken fenced; its copy is not usable by being put in place; ``recover``
    records its author, blocks the intents open now and leaves the ledger fenced; what may have
    been lost stays ``unknown``."""
    path, ledger, engine = Path(effect_ledger["effect_ledger"]), held(effect_ledger), FakeEngine()
    s = state(ledger.usable())
    s.ledger_seq = call(1, s=s).reserve()
    copy = tmp_path / "backup.sqlite"
    with pytest.raises(effects_admin.Refused):  # not fenced
        effects_admin.backup(ledger, engine, copy, "op")
    effects_admin.fence(ledger, "op", "backup")
    range_ = effects_admin.backup(ledger, engine, copy, "op")
    assert range_["journal_length"] == 100 and range_["seq"] == ledger.meta()["seq"]
    effects_admin.unfence(ledger, "op")
    late = call(2, s=s)
    s.ledger_seq = late.reserve()  # after the backup: lost below
    ledger.close()
    path.unlink()
    shutil.copy(copy, path)
    assert refused(lambda: held(effect_ledger).usable(fenced=False)) == "ledger_incomplete"
    open_ = entry(2, made=[7, 1], call_id=late.call_id)
    engine = FakeEngine(states=lambda p: tool_at(s.ledger_id, s.ledger_seq, [open_], ns=ledger.ns))
    with pytest.raises(effects_admin.Refused):  # the file in place proves nothing by itself
        effects_admin.recover(path, path, engine, "op", "disk lost", accept_gap=False)
    out = effects_admin.recover(path, copy, engine, "op", "disk lost", accept_gap=False)
    assert out["open_intents_blocked"] == [late.call_id] and out["gap"]["by"] == "op"
    now = held(effect_ledger)
    assert refused(now.usable) == "fenced" and now.meta()["seq"] > s.ledger_seq
    lost = entry(9, st=St.DONE, out={"ok": 1}, made=[7, 9], call_id="made-after-the-backup")
    said = effects_admin.report(now, FakeEngine(states=lambda p: tool_at(s.ledger_id, s.ledger_seq, [open_, lost], ns=ledger.ns)))
    assert [(e["call_id"], e["effect"]) for e in said["unknown_in_gaps"]] == [("made-after-the-backup", "unknown")]
    assert now.row(late.call_id)["intents"] == [[7, 1]]  # the commit the state names
    assert late.call_id in [e["call_id"] for e in said["effects"]] and said["gaps"] == [out["gap"]]
    effects_admin.unfence(now, "op")
    with pytest.raises(NeverAgain):
        call(2, s=s).reserve()
    assert effects_admin.provenance(now.row(late.call_id), engine)["effect"] == "unknown"
    call(3, s=s).reserve()  # and it goes on


def test_an_effect_already_told_uncertain_can_still_be_settled_after_its_row_was_lost(effect_ledger):
    path, ledger = Path(effect_ledger["effect_ledger"]), held(effect_ledger)
    s = state(ledger.usable())
    c = call(1, s=s)
    ns = ledger.ns
    ledger.close()
    told = entry(1, st=St.UNCERTAIN, made=[7, 1], call_id=c.call_id)
    engine = FakeEngine(states=lambda p: tool_at(s.ledger_id, 1, [told], ns=ns))
    out = effects_admin.recover(path, None, engine, "op", "disk lost", accept_gap=True)
    assert out["open_intents_blocked"] == []
    now = held(effect_ledger)
    effects_admin.unfence(now, "op")
    row = now.row(c.call_id)
    assert effects.check(None, None, row, "happened", None) == {"allowed": True, "basis": "statement", "fenced": None}
    assert effects.check(None, None, row, "not_happened", "seen")["why"] == "may_still_complete"
    with pytest.raises(NeverAgain):
        call(1, s=s).reserve()


def test_ef10_ce_retention(effect_ledger, monkeypatch):
    """EF-10, C-e: past the audit period and the horizon a row goes; one that a backup's range, an
    open intent or a key still to come could execute again stays, however old; so do unresolved ones."""
    ledger, s = held(effect_ledger), state(held(effect_ledger).usable())

    def finished(key, n, what="done"):
        c = call(key, s=s, commit=(1, n))
        c.reserve()
        c.run(lambda: {"ok": key} if what == "done" else {"uncertain": None}, [1, n])
        return c.call_id

    old, kept, unsure = finished(1, 1), finished(2, 2), finished(3, 3, "uncertain")
    later = finished(4, 4)
    now = effects.now_ms()
    monkeypatch.setattr(effects_admin, "now_ms", lambda: now + 91 * 86_400_000)
    outcomes = {(1, 1): ("applied", 10), (1, 2): ("applied", 11), (1, 3): ("applied", 12), (1, 4): ("applied", 60)}
    done = [entry(1, st=St.DONE, out={"ok": 1})]  # 2 neither recorded nor released: it may come again
    engine = FakeEngine(outcomes, horizon=50, states=lambda p: tool_at(s.ledger_id, 0, done))
    present = lambda: {r["call_id"] for r in ledger.rows()}  # noqa: E731
    assert effects_admin.prune(ledger, FakeEngine(outcomes, horizon=0))["removed"] == 0  # nothing forgotten
    effects_admin.fence(ledger, "op", "b")
    range_ = effects_admin.backup(ledger, FakeEngine(outcomes, horizon=5), Path(f"{ledger.path}.b"), "op")
    assert effects_admin.prune(ledger, engine)["removed"] == 0  # 91 days old, and in a backup's reach
    effects_admin.drop_backup(ledger, range_["id"], "op")
    assert effects_admin.prune(ledger, engine, audit_days=120)["removed"] == 0
    assert effects_admin.prune(ledger, engine)["removed"] == 1
    assert present() == {kept, unsure, later} and old not in present()
    below = lambda k: FakeEngine(outcomes, horizon=50, states=lambda p: tool_at(s.ledger_id, 0, done, {json.dumps(END): k}))  # noqa: E731
    assert effects_admin.prune(ledger, below(2))["removed"] == 0  # key 2 may still come
    assert effects_admin.prune(ledger, below(5))["removed"] == 1 and present() == {unsure, later}  # released: never again
    assert effects.problem(effects.connect(ledger.path)) is None
    assert held(effect_ledger).usable(s.ledger_id, 0, fenced=False)  # the new chain verifies


def test_provenance_is_by_the_commits_never_by_a_missing_record(effect_ledger):
    """X3, C-d, EF-04: intent, effect and result apart. A record missing from every state changes
    nothing; a commit beyond retention is ``unknown``; an intent kept while its result was rolled
    back is reported so."""
    ledger = held(effect_ledger)

    def row(key, intent, result):
        c = call(key, commit=(key, 1))
        c.reserve()
        c.run(lambda: {"ok": key}, [key, 2])
        engine.outcomes.update({(key, 1): (intent, 1), (key, 2): (result, 2)})
        return ledger.row(c.call_id)

    engine = FakeEngine()
    p = lambda *a: effects_admin.provenance(row(*a), engine)  # noqa: E731
    assert p(1, "applied", "applied") == {"intent": "applied", "effect": "finished", "result": "applied"}
    assert p(2, "rolled_back", "rolled_back") == {"intent": "rolled_back", "effect": "finished", "result": "rolled_back"}
    assert p(3, "applied", "rolled_back") == {"intent": "applied", "effect": "finished", "result": "rolled_back"}
    assert p(4, "beyond_retention", "beyond_retention") == {"intent": "unknown", "effect": "finished", "result": "unknown"}
    told = effects_admin.reconcile(ledger, engine)
    ids = [r["call_id"] for r in ledger.rows()]
    assert (told["abandoned"], told["unknown"], told["result_rolled_back"]) == ([ids[1]], [ids[3]], [ids[2]])
    shown = effects_admin.report(ledger, engine)["effects"]
    assert [e["call_id"] for e in shown] == ids[1:]  # the normal one is not among those to look at


def test_a_subagents_effect_is_its_sessions_by_the_helpers_end_chain():
    """user-api.md ``effects_abandoned``: an effect is the session's by the end its call came through. The holder of
    that end's other side acts for the session when it is the session's ``U``, a conversation's target, or a subagent
    made through the session's agents provider for one of those, at any depth: the other side of the end its parent
    Agent keeps for it (``helpers[id].end``). An Agent outside every session, and its helpers, act for none."""
    def end(k: int, sign: str = "+") -> dict:
        return {"chan": {"init": k}, "sign": sign}

    def agent(helpers: dict) -> dict:
        return {"data": typed("std.agent", {"helpers": {h: {"status": "WORKING", "end": end(k)} for h, k in helpers.items()}})}

    snap = {"executors": {"u": {"data": typed("std.session", {"session": "s1", "conversations": {"c1": {"end": end(1)}}})},
                          "target": agent({"h1": 2}), "child": agent({"h2": 3}), "grandchild": agent({}),
                          "stranger": agent({"h3": 4}), "its_child": agent({}), "workspace": {"data": typed("test.tool", {})}},
            "channels": {"init:1": {"+": {"owner": "u"}, "-": {"owner": "target"}},
                         "init:2": {"+": {"owner": "target"}, "-": {"owner": "child"}},
                         "init:3": {"+": {"owner": "child"}, "-": {"owner": "grandchild"}},
                         "init:4": {"+": {"owner": "stranger"}, "-": {"owner": "its_child"}},
                         **{f"init:{k}": {"+": {"owner": "workspace"}, "-": {"owner": o}}
                            for k, o in ((10, "target"), (11, "child"), (12, "grandchild"), (13, "its_child"))}}}
    acting = effects_admin.acting_for(snap)
    assert acting == {"u": "s1", "target": "s1", "child": "s1", "grandchild": "s1"}
    of = lambda k: effects_admin.session_of(snap, acting, {"identity": {"end": end(k)}})  # noqa: E731
    assert [of(k) for k in (10, 11, 12, 13)] == ["s1", "s1", "s1", None]


# ---- C-a: what allows ``not_happened`` ------------------------------------------------------------------------------


def test_ca_not_happened_needs_evidence_of_the_backend(effect_ledger, tmp_path, monkeypatch):
    """C-a, EF-11, tool.md §5, §6: a Worker killed while the remote call goes on, a client's timeout, a row ``failed``:
    none allows it. A passed declared deadline and a gone process are fences only: with them the caller's inspection
    (``inspected``) allows it, never the fence alone. A service's own check allows it at once."""
    ledger = held(effect_ledger)
    p = start(effect_ledger, tmp_path, key=1, crash="called")
    p.communicate(timeout=60)
    c = call(1, commit=(9, 1))
    c.unsettled([9, 1])
    check = lambda t, cid, d="not_happened", ev="looked": effects.check(t, state(), ledger.seen(cid), d, ev)  # noqa: E731
    remote = tool()
    assert check(remote, c.call_id) == {"allowed": False, "why": "may_still_complete", "fenced": None}
    failed = call(2, client_wait_ms=10, effect_deadline_ms=60_000)
    failed.reserve()
    with pytest.raises(TimeoutError):
        failed.run(lambda: (_ for _ in ()).throw(TimeoutError()), [7, 1])
    failed.told("uncertain", [7, 1])
    assert ledger.row(failed.call_id)["state"] == "failed"
    assert check(remote, failed.call_id)["why"] == "may_still_complete"
    now = effects.now_ms()
    monkeypatch.setattr(effects, "now_ms", lambda: now + 61_000)
    assert check(remote, failed.call_id, ev=None) == {"allowed": False, "why": "evidence_required", "fenced": "deadline"}
    assert check(remote, failed.call_id) == {"allowed": True, "basis": "inspected", "fenced": "deadline"}
    assert check(remote, c.call_id)["why"] == "may_still_complete"  # it declares none
    for found, want in (("not_happened", {"allowed": True, "basis": "reconciled"}), ("unknown", None),
                        ("happened", {"allowed": False, "why": "contradicted"})):
        got = check(tool(reconcile=lambda s, cid, row, found=found: found), c.call_id)
        assert got == {**(want or {"allowed": False, "why": "may_still_complete"}), "fenced": None}
    # a local process tree proven gone, and the resource looked at
    local = tool(gone=lambda s, row: True)
    assert check(local, c.call_id, ev=None) == {"allowed": False, "why": "evidence_required", "fenced": "process_gone"}
    assert check(local, c.call_id) == {"allowed": True, "basis": "inspected", "fenced": "process_gone"}
    assert check(tool(gone=lambda s, row: None), c.call_id)["why"] == "may_still_complete"


def test_a_process_is_known_by_its_identity():
    p = subprocess.Popen(["sleep", "30"])
    owner = {**process.me(), "pid": p.pid, "id": process.process_identity(p.pid)}
    assert process.gone(owner) is False
    assert process.gone({**owner, "id": "another start"}) is True  # the pid reused
    assert process.gone({**owner, "host": "elsewhere"}) is None and process.gone({**owner, "pidns": "x"}) is None
    p.kill()
    assert process.gone(owner) in (True, False)  # dying
    p.wait()
    assert process.gone(owner) is True


@pytest.mark.bounds
def test_ef10_a_hundred_thousand_calls_with_forget_stay_bounded(effect_ledger, monkeypatch):
    """EF-10: 100 000 calls in ten rounds, each a day on, the Engine's horizon following and an audit
    period of two days: the settled rows go, the 20 unresolved ones stay, the file stays bounded.
    (Syncing to disk is off: durability is the crash tests' subject.)"""
    monkeypatch.setattr(os, "fsync", lambda fd: None)
    real = effects.connect

    def fast(path):
        db = real(path)
        db.execute("PRAGMA synchronous=OFF")
        return db
    monkeypatch.setattr(effects, "connect", fast)
    clock = [effects.now_ms()]
    for module in (effects, effects_admin):
        monkeypatch.setattr(module, "now_ms", lambda: clock[0])
    ledger = held(effect_ledger)
    s, day, per_round = state(ledger.usable()), 86_400_000, 10_000
    sizes, unsure = [], set()

    class Follows(FakeEngine):
        def outcome(self, x, n):
            return {"status": "applied" if n > self.horizon else "beyond_retention", "record": n, "generation": 1}
    for r in range(10):
        with ledger._write() as t:  # one round in one transaction, through the ledger's own rows and chain
            for k in range(per_round):
                n = r * per_round + k + 1
                c = effects.Call.__new__(effects.Call)
                what = "uncertain" if k in (0, 1) else "done"
                c.__dict__.update(identity={"v": 1, "ns": ledger.ns, "tool": "local", "end": END, "key": n, "op": "add",
                                            "target": {}, "req": {"op": "add"}}, call_id=sha256([n]), class_="nonrepeatable",
                                  retain=True, limits={}, shown={"op": "add"}, generation=1, x=1, n=n)
                row = {**c.new_row(), "state": "finished", "results": [[what, 1, n]], "body": '{"ok":"' + "x" * 200 + '"}',
                       "attempts": [{"n": 1, "at": clock[0], "owner": {}, "x": 1, "commit_n": n, "outcome": "finished", "ended": clock[0]}]}
                t.put("reserve", row)
                if what == "uncertain":
                    unsure.add(c.call_id)
        clock[0] += day
        last = (r + 1) * per_round
        engine = Follows(horizon=last, length=last, states=lambda p, low=last + 1: tool_at(s.ledger_id, 0, low={json.dumps(END): low}))
        effects_admin.prune(ledger, engine, audit_days=1.5)
        sizes.append(ledger.path.stat().st_size)
    rows = list(ledger.rows())
    assert unsure <= {r["call_id"] for r in rows} and len(unsure) == 20
    assert len(rows) <= 2 * per_round + 20 and max(sizes[3:]) < 1.1 * sizes[2], sizes
    assert effects.problem(effects.connect(ledger.path)) is None
