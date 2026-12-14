"""Retiring a Worker Package, by the operator (directive F.2 #8; docs/plans/state-lifecycle.md).

    python scripts/packages.py withdraw  <engine> <admin-token> <package>
    python scripts/packages.py allow     <engine> <admin-token> <package>
    python scripts/packages.py executors <engine> <engine-admin-token> <package> [--lock <lock.json>]
    python scripts/packages.py uninstall <engine> <admin-token> <engine-admin-token> <package> [--wait S]

- ``withdraw`` / ``allow``: the Configurator's operations, through the Admin User executor
  (``<admin-token>``: the alias credential of ``admin``). Withdrawal stops new executors of the
  package's types; existing ones keep serving.
- ``executors``: how many executors of the package's types the Engine holds now, counted from the
  Engine's operator listing (``/v1/admin/executors``, ``<engine-admin-token>``), every executor
  whatever its activity.
- ``uninstall``: counts them as ``executors`` does (waiting up to ``--wait`` seconds for zero),
  then asks the Configurator to uninstall with the count it read. The Configurator refuses it
  unless the package is withdrawn, the count is 0 and no plan step names its types. The count is
  read after the withdrawal, so no new executor can appear between the count and the uninstall.

The Admin's end toward the Configurator is ``--to`` (default ``bootstrap:lookup``, the name the
standard definition gives it).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from pathlib import Path

import httpx

from entelia_std.protocol import state_of


def _token(path: Path) -> str:
    return path.read_text().strip()


def admin_call(engine: str, token: str, to: str, req: dict, timeout: float = 60.0) -> dict:
    """One keyed call by the Admin User through its end ``to``; its answer."""
    key = f"packages:{req['op']}:{os.urandom(6).hex()}"
    h = {"Authorization": f"Bearer {token}"}
    c = {"op": "call", "key": key, "to": to, "req": req}
    httpx.post(f"{engine}/v1/external/admin/inputs", headers=h, timeout=30,
               json={"input": base64.b64encode(json.dumps(c).encode()).decode()}).raise_for_status()
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        data = httpx.get(f"{engine}/v1/external/admin/data", headers=h, timeout=30).json()["data"]
        out = state_of(data)[1]["results"].get(key)
        if out is not None:
            return out
        time.sleep(0.2)
    raise SystemExit(f"no answer to {req['op']} within {timeout:.0f} s")


def package_types(engine: str, token: str, to: str, package: str) -> set[str]:
    """The package's types, from the Configurator's committed lock."""
    out = admin_call(engine, token, to, {"op": "lock"})
    entry = (out.get("ok") or {}).get("lock", {}).get(package)
    if entry is None:
        raise SystemExit(f"{package} is not in the system's lock: {out}")
    return set(entry["types"])


def count_executors(engine: str, engine_admin_token: str, types: set[str]) -> int:
    """Executors of ``types`` the Engine holds now (operator's listing, not recorded)."""
    r = httpx.get(f"{engine}/v1/admin/executors", timeout=60,
                  headers={"Authorization": f"Bearer {engine_admin_token}"})
    r.raise_for_status()
    n = 0
    for e in r.json()["executors"]:
        s = state_of(e["data"])
        if s and s[0] in types:
            n += 1
    return n


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("cmd", choices=["withdraw", "allow", "executors", "uninstall"])
    a.add_argument("engine")
    a.add_argument("tokens", type=Path, nargs="+", help="the admin token, then (executors, uninstall) the Engine's admin token")
    a.add_argument("--to", default="bootstrap:lookup")
    a.add_argument("--lock", type=Path, help="executors: the package's types from this lock file instead of the Configurator")
    a.add_argument("--wait", type=float, default=0.0)
    args = a.parse_args()
    *tokens, package = [str(t) for t in args.tokens]
    if args.cmd in ("withdraw", "allow"):
        [admin] = tokens
        print(json.dumps(admin_call(args.engine, _token(Path(admin)), args.to, {"op": args.cmd, "package": package})))
        return
    if args.cmd == "executors":
        [engine_admin] = tokens
        if args.lock is None:
            raise SystemExit("executors: give --lock (the exported lock) for the package's types")
        types = set(json.loads(args.lock.read_text())[package]["types"])
        print(count_executors(args.engine, _token(Path(engine_admin)), types))
        return
    admin, engine_admin = (_token(Path(t)) for t in tokens)
    types = package_types(args.engine, admin, args.to, package)
    until = time.monotonic() + args.wait
    n = count_executors(args.engine, engine_admin, types)
    while n and time.monotonic() < until:
        time.sleep(1.0)
        n = count_executors(args.engine, engine_admin, types)
    out = admin_call(args.engine, admin, args.to, {"op": "uninstall", "package": package, "executors": n})
    print(json.dumps({"executors": n, "answer": out}))
    sys.exit(0 if "ok" in out else 1)


if __name__ == "__main__":
    main()
