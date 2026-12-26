"""External effects on a whole deployment (external-effects.md §4, §6): real Workers killed, real
restores of the Engine by the administered procedure (X5), resolutions through the User API."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from deployment import until
from entelia_std import effects, effects_admin
from entelia_std.effects import Ledger

from invocations import invoked_once, same_command
from test_conversations import ALICE, BOB, opened, post

CHAT = pytest.mark.definition(lambda doc: None, {"model": "chat"})


def setting(d, name: str) -> str:
    return json.loads(d.cfg.read_text())[name]


def ledger(d) -> Ledger:
    return Ledger(setting(d, "effect_ledger"), setting(d, "system_namespace"))


def engine(d) -> effects_admin.Engine:
    return effects_admin.Engine(d.server.direct_url, d.server.token("admin.token"), d.server.token("worker.token"))


def command(d, *args: str) -> dict:
    return json.loads(command_text(d, *args))


def command_text(d, *args: str) -> str:
    """``entelia-effects`` as the operator runs it, on this deployment."""
    import subprocess
    import sys
    r = subprocess.run([sys.executable, "-m", "entelia_std.effects_admin", *args, "--ledger", setting(d, "effect_ledger"),
                        "--engine", d.server.direct_url, "--admin-token", str(d.server.dir / "admin.token"),
                        "--worker-token", str(d.server.dir / "worker.token")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def tools_worker(d) -> tuple[str, str]:
    [name] = [n for n in d.workers if "entelia/sandbox" in d.pools[n.rsplit("-", 1)[0]]]
    return name, name.rsplit("-", 1)[0]


def listed(d, sid: str) -> dict:
    status, out = d.call("GET", f"/v1/sessions/{sid}/effects", ALICE)
    assert status == 200, out
    return out


def runs(d) -> list[dict]:
    log = d.dir / "sandbox.log"
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def lose_a_run(d, sid: str, key: str, text: str, generation: int = 2) -> dict:
    """The message ``text`` makes one run; its Worker is killed while it is under way. Its answer."""
    hold, before = d.dir / "hold", len(runs(d))
    hold.write_text("")
    d.post(ALICE, sid, key, {"op": "message", "conversation": "c1", "text": text})
    until(lambda: len(runs(d)) > before, what="the run started")
    name, pool = tools_worker(d)
    d.kill_worker(name)
    hold.unlink()
    d.start_worker(f"{pool}-{generation}", pool)
    return d.done(ALICE, sid, key)["result"]["ok"]


def resolve(d, sid: str, key: str, call_id: str, disposition: str, evidence: str | None = None) -> dict:
    status, out = d.client(ALICE, sid).resolve(key, call_id, disposition, evidence)
    assert status == 202, out
    return d.done(ALICE, sid, key)["result"]


@CHAT
def test_an_uncertain_run_is_listed_resolved_once_and_then_made_anew(deployment):
    """X4, C-a, EF-07 through the gateway: the effect is listed; ``not_happened`` needs the process
    tree gone and what was looked at; the first resolution stands; the user asks again and the
    command runs under a new ``call_id``. Others can neither list nor resolve."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    out = lose_a_run(d, sid, "m1", "sh echo once > made.txt")
    [u] = out["unknown"]
    row = ledger(d).row(u["call_id"])
    # the Agent adds no ``origin`` to a tool call (agent.md I.6.3): the session's own report comes from its own ends
    assert row["class"] == "nonrepeatable" and row["identity"]["op"] == "run" and "origin" not in row["identity"]["req"]
    [seen] = listed(d, sid)["unresolved"]
    assert seen["call_id"] == u["call_id"] and seen["tool"] == "sandbox__run" and seen["resolvable"] is True
    assert listed(d, sid)["effects_abandoned"] == []
    assert d.call("GET", f"/v1/sessions/{sid}/effects", BOB)[0] == 404
    assert d.client(BOB, sid).resolve("b1", u["call_id"], "happened")[0] in (403, 404)
    # the caller's generation, not another
    g = listed(d, sid)["generation"]
    assert d.call("POST", f"/v1/sessions/{sid}/effects/{u['call_id']}", ALICE,
                  {"lane": "x", "seq": 0, "generation": g + 1, "disposition": "happened"})[0] == 409
    assert post(d, sid, "m2", op="message", conversation="c1", text="sh echo once > made.txt")["ok"]["text"] \
        == "not run: {'refused': 'uncertain_not_repeated'}"
    assert resolve(d, sid, "r1", u["call_id"], "not_happened") == {"refused": "evidence_required"}
    # a delegate granted it may say so, and is named
    assert "ok" in post(d, sid, "d1", op="delegate", to="bob", scope=["resolve", "reserve"])
    assert d.call("GET", f"/v1/sessions/{sid}/effects", BOB)[1]["unresolved"] == [seen]
    assert d.client(BOB, sid).resolve("b2", u["call_id"], "not_happened", "made.txt is not there")[0] == 202
    # answered once the Tool recorded it (agent.md I.4.1: ok {resolved}); what was decided is the ledger's
    assert d.done(BOB, sid, "b2")["result"] == {"ok": {"resolved": u["call_id"]}}
    said = ledger(d).row(u["call_id"])["resolution"]
    assert (said["by"], said["under"], said["basis"]) == ("bob", "delegation", "inspected")  # fenced: the evidence decides
    assert resolve(d, sid, "r3", u["call_id"], "happened") in ({"refused": "already_resolved"}, {"refused": "unknown_effect"})
    assert listed(d, sid)["unresolved"] == []
    assert "ok" in post(d, sid, "m3", op="message", conversation="c1", text="sh echo once > made.txt")
    assert (d.dir / "ws" / "users" / "alice" / "made.txt").read_text() == "once\n"
    made = [r for r in ledger(d).rows() if r["identity"]["op"] == "run"]
    assert len(made) == 2 == len({r["call_id"] for r in made}) and len(runs(d)) == 2
    assert same_command(invoked_once(d)) == 1  # the uncertain call never ran again; the new call for it did


@CHAT
def test_ca_a_lost_commands_files_can_still_reach_the_workspace(deployment):
    """C-a: the command wrote a file and was killed with its Worker. Its process is gone, but the file
    waits in the Sandbox's copy and the next command writes it back: until then ``not_happened`` is
    refused, and afterwards the user can see that it happened."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    made = d.dir / "ws" / "users" / "alice" / "late.txt"
    d.post(ALICE, sid, "m1", {"op": "message", "conversation": "c1", "text": "sh echo once >> late.txt; sleep 60"})
    until(lambda: list((d.dir / "sandboxes").glob("*/work/late.txt")), what="the command wrote")
    name, pool = tools_worker(d)
    d.kill_worker(name)
    d.start_worker(f"{pool}-2", pool)
    [u] = d.done(ALICE, sid, "m1")["result"]["ok"]["unknown"]
    assert not made.exists()
    for n in range(8):  # the process may be a moment in ending; the file stays
        assert resolve(d, sid, f"r{n}", u["call_id"], "not_happened", "late.txt is not there") == {"refused": "may_still_complete"}
        time.sleep(0.5)
    assert "ok" in post(d, sid, "m2", op="message", conversation="c1", text="sh true")
    assert made.read_text() == "once\n"
    assert resolve(d, sid, "h1", u["call_id"], "happened") == {"ok": {"resolved": u["call_id"]}}
    assert ledger(d).row(u["call_id"])["resolution"]["basis"] == "statement"
    assert listed(d, sid)["unresolved"] == []


@CHAT
def test_cc_the_decision_survives_every_worker_and_reaches_the_ledger_once(deployment):
    """C-c: while the ledger takes no write (fenced) the decision is committed (the ``resolve`` is answered once the
    Tool recorded it, agent.md I.4.1); then every Worker of the Agent and of the Tool is killed. Their replacements
    send it again: the ledger has it once, and until then the call stays blocked."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    [u] = lose_a_run(d, sid, "m1", "sh echo once > made.txt")["unknown"]
    held = ledger(d)
    effects_admin.fence(held, "op", "test")
    assert d.client(ALICE, sid).resolve("r1", u["call_id"], "not_happened", "looked")[0] == 202

    def outbox() -> str:
        [a] = [x for _, t, x, _ in d.states() if t == "std.agent"]
        [u] = [x for x in a.get("unsettled") or [] if x.get("what", {}).get("op") == "run"] or [{}]
        return "acked" if not u else "recording" if u.get("decision") else "?"
    until(lambda: outbox() == "recording", what="the outbox sent")
    for name in list(d.workers):
        d.kill_worker(name)
    assert held.row(u["call_id"])["resolution"] is None
    d.start_pools(generation=3)
    assert post(d, sid, "m2", op="message", conversation="c1", text="sh echo once > made.txt")["ok"]["text"] \
        == "not run: {'refused': 'uncertain_not_repeated'}"
    assert outbox() == "recording"
    effects_admin.unfence(held, "op")
    until(lambda: outbox() == "acked", what="acknowledged")
    assert d.done(ALICE, sid, "r1")["result"] == {"ok": {"resolved": u["call_id"]}}
    said = held.row(u["call_id"])["resolution"]
    assert (said["disposition"], said["evidence"]) == ("not_happened", "looked")
    db = effects.connect(held.path)
    assert db.execute("SELECT count(*) FROM log WHERE kind = 'resolved'").fetchone() == (1,)
    assert len(runs(d)) == 1


@pytest.mark.mcp("numbers")
@pytest.mark.definition(lambda doc: None, {"model": "scaling"})
def test_an_uncertain_call_with_a_fraction_is_shown_with_plain_numbers_and_resolved(deployment):
    """The user and the operator read the number as it was sent; the Model asking again does not make the
    call again; once resolved it may."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    log = d.dir / "numbers.log"
    (d.dir / "mcp-hold").write_text("")
    d.post(ALICE, sid, "m1", {"op": "message", "conversation": "c1", "text": 'scale {"factor": 0.25} then {"factor": 0.25}'})
    until(lambda: log.exists(), what="the call is under way")
    for name in list(d.workers):
        d.kill_worker(name)
    (d.dir / "mcp-hold").unlink()
    d.start_pools(generation=2)
    [u] = d.done(ALICE, sid, "m1")["result"]["ok"]["unknown"]
    assert len(log.read_text().splitlines()) == 1
    for text in (d.gateway_text(ALICE, f"/v1/sessions/{sid}/effects"), command_text(d, "effects")):
        assert '"factor": 0.25' in text and "$number" not in text and u["call_id"] in text, text
    assert resolve(d, sid, "r1", u["call_id"], "happened") == {"ok": {"resolved": u["call_id"]}}
    assert ledger(d).row(u["call_id"])["resolution"]["disposition"] == "happened"
    assert listed(d, sid)["unresolved"] == []
    assert "ok" in post(d, sid, "m2", op="message", conversation="c1", text='scale {"factor": 0.25}')
    assert len(log.read_text().splitlines()) == 2


def prefix_where(d, what) -> int:
    """The first journal prefix whose Sandbox record satisfies ``what``."""
    h = d.history()
    return next(i for i in range(len(h)) if any(what(s.get("record", [])) for s in h[i].of("std.sandbox").values()))


def restored(d, prefix: int) -> dict:
    """X5 by the operator's commands, steps 1–5: fence, drain, check and backup, restore, reconcile."""
    command(d, "fence", "--by", "op", "--reason", "restore")
    assert command(d, "drain")["drained"]
    assert command(d, "check")["usable"]
    command(d, "backup", "--by", "op", "--to", str(d.dir / f"ledger-{prefix}.backup"))
    d.server.admin().restore(prefix, engine(d).point()["generation"])
    return command(d, "reconcile")


@CHAT
@pytest.mark.parametrize("point", ["before_intent", "before_result"])
def test_a_restore_never_repeats_what_ran(deployment, point):
    """D2, D3, EF-05, C-d. A command ran; the Engine is restored to before its intent, or to between
    its intent and its result. The same call comes again: it is never run again, it is
    ``uncertain``. Reported before unfencing: the effect as abandoned, or its result as rolled back."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    post(d, sid, "m1", op="message", conversation="c1", text="sh echo once >> count.txt")
    count = d.dir / "ws" / "users" / "alice" / "count.txt"
    assert count.read_text() == "once\n" and len(runs(d)) == 1
    [call_id] = [r["call_id"] for r in ledger(d).rows() if r["identity"]["op"] == "run"]
    intent = prefix_where(d, lambda rec: any(e["st"] == "intent" and e["req"]["op"] == "run" for e in rec))
    told = restored(d, intent - 1 if point == "before_intent" else intent)
    shown = {e["call_id"]: e for e in command(d, "effects")["effects"]}
    if point == "before_intent":
        assert call_id in told["abandoned"]
        assert {"intent": "rolled_back", "effect": "finished", "result": "rolled_back"}.items() <= shown[call_id].items()
        assert [e["call_id"] for e in listed(d, sid)["effects_abandoned"] if e["op"] == "run"] == [call_id]
    else:
        assert call_id in told["result_rolled_back"] and call_id not in told["abandoned"]
        assert {"intent": "applied", "effect": "finished", "result": "rolled_back"}.items() <= shown[call_id].items()
    time.sleep(3)
    assert len(runs(d)) == 1 and d.request(ALICE, sid, "m1")["status"] != "done"  # fenced: nothing starts
    command(d, "unfence", "--by", "op")
    out = d.done(ALICE, sid, "m1")["result"]["ok"]
    assert [u["call_id"] for u in out["unknown"] if u["what"].get("op") == "run"] == [call_id]
    assert len(runs(d)) == 1 and count.read_text() == "once\n"
    invoked_once(d)
    # the principal knows it happened: what the ledger kept goes with the statement
    assert resolve(d, sid, "r1", call_id, "happened") == {"ok": {"resolved": call_id}}
    assert ledger(d).row(call_id)["resolution"]["basis"] == "statement"


@CHAT
@pytest.mark.mcp("http")
def test_ef11_a_remote_call_that_goes_on_after_its_worker_died(deployment):
    """C-a, EF-11: the MCP server is still at it when the Worker dies. ``not_happened`` is refused,
    before and after it completes (MCP has no way to ask); no second call is made."""
    d = deployment
    hold, done, begun = (d.dir / n for n in ("mcp-hold", "mcp.log", "mcp-started.log"))
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    hold.write_text("")
    d.post(ALICE, sid, "m1", {"op": "message", "conversation": "c1", "text": "mcp one two three"})
    until(lambda: begun.exists(), what="the call arrived")
    name, pool = tools_worker(d)
    d.kill_worker(name)
    d.start_worker(f"{pool}-2", pool)
    [u] = d.done(ALICE, sid, "m1")["result"]["ok"]["unknown"]
    assert not done.exists()
    assert resolve(d, sid, "r1", u["call_id"], "not_happened", "I saw nothing") == {"refused": "may_still_complete"}
    hold.unlink()
    until(lambda: done.exists(), what="the remote call completed")
    assert resolve(d, sid, "r2", u["call_id"], "not_happened", "I saw nothing") == {"refused": "may_still_complete"}
    assert "ok" in resolve(d, sid, "r3", u["call_id"], "happened", "the server's log has it")
    [only] = [json.loads(x) for x in begun.read_text().splitlines()]
    assert only["key"] == u["call_id"]


@CHAT
def test_ef06_without_its_ledger_a_worker_invokes_nothing_and_says_so(deployment):
    """EF-06 on the deployment: the ledger is gone, or is a stale copy. The run is neither started nor
    answered, the health report says why, no ledger is made; the right one back, it is served."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    post(d, sid, "m1", op="message", conversation="c1", text="sh echo one")
    path = Path(setting(d, "effect_ledger"))
    away, stale = path.with_name("away"), path.read_bytes()
    name, _ = tools_worker(d)

    def health() -> dict:
        return json.loads((d.dir / "health" / f"{name}.json").read_text())

    assert health()["ok"] is True
    post(d, sid, "m2", op="message", conversation="c1", text="sh echo two")
    ran = len(runs(d))
    path.rename(away)
    d.post(ALICE, sid, "m3", {"op": "message", "conversation": "c1", "text": "sh echo three"})
    until(lambda: not health()["ok"], what="the health report")
    assert health()["effects"]["why"] == "ledger_unavailable" and not path.exists()
    path.write_bytes(stale)
    until(lambda: (health()["effects"] or {}).get("why") == "ledger_incomplete", what="the stale copy noticed")
    time.sleep(2)
    assert len(runs(d)) == ran and d.request(ALICE, sid, "m3")["status"] != "done"
    path.unlink()
    away.rename(path)
    three = d.done(ALICE, sid, "m3")["result"]["ok"]
    # an archive write the Workspace could not settle while its ledger was away is named (agent.md H39), nothing else
    assert (three["text"], three["status"]) == ("three", "completed") \
        and all(e["what"]["tool"] == "archive" for e in three.get("unknown", [])), three
    until(lambda: health()["ok"], what="healthy again")


@CHAT
def test_cb_a_lost_ledger_is_recovered_from_its_backup(deployment):
    """C-b on the deployment: the ledger and its head file are lost. The system refuses a new one;
    recovered from the backup set, what was made after it is reported unknown, and work goes on."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    post(d, sid, "m1", op="message", conversation="c1", text="sh echo one")
    path, copy = Path(setting(d, "effect_ledger")), str(d.dir / "set.sqlite")
    command(d, "fence", "--by", "op", "--reason", "backup")
    assert command(d, "drain", "--wait", "20")["drained"]
    command(d, "backup", "--by", "op", "--to", copy)
    command(d, "unfence", "--by", "op")
    known = {r["call_id"] for r in ledger(d).rows()}
    post(d, sid, "m2", op="message", conversation="c1", text="sh echo two")
    name, pool = tools_worker(d)
    d.kill_worker(name)
    d.lost_in_gap = [r for r in ledger(d).rows() if r["call_id"] not in known]
    assert [r["identity"]["op"] for r in d.lost_in_gap].count("run") == 1
    path.unlink()
    path.with_name(f"{path.name}.head").unlink()
    with pytest.raises(AssertionError, match="refused|Refused|recover"):
        command(d, "init")
    assert not path.exists()
    said = command(d, "recover", "--by", "op", "--reason", "disk lost", "--from", copy)
    assert said["fenced"] and said["gap"]["from_range"]
    made = {(r["identity"]["tool"], json.dumps(r["identity"]["end"]), r["identity"]["key"]) for r in d.lost_in_gap}
    lost = command(d, "effects")["unknown_in_gaps"]  # those the Tools' states still name
    assert lost and all(e["effect"] == "unknown" for e in lost)
    assert {(e["tool"], json.dumps(e["end"]), e["key"]) for e in lost} <= made
    d.start_worker(f"{pool}-2", pool)
    command(d, "unfence", "--by", "op")
    three = post(d, sid, "m3", op="message", conversation="c1", text="sh echo three")["ok"]
    # what was made in the gap is unknown: an archive write among it is named (agent.md H39), nothing else
    assert (three["text"], three["status"]) == ("three", "completed") \
        and all(e["what"]["tool"] == "archive" for e in three.get("unknown", [])), three
    assert len(runs(d)) == 3


@CHAT
def test_ef04_released_reclaimed_and_forgotten(deployment):
    """EF-04, C-e with the Engine's own forget: calls whose records are released stay ``applied``;
    with the history before now forgotten and no audit period left they are removed, and the calls
    that could come again are kept. What is beyond retention is ``unknown``, never abandoned."""
    d = deployment
    sid = d.session(ALICE)
    opened(d, sid, "c1")
    for k in range(4):
        post(d, sid, f"m{k}", op="message", conversation="c1", text=f"sh echo {k}")
    ran = lambda: [r for r in ledger(d).rows() if r["identity"]["op"] == "run"]  # noqa: E731

    def entries() -> set:
        return {json.dumps([e["job"]["via"], e["job"]["key"]]) for _, t, x, _ in d.states() if t == "std.sandbox" for e in x["record"]}
    until(lambda: any(json.dumps([r["identity"]["end"], r["identity"]["key"]]) not in entries() for r in ran()),
          what="a record released")
    said = command(d, "effects", "--all")["effects"]
    assert said and all(e["intent"] == "applied" for e in said), said  # released or not
    point = engine(d).point()
    assert command(d, "prune", "--audit-days", "0")["removed"] == 0
    assert d.contract_violations() == []  # the whole history, while there is one
    d.forgotten = True
    d.server.admin().forget(point["journal_length"], point["generation"])
    held = ledger(d)
    meta, before = held.meta(), {r["call_id"] for r in held.rows()}
    assert all(e["intent"] in ("applied", "unknown") for e in command(d, "effects", "--all")["effects"])
    got = command(d, "prune", "--audit-days", "0")
    assert got["removed"] > 0
    assert held.meta()["seq"] > meta["seq"] and {r["call_id"] for r in held.rows()} < before
    assert post(d, sid, "m9", op="message", conversation="c1", text="sh echo 9")["ok"]["text"] == "9"
