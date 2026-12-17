"""The prototypes on the real Engine: Workers as processes, killed with SIGKILL; commit answers lost; the real
effect ledger. Every journal is checked by the oracle (``start_server``), by SEL's unchanged contract checkers,
and by the ledger's checker's rule that a non-repeatable call is made at most once."""
import json
import os
import random
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import pytest
from entelia import codec
from entelia.raw import Endpoint
from entelia.wire import Init, Payload
from entelia_conformance import checks
from entelia_std import effects, effects_admin
from entelia_std import protocol as P

import real_programs as RP
from agent import Agent, AgentState
from projection import violations
from registry import Entry, Registry, RegistryState

pytest_plugins = ["entelia.testing"]
HERE = Path(__file__).parent
ALL = list(RP.CLASSES)
TOOLS = ["t.files"]
OTHERS = [t for t in ALL if t not in TOOLS]


def until(f, timeout=40, what=""):
    end = time.monotonic() + timeout
    while not (v := f()):
        assert time.monotonic() < end, f"timed out: {what}"
        time.sleep(0.03)
    return v


class System:
    """User, Agent, root Registry, Model, files, ui and the maker of subagents; and the Workers' processes."""

    def __init__(self, start_server, dir_: Path, approve=(), model=None, descs=None, **cfg):
        self.dir, self.procs, self.seq = dir_, {}, 0
        self.log, self.points, self.lost_log = dir_ / "effects.log", dir_ / "points", dir_ / "lost.log"
        self.points.mkdir()
        ns = effects.new_namespace()
        effects_admin.create(dir_ / "ledger.sqlite", ns)
        self.ledger = effects.Ledger(dir_ / "ledger.sqlite", ns)
        self.cfg = {"effects_log": str(self.log), "points": str(self.points), "lost_log": str(self.lost_log), "lease_ms": 1500,
                    "wait_ms": 300, "effect_ledger": str(dir_ / "ledger.sqlite"), "system_namespace": ns, **cfg}
        names = ("model", "workspace", "ui", "agents")
        ends = {n: Endpoint(Init(i), "+") for i, n in enumerate(("user", "env", *names))}
        ops = {"model": [], "workspace": ["write"], "ui": ["ask"], "agents": ["delegate"]}
        model = model or RP.Script
        states = [(RP.User, RP.UserState(ends["user"])),
                  (Agent, AgentState(env=ends["env"], approve=list(approve))),
                  (Registry, RegistryState(table={n: Entry(ends[n], (descs or {}).get(n) or {"ops": ops[n]}) for n in names})),
                  (type(model) if not isinstance(model, type) else model, None if isinstance(model, type) else model.given),
                  (RP.Files, None), (RP.Ui, None), (RP.Provider, None)]
        owners = [(0, 1), (1, 2), (2, 3), (2, 4), (2, 5), (2, 6)]       # of + and of -
        m0 = {"executors": [{"id": i, "data": c.initial(s if s is not None else c.State()).to_json()} for i, (c, s) in enumerate(states)],
              "channels": [{"id": i, "plus": {"owner": a, "payload": []}, "minus": {"owner": b, "payload": []}} for i, (a, b) in enumerate(owners)],
              "exposure": {"user": 0}}
        self.server = start_server(m0, {"lease.reaper_interval_ms": 100})
        self.admin, self.ext = self.server.admin(), self.server.external("user")

    def worker(self, name, types, **cfg):
        path = self.dir / f"{name}.json"
        path.write_text(json.dumps({**self.cfg, **cfg}))
        self.procs[name] = subprocess.Popen([sys.executable, str(HERE / "real_worker.py"), self.server.url, str(self.server.dir / "worker.token"),
                                             str(path), name, *types], stderr=open(self.dir / f"{name}.log", "ab"), start_new_session=True)

    def kill(self, name, sig=signal.SIGKILL):
        """The Worker and the processes its programs run in, each of which is a group of its own."""
        pid = self.procs[name].pid
        children = [int(x) for t in Path(f"/proc/{pid}/task").iterdir() for x in (t / "children").read_text().split()]
        for p in (pid, *children):
            try:
                os.kill(p, sig)
            except ProcessLookupError:
                pass
        if sig == signal.SIGKILL:
            self.procs.pop(name).wait()

    def close(self):
        for name in self.procs:
            self.kill(name, signal.SIGCONT)
        for p in self.procs.values():
            p.terminate()
        for p in self.procs.values():
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    # ---- what the user does and sees -------------------------------------------------------------
    def ask(self, **req) -> int:
        key, self.seq = self.seq, self.seq + 1
        self.ext.submit("user", next(iter(dict(RP.Ask(key, req).payload().items()))))
        return key

    def state(self, executor):
        (data,) = [e["data"] for e in self.admin.executors() if e["executor"] == executor]
        t, v = codec.decode_typed(Payload.from_json(data))
        return RP.CLASSES[t].State.from_value(v)

    def answer(self, key, timeout=60):
        return until(lambda: self.state("gen:0").got.get(key), timeout, f"the answer to {key}")

    def alive(self) -> Counter:
        return Counter(codec.decode_typed(Payload.from_json(e["data"]))[0] for e in self.admin.executors())

    def effects(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def restful(self):
        until(lambda: not any(e["executable"] for e in self.admin.executors() if e["executor"] != "gen:0"), what="quiet")   # it takes inputs

    # ---- what must hold -----------------------------------------------------------------------------
    def judge(self, restored=False):
        n = self.admin.snapshot(prefix=0)["journal_length"]
        h = checks.history(lambda i: self.admin.snapshot(prefix=i), n)
        records = checks.journal(lambda a, b: self.admin.journal(from_=a, limit=b), n)
        met = Counter()
        assert (bad := violations(h, records, RP.CLASSES, met)) == [], bad[:6]
        self.each_call(h, records, restored)
        for name in self.procs:
            text = (self.dir / f"{name}.log").read_text()
            assert not any(x in text for x in ("Traceback", "Error(", "VIEWS DIFFER")), text[-3000:]
        return n, met


    def each_call(self, h, records, restored):
        """Call by call, by its ``call_id``: the intent is committed, then exactly that call is reserved, then it is
        made, at most once, by who reserved it; and what is recorded of it is what happened."""
        rows = {r["call_id"]: r for r in self.ledger.rows() if r["identity"]["op"] == "write"}
        kept, intended = {}, {}                             # what the tool recorded last; the commit of each intent
        for snap, record in zip(h[1:], records):
            for k in self._record(snap.data.get("gen:4")):
                if k.job.req["op"] == "write":
                    kept[k.call_id] = k
                    if k.st.value == "intent":
                        intended.setdefault(k.call_id, record)
        made = {}
        for e in self.effects():
            id_, row = e["call_id"], rows[e["call_id"]]
            assert id_ not in made, f"made twice: {e}"
            made[id_] = e
            assert row["req"]["shown"] == {"op": "write", "path": e["path"]}, (row["req"], e)
            (attempt,) = row["attempts"]
            assert attempt["owner"]["pid"] == e["pid"] and row["reserved_at"] <= attempt["at"] <= e["at"] * 1000, (attempt, e)
            assert row["generation"] is not None, "reserved only once its intent was known to be committed"
            if not restored:                                # a restore takes the intent out of the history
                assert intended[id_]["actor"] == "gen:4" and kept[id_].job.req == row["req"]["shown"], id_
        for id_, k in kept.items():
            if k.st.value == "done" and "written" in (k.out.get("ok") or {}):
                assert k.out["ok"]["written"] == made[id_]["path"], f"recorded as made, and it was not: {k}"
            if k.st.value == "uncertain":
                assert id_ in self.told() or any(u.call_id == id_ for u in self.agent_unknown()), f"nobody was told: {k}"

    def _record(self, data):
        return RP.Files.State.from_value(codec.decode_typed(Payload.from_json(data))[1]).record if data else []

    def told(self):
        """The calls the user was told are of unknown outcome."""
        return {u["call_id"] for o in self.state("gen:0").got.values() for u in (o.get("ok") or {}).get("uncertain", [])}

    def agent_unknown(self):
        return self.state("gen:1").uncertain if any(e["executor"] == "gen:1" for e in self.admin.executors()) else []


@pytest.fixture
def system(start_server, tmp_path):
    made = []

    def make(**kw):
        (d := tmp_path / f"system{len(made)}").mkdir()
        made.append(System(start_server, d, **kw))
        return made[-1]
    yield make
    for s in made:
        s.close()


# ---- N11, N12: whole conversations ------------------------------------------------------------------------------

def finish(s, texts, timeout=90):
    """The turns, then close: every answer, nothing left over."""
    out = [s.answer(k, timeout) for k in [s.ask(op="message", text=t) for t in texts]]
    closed = s.answer(s.ask(op="close"), timeout)
    s.restful()
    left = s.alive()
    assert left["std.agent"] == 0 and left["std.registry"] == 1, left
    assert s.state("gen:2").members == set()
    return out, closed


def agree(s, texts, out, closed):
    """What the user was told is what happened: every effect asked for is made, or named as unknown; no other is made."""
    made = {e["path"] for e in s.effects()}
    unsure = {u["path"] for o in [*out, closed] for u in o["ok"].get("uncertain", [])}
    due = {p for t in texts for w, _, tag in [t.partition(" ")] for p in {"two": (tag + "a", tag + "b"), "one": (tag,), "child": (tag + "c",)}.get(w, ())}
    assert made | unsure == due, (due, made, unsure)
    return made, unsure


@pytest.mark.parametrize("isolation", ["thread", "process"])
def test_n11_n12_a_conversation_on_two_workers(system, isolation):
    s = system(approve=["workspace__*"], isolation=isolation)
    s.worker("tools", TOOLS)
    s.worker("rest", OTHERS)
    texts = ["hello", "two 1", "child 2", "two 3"]
    started = time.time()
    out, closed = finish(s, texts)
    assert [o["ok"]["text"] for o in out] == ["done hello 0", "done two 2", "done child 1", "done two 2"]
    made, unsure = agree(s, texts, out, closed)
    assert made == {"1a", "1b", "2c", "3a", "3b"} and not unsure
    n, met = s.judge()
    print(f"{isolation}: {n} commits, {sum(met.values())} obligations met, {time.time() - started:.1f} s")


@pytest.mark.parametrize("seed", range(6))
def test_n11_workers_killed_at_any_moment(system, seed):
    """Two Workers for everything; one of them is killed every 0.1 to 0.6 s and another takes over. A call takes
    0.4 s, its effect in the middle, so that many are cut off."""
    rnd = random.Random(seed)
    s = system(approve=["workspace__*"], effect_ms=400)
    for k in range(2):
        s.worker(f"w{k}", ALL)
    texts = ["two 1", "child 2", "two 3", "child 4"]
    keys = [s.ask(op="message", text=t) for t in texts]
    kills = 0
    while len([k for k in keys if k in s.state("gen:0").got]) < len(keys):
        time.sleep(rnd.uniform(0.1, 0.6))
        if kills < 12:
            s.kill(rnd.choice(sorted(s.procs)))
            s.worker(f"w{2 + kills}", ALL)
            kills += 1
    out, (_, closed) = [s.answer(k) for k in keys], finish(s, [])
    made, unsure = agree(s, texts, out, closed)
    n, _ = s.judge()
    print(f"seed {seed}: {kills} kills, {n} commits, {len(made)} effects made once, {len(unsure)} told as unknown")


def test_lost_commit_answers_change_nothing(system):
    s = system(approve=["workspace__*"], lose_answers=4)
    s.worker("tools", TOOLS)
    s.worker("rest", OTHERS)
    texts = ["two 1", "child 2"]
    out, closed = finish(s, texts)
    made, unsure = agree(s, texts, out, closed)
    assert made == {"1a", "1b", "2c"} and not unsure, "a lost answer is no reason to be unsure"
    s.judge()
    print(len(s.lost_log.read_text().splitlines()), "answers lost")


# ---- N06: a Worker killed at each step of a call -----------------------------------------------------------------

@pytest.mark.parametrize("at,made", [("reserved", 0), ("start", 0), ("made", 1)])
def test_n06_the_worker_of_a_call_is_killed(system, at, made):
    s = system()
    (s.points / f"hold.{at}").write_text("")
    s.worker("rest", OTHERS)
    s.worker("t1", TOOLS)
    k = s.ask(op="message", text="one x")
    until((s.points / f"at.{at}").exists, what=at)
    s.kill("t1")
    (s.points / f"hold.{at}").unlink()
    s.worker("t2", TOOLS)
    (u,) = s.answer(k)["ok"]["uncertain"]
    assert len(s.effects()) == made
    again = s.answer(s.ask(op="message", text="one x"))
    assert "uncertain" not in again["ok"] and len(s.effects()) == made, "the same call is not made again"
    no = s.answer(s.ask(op="resolve", call_id=u["call_id"], disposition="not_happened", by="u"))
    assert no == P.refused("may_still_complete")
    yes = s.answer(s.ask(op="resolve", call_id=u["call_id"], disposition="happened", by="u"))
    assert yes["ok"]["resolution"]["basis"] == "statement"
    s.restful()
    assert s.state("gen:1").uncertain == [] and s.ledger.row(u["call_id"])["resolution"]["disposition"] == "happened"
    s.judge()


def test_an_effect_of_an_ended_subagent_is_settled_by_its_parent(system):
    """The Worker of a subagent's call is killed in the call. The subagent answers, gives the right to settle it, and
    ends; then the user decides, through the parent."""
    s = system()
    (s.points / "hold.made").write_text("")
    s.worker("rest", OTHERS)
    s.worker("t1", TOOLS)
    k = s.ask(op="message", text="child x")
    until((s.points / "at.made").exists, what="the call is made")
    s.kill("t1")
    (s.points / "hold.made").unlink()
    s.worker("t2", TOOLS)
    (u,) = s.answer(k)["ok"]["uncertain"]
    s.restful()
    assert s.state("gen:1").children == {}, "it has ended"
    yes = s.answer(s.ask(op="resolve", call_id=u["call_id"], disposition="happened", by="u"))
    assert yes["ok"]["resolution"]["basis"] == "statement"
    s.restful()
    assert s.state("gen:1").uncertain == [] and s.ledger.row(u["call_id"])["resolution"]["disposition"] == "happened"
    assert len(s.effects()) == 1
    s.judge()


# ---- §4.4: the right ends between the reservation and the call -------------------------------------------------------

@pytest.mark.parametrize("ends_by", ["expiry", "revoke", "restore"])
@pytest.mark.parametrize("at", ["reserved", "start"])
@pytest.mark.parametrize("isolation", ["thread", "process"])
def test_fencing_a_call_whose_right_ended(system, ends_by, at, isolation):
    """1 the old Worker reserves; 2 its right ends; 3 a new Worker answers ``uncertain``; 4 the old one goes on.
    ``reserved``: before its last check of the right. ``start``: after it. Whether the call was then made is
    **recorded, not required**: nothing here can exclude it. Required: it is never made twice, the user was told
    that it is unknown, and nobody may say that it did not happen while it still may."""
    s = system(isolation=isolation)
    (s.points / f"hold.{at}").write_text("")
    s.worker("rest", OTHERS)
    s.worker("old", TOOLS)
    k = s.ask(op="message", text="one x")
    until((s.points / f"at.{at}").exists, what=at)
    n = s.admin.snapshot(prefix=0)["journal_length"]
    s.kill("old", signal.SIGSTOP)           # it knows nothing of what follows
    s.worker("new", TOOLS)
    if ends_by == "revoke":
        s.admin.revoke("gen:4")
    if ends_by == "restore":                # to before the intent: the reservation is in the ledger only
        intent = next(i for i in range(n + 1) if any(
            k.st.value == "intent" for k in RP.Files.State.from_value(codec.decode_typed(Payload.from_json(
                s.admin.snapshot(prefix=i)["executors"]["gen:4"]["data"]))[1]).record))
        s.admin.restore(intent - 1)
    got = s.answer(k)
    (u,) = got["ok"]["uncertain"]
    assert s.effects() == []
    row = s.ledger.row(u["call_id"])
    assert row["state"] == "reserved" and len(row["attempts"]) == 1
    no = s.answer(s.ask(op="resolve", call_id=u["call_id"], disposition="not_happened", by="u"))
    assert no == P.refused("may_still_complete")
    told = time.time()
    (s.points / f"hold.{at}").unlink()
    s.kill("old", signal.SIGCONT)
    time.sleep(2.5)
    late = [e for e in s.effects() if e["at"] > told]
    assert len(s.effects()) == len(late) <= 1
    if at == "reserved" and ends_by == "expiry":
        assert late == [], "its own clock tells it that the lease may be over; of a revoke or a restore it knows nothing yet"
    assert s.answer(s.ask(op="message", text="one x"))["ok"]["text"].startswith("done") and len(s.effects()) == len(late)
    assert s.answer(s.ask(op="resolve", call_id=u["call_id"], disposition="happened", by="u"))["ok"]["resolution"]["basis"] == "statement"
    s.restful()
    s.judge(restored=ends_by == "restore")
    with open(HERE / "fencing.txt", "a") as f:
        f.write(f"{ends_by:8} {at:9} {isolation:8} late call started: {'yes' if late else 'no'}\n")
