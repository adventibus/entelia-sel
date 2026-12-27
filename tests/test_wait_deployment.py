"""``std.wait`` on a real Engine and Worker (timing.md Part I, §II.2): it sleeps across several slices with no commit
in the journal, holding its right by the Worker's heartbeats, then commits ``woke`` once, after its time."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import retained
from deployment import until
from entelia_core.admin import AdminUser
from entelia_core.bootstrap import init_ref
from entelia_core.wait import Wait
from entelia_std.protocol import state_of
from inprocess import data

HERE = Path(__file__).parent
SLICE_MS = 1_000


def test_a_wait_sleeps_across_slices_with_no_commit_then_wakes_once(start_server, tmp_path):
    until_ms = int(time.time() * 1000) + 8_000             # well beyond two slices once the Worker has started
    made = {"executors": [{"id": 0, "data": data(AdminUser(), ends={"w": init_ref(1, "+")})},
                          {"id": 1, "data": data(Wait(), until_ms=until_ms, id="t:1", slice_ms=SLICE_MS)}],
            "channels": [{"id": 1, "plus": {"owner": 0, "payload": []}, "minus": {"owner": 1, "payload": []}}],
            "exposure": {"admin": 0}}
    server = start_server(made, {"lease.reaper_interval_ms": 200})
    cfg = tmp_path / "worker.json"
    cfg.write_text(json.dumps({"lease_ms": 2000}))
    log = tmp_path / "w.log"
    worker = subprocess.Popen([sys.executable, str(HERE / "type_worker.py"), server.url, str(server.dir / "worker.token"),
                               str(cfg), "w1", "std.wait"], env=os.environ, stdout=open(log, "ab"), stderr=subprocess.STDOUT)
    snapshot, journal = retained.reader(server)

    def waits(length: int) -> list:
        [name] = [n for n, e in snapshot(0)["executors"].items() if (state_of(e["data"]) or ("",))[0] == "std.wait"]
        return [r for r in retained.checks.journal(journal, length) if str(r.get("actor")) == str(name)]

    def ended() -> bool:
        now = snapshot(journal(1, 1)["journal_length"])
        return not any((state_of(e["data"]) or ("",))[0] == "std.wait" for e in now["executors"].values())
    try:
        time.sleep(max(0.0, (until_ms - 1_000) / 1000 - time.time()))
        assert waits(journal(1, 1)["journal_length"]) == [] and not ended()     # asleep for several slices: no commit
        until(ended, 60, "the Wait ended")
    finally:
        worker.terminate()
        worker.wait(timeout=20)
    assert "Traceback" not in log.read_text(), log.read_text()[-4000:]
    assert len(waits(journal(1, 1)["journal_length"])) == 3     # enter(ANSWER); woke and its end back; terminate
    assert retained.violations(server) == []
