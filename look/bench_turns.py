"""SEL as it is against the prototypes: the same conversations on the real Engine.

    python bench_turns.py [--rounds 3] [--talks 8] [--turns 10] [--isolation thread,process] [--what hello,two,child]
"""
import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).parent
TICK = os.sysconf("SC_CLK_TCK")


def family(pid):
    kids = [int(x) for t in Path(f"/proc/{pid}/task").iterdir() for x in (t / "children").read_text().split()]
    return [pid, *(p for k in kids for p in family(k))]


def cpu(pid):
    total = 0
    for p in family(pid):
        f = Path(f"/proc/{p}/stat").read_text().rsplit(")", 1)[1].split()
        total += int(f[11]) + int(f[12])
    return total / TICK


def pss(pid):
    return sum(int(line.split()[1]) for p in family(pid) for line in Path(f"/proc/{p}/smaps_rollup").read_text().splitlines()
               if line.startswith("Pss:")) / 1024


def one(args):
    """In a process of its own, with ``BENCH`` set: one system, one run."""
    from entelia import codec
    from entelia.raw import Endpoint
    from entelia.testing import free_port
    from entelia.wire import Init, Payload
    from entelia.client import AdminClient, ExternalClient
    from entelia_std import effects, effects_admin

    import bench_programs as B
    d = Path(tempfile.mkdtemp(prefix="turns-", dir=args.dir))
    ns = effects.new_namespace()
    effects_admin.create(d / "ledger.sqlite", ns)
    (d / "cfg.json").write_text(json.dumps({"effect_ledger": str(d / "ledger.sqlite"), "system_namespace": ns}))
    executors, channels, exposure = [], [], {}
    for t in range(args.talks):
        e, c = 6 * t, 5 * t
        end = lambda k: Endpoint(Init(c + k), "+")  # noqa: B023, E731
        for i, p in enumerate((B.User.initial(B.UserState(end(0))), B.agent(end(1), end(3)),
                               B.registry({"model": end(2), "workspace": end(3), "agents": end(4)}),
                               B.rest(B.Script), B.rest(B.Files), B.rest(B.Provider))):
            executors.append({"id": e + i, "data": p.to_json()})
        for k, (a, b) in enumerate(((0, 1), (1, 2), (2, 3), (B.HOLDS_FILES, 4), (2, 5))):
            channels.append({"id": c + k, "plus": {"owner": e + a, "payload": []}, "minus": {"owner": e + b, "payload": []}})
        exposure[f"u{t}"] = e
    (d / "m0.json").write_text(json.dumps({"executors": executors, "channels": channels, "exposure": exposure}))
    port = free_port()
    (d / "aliases").mkdir()
    for a in exposure:
        (d / "aliases" / a).write_text(f"{a}-token")
    (d / "server.toml").write_text(f'[store]\npath = "state.db"\n[server]\nlisten = "127.0.0.1:{port}"\n[log]\nlevel = "warn"\nformat = "text"\n')
    server = os.environ["ENTELIA_SERVER_BIN"]
    subprocess.run([server, "init", "--initial", "m0.json", "--config", "server.toml"], cwd=d, check=True, capture_output=True)
    log = open(d / "log", "ab")
    engine = subprocess.Popen([server, "serve", "--config", "server.toml"], cwd=d, stdout=log, stderr=log)
    url, worker = f"http://127.0.0.1:{port}", None
    try:
        for _ in range(200):
            try:
                admin = AdminClient(url, (d / "admin.token").read_text().strip())
                admin.executors()
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.05)
        worker = subprocess.Popen([sys.executable, str(HERE / "bench_worker.py"), url, (d / "worker.token").read_text().strip(), args.isolation,
                                   str(args.slots), str(d / "cfg.json"), str(d / "notes")], stdout=log, stderr=log)
        ext = [ExternalClient(url, f"{a}-token") for a in exposure]

        def users():
            out = []
            for x in admin.executors():
                t, v = codec.decode_typed(Payload.from_json(x["data"]))
                if t == "t.user":
                    out.append(B.UserState.from_value(v))
            return out

        def notes():
            return [json.loads(x) for x in (d / "notes").read_text().splitlines()] if (d / "notes").exists() else []

        def ask(texts, n):
            for x, name in zip(ext, exposure):
                x.submit(name, next(iter(dict(B.Ask(texts).payload().items()))))
            end = time.monotonic() + 300
            while min(len(u.took) for u in users()) < n:
                assert time.monotonic() < end and worker.poll() is None, (d / "log").read_text()[-3000:]
                time.sleep(0.1)
            finished = time.time()
            while (k := sum(x[1] == "commit" for x in notes())) is not None:      # what is tidied up after the answer counts too
                time.sleep(0.6)
                if k == sum(x[1] == "commit" for x in notes()):
                    return finished

        ask(["hello"], 1)                       # its start, discovery included, is not measured
        started, w0, e0 = time.time(), cpu(worker.pid), cpu(engine.pid)
        finished = ask([args.what] * args.turns, 1 + args.turns)
        w1, e1 = cpu(worker.pid), cpu(engine.pid)
        us = users()
        assert not any(u.wrong for u in us), [u.wrong for u in us][:2]
        rows = [x for x in notes() if x[0] >= started]
        commits = sorted(x[2] for x in rows if x[1] == "commit")
        took = sorted(t / 1000 for u in us for t in u.took[1:])
        n = args.talks * args.turns
        pct = lambda v, q: v[min(len(v) - 1, int(q * len(v)))]  # noqa: E731
        print(json.dumps({"commits/turn": len(commits) / n, "turns/s": n / (finished - started), "commits/s": len(commits) / (finished - started),
                          "turn p50 ms": pct(took, .5), "turn p95 ms": pct(took, .95), "turn p99 ms": pct(took, .99),
                          "commit p50 ms": pct(commits, .5), "commit p95 ms": pct(commits, .95), "commit p99 ms": pct(commits, .99),
                          "worker CPU ms/turn": (w1 - w0) * 1000 / n, "engine CPU ms/turn": (e1 - e0) * 1000 / n,
                          "KiB sent/turn": sum(x[3] for x in rows) / n / 1024, "KiB received/turn": sum(x[4] for x in rows) / n / 1024,
                          "worker MiB": pss(worker.pid), "engine MiB": pss(engine.pid)}))
    finally:
        for p in (worker, engine):
            if p:
                p.terminate()
                p.wait(30)
        shutil.rmtree(d, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--talks", type=int, default=8)
    ap.add_argument("--turns", type=int, default=10)
    ap.add_argument("--slots", type=int, default=8)
    ap.add_argument("--isolation", default="thread,process")
    ap.add_argument("--what", default="hello,two,child")
    ap.add_argument("--dir", default="/dev/shm")
    ap.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.one:
        return one(args)
    print(f"# {args.talks} conversations, {args.turns} turns each, {args.slots} slots, median of {args.rounds} rounds (old and new in turn), "
          f"store in {args.dir}, {os.cpu_count()} CPUs, load {os.getloadavg()[0]:.1f}, Engine {os.environ['ENTELIA_SERVER_BIN']}")
    for isolation in args.isolation.split(","):
        for what in args.what.split(","):
            got = {"old": [], "new": []}
            for _ in range(args.rounds):
                for v in got:
                    r = subprocess.run([sys.executable, __file__, "--one", "--isolation", isolation, "--what", what, "--talks", str(args.talks),
                                        "--turns", str(args.turns), "--slots", str(args.slots), "--dir", args.dir],
                                       env={**os.environ, "BENCH": v}, capture_output=True, text=True)
                    if r.returncode:
                        sys.exit(f"{v} {what} {isolation}\n{r.stdout[-500:]}\n{r.stderr[-3500:]}")
                    got[v].append(json.loads(r.stdout.splitlines()[-1]))
            print(f"\n{what}, {isolation}\n| | old | new | new/old |\n|---|---|---|---|")
            for k in got["old"][0]:
                a, b = (statistics.median(x[k] for x in got[v]) for v in ("old", "new"))
                print(f"| {k} | {a:.1f} | {b:.1f} | {b / a:.2f} |" if a else f"| {k} | {a:.1f} | {b:.1f} | |", flush=True)


if __name__ == "__main__":
    main()
