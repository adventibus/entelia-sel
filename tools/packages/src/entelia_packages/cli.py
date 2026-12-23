"""``entelia-packages``: the platform tool for Worker Package lifecycles
(proposals/package-switch.md C6; docs/spec/proposals/package-lifecycle.md §5).

    entelia-packages [options] status
    entelia-packages [options] withdraw <package>
    entelia-packages [options] allow <package>
    entelia-packages [options] uninstall <package> [--dry-run]
    entelia-packages [options] unhostable
    entelia-packages [options] switch <package> [--wheel <wheel>] [--abandon]
    entelia-packages [options] quiesce
    entelia-packages [options] references
    entelia-packages [options] purge (--keep <references.json>… | --no-backups) [--dry-run]
    entelia-packages [options] restore-reconcile [--prefix N --expected-generation G] [--lock <lock.json>]
    entelia-packages [options] recover [--lock <lock.json>]
    entelia-packages [options] check-lock <lock.json>

Options (or a JSON ``--config`` with the same names, ``_file`` for the token files):
``--engine URL``, ``--engine-admin-token FILE`` (the Engine's admin token), ``--admin-token FILE``
(the Admin User's alias token, ``admin``), ``--home DIR`` (tokens and hand-offs: private to the
operator), ``--artifacts DIR`` (``scripts/artifacts.py``'s output), ``--to END`` (the Admin User's end
toward the Configurator, ``bootstrap:lookup``), ``--on-handoff CMD`` (run after each hand-off, with
``ENTELIA_HANDOFF`` naming its file: the deployment starts or replaces that package's Workers).

- ``withdraw``/``allow``: the Configurator's decision, then every managed provider brought to it
  through the Admin User's administrative ends, in version order; complete once each acknowledged.
- ``uninstall``: needs the withdrawal complete; disables the package's credentials (E-10), then the
  Configurator ends hosting. Deletes nothing, ends no executor; prints the ``unhostable`` report.
  Refused, with nothing disabled, while the system's plan needs the package. ``--dry-run`` shows the
  executors that would wait.
- ``switch``: with ``--wheel``, prepares a switch to that wheel (in ``--artifacts``) and drives it
  ``prepared → fencing → activating → active``; without, continues the switch in progress from its
  committed phase. ``--abandon`` ends a switch still ``prepared``.
- ``quiesce``: every package credential disabled, the hand-offs withdrawn, the boundary checked
  (no credential enabled, the unrestricted ``worker_token_file`` token not accepted).
- ``purge``: inside a quiesced boundary only: deletes the package wheels no current lock, no lock
  at or after the horizon, no retained backup and no waiting executor needs. A purge cannot see the
  backups: give what each needs (``--keep``, the file ``references`` wrote when it was taken, or its
  lock), or say there is none (``--no-backups``).
- ``references``: the artifacts the system and its restorable points need, as JSON: keep it beside
  each backup of the store.
- ``restore-reconcile``: quiesce, restore (with ``--prefix``), check the artifacts, then new
  credentials for the restored lock's versions, unfinished switches continued, the policy synced.
  Without a Configurator yet (a new system), ``--lock`` names the lock to start from.
- ``recover``: disaster recovery, after the store was replaced by a backup. First, before the Engine
  serves that store: ``entelia-server credentials disable-all`` (a credential disabled after the
  backup is enabled in it). Then this: every credential disabled, new ones as ``restore-reconcile``.
- ``check-lock``: the restore check alone: every package of the lock is in ``--artifacts`` with its
  digest.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import zipfile

import yaml
from entelia.artifacts import ArtifactError

from .engine import ToolError
from .supervisor import Config, Supervisor, wheel_manifest


def _read(path: str | None) -> str:
    return Path(path).read_text().strip() if path else ""


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    a = argparse.ArgumentParser(prog="entelia-packages", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--config", type=Path)
    a.add_argument("--engine")
    a.add_argument("--engine-admin-token")
    a.add_argument("--admin-token")
    a.add_argument("--home")
    a.add_argument("--artifacts")
    a.add_argument("--to")
    a.add_argument("--on-handoff")
    sub = a.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("unhostable")
    sub.add_parser("quiesce")
    sub.add_parser("references")
    for cmd in ("withdraw", "allow"):
        sub.add_parser(cmd).add_argument("package")
    u = sub.add_parser("uninstall")
    u.add_argument("package")
    u.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("switch")
    s.add_argument("package")
    s.add_argument("--wheel", type=Path)
    s.add_argument("--abandon", action="store_true")
    p = sub.add_parser("purge")
    k = p.add_mutually_exclusive_group(required=True)
    k.add_argument("--keep", type=Path, action="append", default=[])
    k.add_argument("--no-backups", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    r = sub.add_parser("restore-reconcile")
    r.add_argument("--prefix", type=int)
    r.add_argument("--expected-generation", type=int)
    r.add_argument("--lock", type=Path)
    d = sub.add_parser("recover")
    d.add_argument("--lock", type=Path)
    c = sub.add_parser("check-lock")
    c.add_argument("lock", type=Path)
    return a.parse_args(argv)


def config(args: argparse.Namespace) -> Config:
    f = json.loads(args.config.read_text()) if args.config else {}

    def get(name: str, default=None):
        v = getattr(args, name)
        return v if v is not None else f.get(name, default)
    engine = get("engine")
    if not engine:
        raise SystemExit("entelia-packages: give --engine")
    return Config(engine=engine, engine_admin_token=_read(get("engine_admin_token") or f.get("engine_admin_token_file")),
                  admin_token=_read(get("admin_token") or f.get("admin_token_file")),
                  home=Path(get("home", ".entelia-packages")),
                  artifacts=Path(get("artifacts")) if get("artifacts") else None, to=get("to", "bootstrap:lookup"))


def main(argv: list[str] | None = None) -> None:
    args = parse(argv)
    if args.cmd == "check-lock":  # the restore check alone needs no Engine
        from entelia_std import lock as L
        if not args.artifacts:
            raise SystemExit("check-lock: give --artifacts")
        bad = L.restore_problems(json.loads(args.lock.read_text()), Path(args.artifacts) / "wheels")
        if bad:
            raise SystemExit("not restorable: " + "; ".join(bad))
        return
    cfg = config(args)

    def handed(h: dict) -> None:
        if args.on_handoff:
            subprocess.run(args.on_handoff, shell=True, check=True,
                           env={**os.environ, "ENTELIA_HANDOFF": str(Path(cfg.home) / "handoff" / f"{h['package'].replace('/', '.')}.json")})
    sup = Supervisor(cfg, on_handoff=handed, log=lambda m: print(m, file=sys.stderr))
    out: dict | list[dict]  # what the command answers, printed as JSON
    try:
        if args.cmd == "status":
            out = sup.status()
        elif args.cmd in ("withdraw", "allow"):
            out = sup.withdraw(args.package, args.cmd)
        elif args.cmd == "uninstall":
            out = sup.uninstall(args.package, args.dry_run)
        elif args.cmd == "references":
            out = sup.references()
        elif args.cmd == "unhostable":
            out = sup.unhostable()
        elif args.cmd == "switch":
            if args.abandon:
                out = sup.abandon(args.package)
            elif args.wheel:
                manifest, digest = wheel_manifest(args.wheel)
                out = sup.switch(args.package, manifest, digest)
            else:
                out = sup.switch(args.package)
        elif args.cmd == "quiesce":
            out = sup.quiesce()
            if out["problems"]:
                print(json.dumps(out, indent=1))
                sys.exit(1)
        elif args.cmd == "purge":
            out = sup.purge(args.keep, args.dry_run)
        elif args.cmd == "restore-reconcile":
            out = sup.restore_reconcile(args.prefix, args.expected_generation, args.lock)
        else:
            out = sup.recover(args.lock)
    except (ToolError, ArtifactError, zipfile.BadZipFile, yaml.YAMLError) as e:    # a wheel that is not what it says, or no wheel
        print(json.dumps({"refused": str(e)}))
        sys.exit(1)
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
