"""Directive F.4: scale workloads, measured. Opt-in (``ENTELIA_SCALE=1``); each writes its
measurements to ``ENTELIA_SCALE_OUT`` (default: the test's directory) as JSON, one file per
workload, and prints a summary line. The deployment runs without the oracle's recorder
(``@pytest.mark.scale``): these runs measure, they do not check conformance (every other test
does), and the recorder would add its own latency and memory.

Sizes come from the environment, so the same workloads run small (to define the limits) and at
the directive's sizes (10,000 turns, 10,000 sessions; asked for before they are run):

- ``ENTELIA_SCALE_TURNS`` (default 1000): one conversation, scripted Model;
- ``ENTELIA_SCALE_SESSIONS`` (default 1000): sessions created, used once and ended, one after another;
- ``ENTELIA_SCALE_CONCURRENT`` (default ``8,32,128``): sessions at once, each opening a
  conversation and sending ``ENTELIA_SCALE_MESSAGES`` (default 3) messages.

Measured: per-request latency (p50, p95, p99; polled every 0.1 s, so finer values are not seen), the journal's length and the store's bytes on disk,
the live executors, the Agent's and the User executor's state bytes, and every process's
resident memory (engine, gateway, Workers)."""

from __future__ import annotations

import json
import os
import statistics
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

ALICE = "tok-alice"
pytestmark = [pytest.mark.skipif(os.environ.get("ENTELIA_SCALE") != "1", reason="scale runs: set ENTELIA_SCALE=1"),
              pytest.mark.scale, pytest.mark.definition(lambda doc: None, {"model": "chat"})]


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(p / 100 * len(xs)))], 3) if xs else 0.0


def rss_mb(pid: int) -> float:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        pass
    return 0.0


def disk_mb(path: Path) -> float:
    return round(sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) / 2**20, 1)


def measure(d) -> dict:
    """The deployment now: journal length, store bytes, live executors by type, state bytes, RSS."""
    headers = {"Authorization": f"Bearer {d.server.token('admin.token')}"}
    listed = httpx.get(f"{d.server.direct_url}/v1/admin/executors", headers=headers, timeout=120).json()["executors"]
    from entelia_std.protocol import state_of
    by_type: dict[str, int] = {}
    biggest: dict[str, int] = {}
    for e in listed:
        st = state_of(e["data"])
        t = st[0] if st else "other"
        by_type[t] = by_type.get(t, 0) + 1
        size = len(json.dumps(st[1] if st else e["data"], sort_keys=True))
        biggest[t] = max(biggest.get(t, 0), size)
    journal = httpx.get(f"{d.server.direct_url}/v1/admin/journal", params={"from": 1, "limit": 1},
                        headers=headers, timeout=60).json()["journal_length"]
    channels = httpx.get(f"{d.server.direct_url}/v1/admin/channels", headers=headers, timeout=120).json()
    rss = {"engine": rss_mb(d.server.process.pid)} if d.server.process else {}
    rss.update({n: rss_mb(p.pid) for n, p in d.workers.items()})
    rss["test+gateway"] = rss_mb(os.getpid())  # the gateway runs in the test's process
    return {"executors": sum(by_type.values()), "by_type": by_type, "state_bytes_max": biggest,
            "channels": len(channels.get("channels", channels)) if isinstance(channels, (dict, list)) else None,
            "journal_length": journal, "store_mb": disk_mb(d.server.dir), "rss_mb": rss}


def out_file(request, name: str) -> Path:
    base = Path(os.environ.get("ENTELIA_SCALE_OUT", str(Path(request.node.path).parent)))
    base.mkdir(parents=True, exist_ok=True)
    return base / f"scale-{name}.json"


def post(d, sid: str, key: str, timeout: float = 120, **body) -> tuple[dict, float]:
    t0 = time.monotonic()
    status, out = d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": key, **body})
    assert status == 202, out
    result = d.done(ALICE, sid, key, timeout=timeout)["result"]
    return result, time.monotonic() - t0


def test_one_long_conversation(deployment, request):
    """F.4: a long scripted conversation. The client releases what it has read every 10 turns
    (I0′), so U's record stays bounded; the Agent's state is bounded by compaction."""
    d = deployment
    n = int(os.environ.get("ENTELIA_SCALE_TURNS", "1000"))
    sid = d.session(ALICE)
    assert post(d, sid, "c1", op="open", seq=0)[0] == {"ok": {"conversation": "c1"}}
    lat, rows, t_start = [], [], time.monotonic()
    every = max(n // 10, 1)
    for k in range(1, n + 1):
        out, dt = post(d, sid, f"m{k}", op="message", conversation="c1", text=f"note {k} " + "n" * 200, seq=k)
        assert "ok" in out, out
        lat.append(dt)
        if k % 10 == 0:
            assert d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"op": "release", "below": k + 1})[0] == 202
        if k % every == 0:
            m = measure(d)
            m.update(turn=k, elapsed_s=round(time.monotonic() - t_start, 1),
                     p50=pct(lat[-every:], 50), p95=pct(lat[-every:], 95), p99=pct(lat[-every:], 99))
            rows.append(m)
            print("scale turns:", json.dumps({k2: m[k2] for k2 in ("turn", "elapsed_s", "p50", "p95", "p99", "executors", "journal_length", "store_mb", "rss_mb")}))
    result = {"workload": "turns", "turns": n, "rows": rows,
              "latency_s": {"p50": pct(lat, 50), "p95": pct(lat, 95), "p99": pct(lat, 99), "mean": round(statistics.mean(lat), 3)}}
    out_file(request, "turns").write_text(json.dumps(result, indent=1))
    agent = [r["state_bytes_max"].get("std.agent", 0) for r in rows]
    session = [r["state_bytes_max"].get("std.session", 0) for r in rows]
    assert max(agent) <= 2 * max(agent[:2]) + 16000, agent  # bounded: no growth with turns
    assert max(session) - min(session) <= 8000, session


def test_sessions_created_and_ended(deployment, request):
    """F.4: sessions created, used once (a task), and ended, one after another. Live executors
    must not accumulate: every session's executors end with it."""
    d = deployment
    n = int(os.environ.get("ENTELIA_SCALE_SESSIONS", "1000"))
    lat, rows, t_start = [], [], time.monotonic()
    every = max(n // 10, 1)
    base = measure(d)["executors"]
    for k in range(1, n + 1):
        t0 = time.monotonic()
        sid = d.session(ALICE)
        assert "ok" in post(d, sid, "c1", op="open", seq=0)[0]
        out, _ = post(d, sid, "m1", op="message", conversation="c1", text="hello", seq=1)
        assert "ok" in out, out
        assert post(d, sid, "e1", op="end", seq=2)[0] == {"ok": {}}
        # everything read: released, and the session ends what was made for it
        assert d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"op": "release", "below": 3})[0] == 202
        lat.append(time.monotonic() - t0)
        if k % every == 0:
            m = measure(d)
            m.update(sessions=k, elapsed_s=round(time.monotonic() - t_start, 1),
                     p50=pct(lat[-every:], 50), p95=pct(lat[-every:], 95), p99=pct(lat[-every:], 99))
            rows.append(m)
            print("scale sessions:", json.dumps({k2: m[k2] for k2 in ("sessions", "elapsed_s", "p50", "p95", "executors", "channels", "journal_length", "store_mb")}))
    result = {"workload": "sessions", "sessions": n, "baseline_executors": base, "rows": rows,
              "latency_s": {"p50": pct(lat, 50), "p95": pct(lat, 95), "p99": pct(lat, 99)}}
    out_file(request, "sessions").write_text(json.dumps(result, indent=1))
    live = [r["executors"] for r in rows]
    print("live executors per tenth:", live, "baseline", base)
    # ended sessions end their executors (within the scheduler's idle offer interval, 60 s): the
    # live count stays near the baseline plus the sessions of the last minute, never grows with n
    assert max(live[len(live) // 2:]) <= max(live[:len(live) // 2]) + 10, live


def test_concurrent_sessions(deployment, request):
    """F.4: increasing numbers of sessions at once, each opening a conversation and sending a few
    messages; throughput and latency per level."""
    d = deployment
    levels = [int(x) for x in os.environ.get("ENTELIA_SCALE_CONCURRENT", "8,32,128").split(",")]
    msgs = int(os.environ.get("ENTELIA_SCALE_MESSAGES", "3"))
    results = []
    for level in levels:
        sids = [d.session(ALICE) for _ in range(level)]
        lat: list[float] = []
        errors: list[str] = []
        lock = threading.Lock()

        def run(sid: str, lat: list = lat, errors: list = errors, lock: Any = lock) -> None:
            try:
                post(d, sid, "c1", op="open", seq=0, timeout=900)
                for j in range(msgs):
                    out, dt = post(d, sid, f"m{j}", op="message", conversation="c1", text=f"hello {j}", seq=j + 1, timeout=900)
                    with lock:
                        (lat.append(dt) if "ok" in out else errors.append(str(out)))
            except Exception as e:  # noqa: BLE001 — counted, the level reported
                with lock:
                    errors.append(f"{type(e).__name__}: {e}")
        t0 = time.monotonic()
        threads = [threading.Thread(target=run, args=(s,)) for s in sids]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        wall = time.monotonic() - t0
        m = measure(d)
        m.update(level=level, messages=len(lat), errors=len(errors), first_errors=errors[:3], wall_s=round(wall, 1),
                 throughput_msg_s=round(len(lat) / wall, 2), p50=pct(lat, 50), p95=pct(lat, 95), p99=pct(lat, 99))
        results.append(m)
        print("scale concurrent:", json.dumps({k: m[k] for k in ("level", "messages", "errors", "wall_s", "throughput_msg_s", "p50", "p95", "p99", "executors")}))
        for sid in sids:
            post(d, sid, "e1", op="end", timeout=900)
    out_file(request, "concurrent").write_text(json.dumps({"workload": "concurrent", "levels": results}, indent=1))
    assert all(r["errors"] == 0 for r in results), [(r["level"], r["first_errors"]) for r in results]
