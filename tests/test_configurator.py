"""The configurator and the keyed provisioning records (docs/plans/sel-target.md §8.2): a plan
survives its Worker failing at each kind of step without any step taking effect twice, and a
provider or registry given the same call twice acts once."""

from __future__ import annotations

import base64
import json
import signal
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest
from deployment import until
from entelia import Idle, Program, State, handle, transition
from entelia.worker import Worker
from entelia_conformance import checks
from entelia_core.bootstrap import bootstrap, init_ref, m0
from entelia_core.provider import ConfiguredProvider
from entelia_core.registry import Registry
from entelia_std import protocol as P
from entelia_std.protocol import state_of

HERE = Path(__file__).resolve().parent


def data(program, **params):
    b = program.initial_state(program.initial(**params))[1]
    return [{"msg": base64.b64encode(m).decode(), "count": c} for m, c in b.items()]


def states(server) -> list[tuple[str, str, dict]]:
    """Every executor's decoded state (the operator's view, not recorded)."""
    r = httpx.get(f"{server.direct_url}/v1/admin/executors", timeout=30,
                  headers={"Authorization": f"Bearer {server.token('admin.token')}"})
    return [(e["executor"], *(state_of(e["data"]) or (None, None))) for e in r.json()["executors"]]


def of(server, type_: str) -> list[dict]:
    return [x for _, t, x in states(server) if t == type_]


def history(server):
    headers = {"Authorization": f"Bearer {server.token('admin.token')}"}

    def get(i):
        return httpx.get(f"{server.direct_url}/v1/admin/snapshot", params={"prefix": i}, headers=headers).json()

    return checks.history(get, get(0)["journal_length"])


class Workers:
    def __init__(self, server, tmp: Path) -> None:
        self.server, self.tmp, self.procs = server, tmp, {}
        self.cfg = tmp / "worker.json"
        self.cfg.write_text(json.dumps({"lease_ms": 1000, "wait_ms": 300}))

    def start(self, name: str, *types: str) -> None:
        log = open(self.tmp / f"{name}.log", "ab")
        self.procs[name] = subprocess.Popen(
            [sys.executable, str(HERE / "type_worker.py"), self.server.url, str(self.server.dir / "worker.token"),
             str(self.cfg), name, *types], stdout=log, stderr=log)

    def kill(self, name: str) -> None:
        p = self.procs.pop(name)
        p.send_signal(signal.SIGKILL)
        p.wait()

    def stop(self) -> str:
        for p in self.procs.values():
            p.terminate()
            p.wait(timeout=20)
        return "".join(f.read_text() for f in self.tmp.glob("*.log"))


def admin_calls(server, calls: list[dict]) -> None:
    for c in calls:
        httpx.post(f"{server.url}/v1/external/admin/inputs", headers={"Authorization": "Bearer admin-alias"},
                   json={"input": base64.b64encode(json.dumps(c).encode()).decode()}).raise_for_status()


def admin_results(server) -> dict:
    r = httpx.get(f"{server.url}/v1/external/admin/data", headers={"Authorization": "Bearer admin-alias"})
    return state_of(r.json()["data"])[1]["results"]


def step(server, sid: str) -> str | None:
    c = of(server, "std.configurator")
    return c[0]["steps"].get(sid, {}).get("st") if c and c[0]["steps"] else None


PLAN = [  # an end received (s2), used (s3), then given away (s4)
    {"id": "s1", "to": "root", "req": {"op": "create", "name": "model", "type": "std.model",
                                       "init": {"script": "echo"}}},
    {"id": "s2", "to": "root", "req": {"op": "lookup", "name": "model"}, "after": ["s1"]},
    {"id": "s3", "to": "s2", "req": {"op": "infer", "transcript": [{"role": "user", "text": "hi"}]},
     "after": ["s2"]},
    {"id": "s4", "to": "root", "req": {"op": "register", "name": "model.alias"}, "give": "s2", "after": ["s3"]},
]


def start_plan(server, w: Workers, plan: list[dict], kill_root: bool) -> None:
    """Bootstraps the configurator and sends ``run``; with ``kill_root`` Root's Worker is down first."""
    w.start("R1", "std.registry", "std.provider")
    w.start("C1", "std.configurator", "std.admin")
    first, second, run = bootstrap(plan)
    for stage in (first, second):
        admin_calls(server, stage)
        until(lambda: all(c["key"] in admin_results(server) for c in stage), 60, "bootstrap")
    if kill_root:
        w.kill("R1")
    admin_calls(server, run)


def returned(server, out: dict) -> None:
    """The run's answer gave back every end the configurator held: it holds none now, the
    administrator owns them."""
    [conf] = of(server, "std.configurator")
    assert conf["ends"] == {} and "ep" in out["ok"]
    owners = history(server)[-1]
    admin = next(e for e, t, _ in states(server) if t == "std.admin")
    for r in [out["ok"]["ep"], *out["ok"]["left"].values()]:
        assert owners.owner(r) == admin


def test_configurator_resumes_after_each_kind_of_failure(start_server, tmp_path):
    """The configurator's Worker is killed (i) with a step sent and unanswered, (ii) with its answer
    written and unread, (iii) holding an end an answer gave, not yet given away. Each time a new
    Worker resumes from the committed state; the plan finishes with every executor and entry made
    once."""
    server = start_server(m0(), {"lease.reaper_interval_ms": 200})
    (server.dir / "aliases" / "admin").write_text("admin-alias")
    w = Workers(server, tmp_path)
    start_plan(server, w, PLAN, kill_root=True)  # Root is gone: the first step's call waits

    until(lambda: step(server, "s1") == "sent", 60, "s1 sent")
    w.kill("C1")  # (i) sent, unanswered
    w.start("R2", "std.registry", "std.provider")
    until(lambda: any(r[2].get("name") == "model" for x in of(server, "std.registry") for r in x["record"]),
          60, "Root answered s1")  # (ii) answered, the answer unread: no configurator Worker
    w.start("C2", "std.configurator", "std.admin")
    until(lambda: step(server, "s3") == "sent", 60, "s3 sent")  # s2's end owned, s3 waits: no model Worker
    assert "s2" in of(server, "std.configurator")[0]["ends"]
    w.kill("C2")  # (iii) an end received and not yet given
    w.start("C3", "std.configurator", "std.admin")
    w.start("M1", "std.model")
    out = until(lambda: admin_results(server).get("bootstrap:run"), 90, "the plan finished")
    assert out["ok"]["phase"] == "done" and set(out["ok"]["steps"].values()) == {"done"}
    assert out["ok"]["left"] == {}  # s2's end was given away by s4
    returned(server, out)  # Root's admin end is back with the administrator
    [root] = [x for x in of(server, "std.registry")]
    assert sorted(d[0] for d in root["D"]) == ["configurator", "model", "model.alias"]  # each once
    assert len(of(server, "std.model")) == 1  # created once
    logs = w.stop()
    assert "Traceback" not in logs, logs[-4000:]
    assert checks.all_checks(history(server), lambda p, a: False) == []


def test_engine_restart_during_configuration(start_server, tmp_path):
    """The Engine restarts twice during a run: with a step sent and unanswered (Root down), and
    with an end received and a call through it waiting (no model Worker). The Workers reconnect
    and the plan finishes from the committed state, every executor and entry made once."""
    server = start_server(m0(), {"lease.reaper_interval_ms": 200})
    (server.dir / "aliases" / "admin").write_text("admin-alias")
    w = Workers(server, tmp_path)
    start_plan(server, w, PLAN, kill_root=True)
    until(lambda: step(server, "s1") == "sent", 60, "s1 sent")
    server.restart()
    w.start("R2", "std.registry", "std.provider")
    until(lambda: step(server, "s3") == "sent", 60, "s3 sent")
    server.restart()
    w.start("M1", "std.model")
    out = until(lambda: admin_results(server).get("bootstrap:run"), 90, "the plan finished")
    assert out["ok"]["phase"] == "done" and set(out["ok"]["steps"].values()) == {"done"}
    returned(server, out)
    [root] = of(server, "std.registry")
    assert sorted(d[0] for d in root["D"]) == ["configurator", "model", "model.alias"]
    assert len(of(server, "std.model")) == 1
    logs = w.stop()
    assert "Traceback" not in logs, logs[-4000:]
    assert checks.all_checks(history(server), lambda p, a: False) == []


def test_a_failed_plan_drains_its_sent_steps(start_server, tmp_path):
    """One step is refused while an independent one is still outstanding: no further step is sent,
    the run is answered only after the outstanding step settles, with every step's final status.
    Nothing is undone; the ends held are given back."""
    plan = [
        {"id": "s0", "to": "root", "req": {"op": "create", "name": "model", "type": "std.model",
                                           "init": {"script": "echo"}}},
        {"id": "look", "to": "root", "req": {"op": "lookup", "name": "model"}, "after": ["s0"]},
        {"id": "slow", "to": "look", "req": {"op": "infer", "transcript": [{"role": "user", "text": "hi"}]},
         "after": ["look"]},  # outstanding: no model Worker yet
        {"id": "bad", "to": "root", "req": {"op": "create", "name": "model", "type": "std.model",
                                            "init": {"script": "echo"}}, "after": ["look"]},  # taken
        {"id": "next", "to": "root", "req": {"op": "lookup", "name": "model"}, "after": ["bad"]},
    ]
    server = start_server(m0(), {"lease.reaper_interval_ms": 200})
    (server.dir / "aliases" / "admin").write_text("admin-alias")
    w = Workers(server, tmp_path)
    start_plan(server, w, plan, kill_root=False)
    until(lambda: (c := of(server, "std.configurator")) and c[0]["phase"] == "failing", 60, "failing")
    [conf] = of(server, "std.configurator")
    assert conf["steps"]["slow"]["st"] == "sent" and conf["failed"] == "bad"
    assert "bootstrap:run" not in admin_results(server)  # not answered while a step is outstanding
    w.start("M1", "std.model")
    out = until(lambda: admin_results(server).get("bootstrap:run"), 60, "the run answered")["ok"]
    assert out["phase"] == "failed" and out["failed"] == "bad"
    assert out["steps"] == {"s0": "done", "look": "done", "slow": "done", "bad": "failed", "next": "waiting"}
    assert set(out["left"]) == {"look"}
    returned(server, {"ok": out})
    assert [d[0] for d in of(server, "std.registry")[0]["D"] if d[0] == "model"] == ["model"]  # not undone
    logs = w.stop()
    assert "Traceback" not in logs, logs[-4000:]


class RepeaterState(State):
    provider: dict = {}  # end references
    registry: dict = {}
    sent: bool = False
    replies: list = []


class Repeater(Program[RepeaterState]):
    """Sends calls under one key more than once (a caller breaking SEL3's discipline, or a resend):
    ``prov`` twice with one request and once with another, ``create`` twice."""

    type = "test.repeater"
    State = RepeaterState
    idle = Idle.REST

    @transition(when=lambda g: not g.state.sent)
    def send(self, tx) -> None:
        s = tx.state
        s.sent = True
        a = {"op": "prov", "type": "std.model", "def": {}}
        b = {"op": "prov", "type": "std.model", "def": {"script": "echo"}}
        c = {"op": "create", "name": "m", "type": "std.model", "init": {"script": "echo"}}
        for req, to in ((a, s.provider), (a, s.provider), (b, s.provider), (c, s.registry), (c, s.registry)):
            tx.send(P.ep(to), P.Call("k", req))

    @handle(P.Reply)
    def reply(self, c, m: P.Reply) -> None:
        c.state.replies.append([P.ref(c.via), m.req, m.out])


@pytest.fixture
def repeated(start_server, tmp_path):
    pol = {"std.model": {"init": {"script": "summarize"},
                         "overrides": {"script": {"type": "string", "enum": ["summarize", "echo"]}}}}
    rep = Repeater()
    x = RepeaterState.from_value({**RepeaterState().to_value(), "provider": init_ref(1, "+"),
                                  "registry": init_ref(2, "+")})
    ex = [{"id": 0, "data": [{"msg": base64.b64encode(m).decode(), "count": n}
                             for m, n in rep.initial_state(x)[1].items()]},
          {"id": 1, "data": data(ConfiguredProvider(), policies=pol)},
          {"id": 2, "data": data(Registry(), admins=[init_ref(2, "-")])}]
    m = {"executors": ex, "exposure": {},
         "channels": [{"id": k, "plus": {"owner": 0, "payload": []}, "minus": {"owner": k, "payload": []}}
                      for k in (1, 2)]}
    server = start_server(m, {"lease.reaper_interval_ms": 200})
    w = Workers(server, tmp_path)
    w.start("R1", "std.registry", "std.provider")
    worker = Worker(server.url, [Repeater()], token=server.token("worker.token"), lease_ms=2000, wait_ms=300)
    t = threading.Thread(target=worker.run, daemon=True)
    t.start()
    yield server
    worker.stop()
    t.join(timeout=20)
    logs = w.stop()
    assert "Traceback" not in logs, logs[-4000:]


def test_a_repeated_call_acts_once(repeated):
    server = repeated
    replies = until(lambda: (r := of(server, "test.repeater")[0]["replies"]) and len(r) == 5 and r, 60, "replies")
    prov = [out for _, req, out in replies if req["op"] == "prov"]
    create = [out for _, req, out in replies if req["op"] == "create"]
    # the provider: one spawn, whichever request it read first; the other request is a conflict
    assert len(of(server, "std.model")) == 2  # one provisioned, one created
    oks = [o for o in prov if "ok" in o]
    assert oks and all(o == oks[0] for o in oks) and prov.count({"refused": "conflict"}) == 3 - len(oks)
    [provider] = of(server, "std.provider")
    assert provider["made"] == 1 and len(provider["record"]) == 1
    # the end the answers name was transferred once: the repeater owns it, nobody holds a second
    last = history(server)[-1]
    assert last.owner(oks[0]["ok"]["ep"]) == next(e for e, t, _ in states(server) if t == "test.repeater")
    # the registry: one child, one entry; the repeat gets the recorded answer
    assert create == [{"ok": {}}, {"ok": {}}]
    [registry] = of(server, "std.registry")
    assert [d[0] for d in registry["D"]] == ["m"] and len(registry["record"]) == 1
