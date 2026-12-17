"""Files written in parts over a real deployment (user-api.md, Files): the app's case, Workers killed
during an upload, and reading while the effect ledger is lost. Each history is checked in full."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
from pathlib import Path

import pytest
from deployment import until
from entelia_workspace import parts
from test_external_effects import setting, tools_worker
from test_scale import disk_mb, rss_mb

ALICE, BOB = "tok-alice", "tok-bob"
PATH = "/users/alice/in/report.pdf"


def content(n: int) -> bytes:
    return hashlib.shake_256(b"file").digest(n)


def staged(d) -> list[str]:
    top = d.dir / "ws" / parts.STAGE.lstrip("/")
    return sorted(p.name for p in top.rglob("*") if p.is_file())


@pytest.mark.scale  # the journal records a part some 27 times over: far more than the oracle reads
@pytest.mark.parametrize("storage", [pytest.param("filesystem", marks=()), pytest.param("s3", marks=pytest.mark.storage("s3"))])
def test_a_file_of_30_mib_goes_up_and_down(deployment, storage):
    """Measured; its history is checked only with ``ENTELIA_LARGE_HISTORY=1`` (about ten minutes: every
    prefix of some 1.3 GB). The other tests here make the same calls and are always checked."""
    d = deployment
    d.forgotten = os.environ.get("ENTELIA_LARGE_HISTORY") != "1"
    c = d.client(ALICE, d.session(ALICE))
    data = content(30 << 20)
    assert c.upload(PATH, data)["ok"]["size"] == len(data)
    assert c.file("list", "/users/alice/in") == {"ok": {"names": ["report.pdf"]}}
    got = c.download(PATH)
    assert got is not None and hashlib.sha256(got).digest() == hashlib.sha256(data).digest()
    print("30 MiB", storage, {"rss_mb": {"engine": rss_mb(d.server.process.pid), "test+gateway": rss_mb(os.getpid()),
                                         **{n: rss_mb(p.pid) for n, p in d.workers.items()}}, "store_mb": disk_mb(d.server.dir)})


def test_a_file_request_leaves_the_results_of_the_others_to_be_read(deployment):
    d = deployment
    c = d.client(ALICE, d.session(ALICE))
    assert c.post("c1", {"op": "open"})[0] == 202
    assert "ok" in c.file("write", PATH, text="x") and c.download(PATH) == b"x"
    for _ in range(300):
        if c.status("c1")["status"] == "done":
            break
        time.sleep(0.1)
    assert "ok" in c.file("write", PATH, text="y")
    assert c.status("c1")["status"] == "done" and "ok" in c.status("c1")["result"]


def test_workers_killed_during_an_upload_lose_and_change_nothing(deployment):
    """The Workspace's Worker is killed again and again while parts are sent and the file is ended. Readers
    see the old file, then the new one; nothing else."""
    d = deployment
    sid = d.session(ALICE)
    c = d.client(ALICE, sid)
    assert "ok" in c.file("write", PATH, text="old")
    data = content(300_000)
    disk, seen, out = d.dir / "ws" / PATH.lstrip("/"), set(), {}
    up = threading.Thread(target=lambda: out.update(c.upload(PATH, data, upload="one", part=20_000)))
    up.start()
    n = 1
    while up.is_alive():
        name, pool = tools_worker(d)
        d.kill_worker(name)
        n += 1
        d.start_worker(f"{pool}-{n}", pool)
        for _ in range(15):
            seen.add(hashlib.sha256(disk.read_bytes()).hexdigest())
            up.join(0.1)
    assert out["ok"]["size"] == len(data) and n > 2
    seen.add(hashlib.sha256(disk.read_bytes()).hexdigest())
    assert seen == {hashlib.sha256(b"old").hexdigest(), hashlib.sha256(data).hexdigest()}
    assert c.download(PATH) == data and [n for n in staged(d) if not n.startswith(".")] == ["ended"]  # a kill can leave a file it was writing: swept


def test_a_vanished_clients_upload_is_continued_by_another_session_and_wrong_ones_are_told(deployment):
    d = deployment
    data = content(3000)
    said = {"upload": "up", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    first, second = d.client(ALICE, d.session(ALICE)), d.client(ALICE, d.session(ALICE))
    part = base64.b64encode(data[:2000]).decode()
    assert first.file("write_part", PATH, **said, offset=0, data=part) == {"ok": {"next": 2000, "size": len(data)}}
    assert second.file("write_status", PATH, **said)["ok"]["next"] == 2000
    assert second.file("write_end", PATH, **said) == {"refused": "missing_part: the next part starts at 2000"}
    assert second.file("write_part", PATH, **{**said, "offset": 2500, "data": "eA=="}) == {"refused": "wrong_order: the next part starts at 2000"}
    assert second.file("stat", PATH) == {"refused": "not_found"}
    assert second.upload(PATH, data, upload="up")["ok"]["size"] == len(data) and second.download(PATH) == data
    bob = d.client(BOB, d.session(BOB))
    assert bob.file("write_part", PATH, **said, offset=0, data=part)["refused"].startswith("out_of_scope")
    assert bob.file("write_part", "/users/bob/x", upload="u", size=1 << 40, sha256="0" * 64, offset=0, data="eA==")["refused"].startswith("too_large")


def test_files_are_read_while_the_ledger_is_lost_and_written_when_it_is_back(deployment):
    d = deployment
    sid = d.session(ALICE)
    c = d.client(ALICE, sid)
    assert "ok" in c.file("write", PATH, text="hello")
    path = Path(setting(d, "effect_ledger"))
    away = path.with_name("away")
    name, _ = tools_worker(d)
    path.rename(away)
    assert c.file("read", PATH)["ok"]["text"] == "hello" and c.file("stat", PATH)["ok"]["size"] == 5
    assert c.file("list", "/users/alice/in") == {"ok": {"names": ["report.pdf"]}}
    assert d.post(ALICE, sid, "w", {"op": "file", "action": "write", "path": PATH, "text": "new"})[0] == 202
    until(lambda: not json.loads((d.dir / "health" / f"{name}.json").read_text())["ok"], what="the health report")
    assert c.file("read", PATH)["ok"]["text"] == "hello" and d.request(ALICE, sid, "w")["status"] != "done"
    away.rename(path)
    assert "ok" in d.done(ALICE, sid, "w")["result"] and c.file("read", PATH)["ok"]["text"] == "new"
