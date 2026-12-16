"""Worker Package artifacts (production.md D: artifacts, installation and hosting).

    python scripts/artifacts.py build   <out> [--sdk <entelia>/sdk/python]
    python scripts/artifacts.py lock    <out>
    python scripts/artifacts.py install <out>
    python scripts/artifacts.py catalog <out>
    python scripts/artifacts.py all     <out> [--sdk …]
    python scripts/artifacts.py add     <out> <project>

- ``build``: a wheel for the Entelia SDK, for ``entelia-std`` and for every package in
  ``packages/``, into ``<out>/wheels``.
- ``lock``: one lockfile per environment, ``<out>/locks/<env>.txt``: every distribution it
  needs, pinned with hashes. An environment is one package, except ``control``: ``core`` and
  ``session`` together, since the configurator (core) creates ``std.sessions``, a type without an
  initialization descriptor, made only where its code is installed (worker-package.md §5). The project's own wheels are named by their file (a
  direct reference): a public distribution of the same name can never be taken for them.
  Third-party dependencies (``cryptography``, ``pydantic-core``, … native wheels among them)
  come from the package index.
- ``install``: one virtual environment per environment, ``<out>/envs/<env>``, installed from its
  lockfile alone (``--require-hashes``): nothing of this repository's sources is on its path.
- ``catalog``: every package's metadata without its code (its manifest and initialization
  descriptors, taken from its wheel), ``<out>/catalog/<package>``: a Worker that creates a type it
  does not host knows it from there (``ENTELIA_CATALOG``, A4).

- ``lock``, after ``catalog`` and ``add``: ``<out>/lock.json``, the system's package lock (each
  package's entry: version, wheel digest, state versions, operations; ``entelia_std.lock``), given
  to bootstrap and, exported, to every Worker.
- ``check-lock <out> <lock.json>``: the restore check: every package of a (restored) lock is
  available among ``<out>/wheels`` with its locked digest; exits non-zero otherwise.
- ``wheelhouse``, after ``lock`` (and ``add``): every third-party wheel the lockfiles pin, by
  version and hash, downloaded into ``<out>/wheelhouse`` for this platform and Python. With it,
  ``install --offline`` needs no network: it installs from ``<out>/wheels`` and
  ``<out>/wheelhouse`` only, the hashes still required (gate item 27).
- ``prune <out> <lock.json>…``: deletes the package wheels in ``<out>/wheels`` that no given lock
  names (by package and digest). Give the current lock and the lock of every retained backup and
  restorable generation, which is kept beside the backup: a restore needs its lock's wheels
  (``check-lock``). The SDK's and ``entelia-std``'s wheels are never pruned. With no lock, nothing
  is deleted (directive F.2 #8: deleting an artifact is apart from withdrawal and uninstall).
- ``add``: an independent package (a project of its own, e.g. ``examples/acme-pdf``) after
  ``all``: its wheel, its lockfile, its environment and its catalog entry, the same way.

A Worker runs from its environment and hosts exactly its packages (``<env>/bin/entelia-worker
--packages entelia/<package>,…``; ``<out>/envs/<env>/packages.txt``).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
EXTRAS = {"workspace": "s3", "sandbox": "s3"}  # the extras each package's environment has
PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"


def packages() -> list[str]:
    return sorted(p.name for p in (ROOT / "packages").iterdir() if (p / "pyproject.toml").exists())


TOGETHER = {"control": ["core", "session"]}


def environments() -> dict[str, list[str]]:
    together = {p for ps in TOGETHER.values() for p in ps}
    return {**TOGETHER, **{p: [p] for p in packages() if p not in together}}


def run(*args: str) -> None:
    subprocess.run(args, check=True)


def build(out: Path, sdk: Path) -> None:
    wheels = out / "wheels"
    wheels.mkdir(parents=True, exist_ok=True)
    for src in [sdk, ROOT / "std", *(ROOT / "packages" / p for p in packages())]:
        run("uv", "build", "--wheel", "--quiet", "--out-dir", str(wheels), str(src))


def wheel(out: Path, dist: str) -> Path:
    found = sorted((out / "wheels").glob(f"{dist.replace('-', '_')}-*.whl"))
    if len(found) != 1:
        raise SystemExit(f"expected one wheel of {dist} in {out / 'wheels'}, found {[f.name for f in found]}")
    return found[0]


def lock(out: Path) -> None:
    locks = out / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    for env, ps in environments().items():
        lines = [f"entelia @ {wheel(out, 'entelia').as_uri()}", f"entelia-std @ {wheel(out, 'entelia-std').as_uri()}"]
        lines += [f"entelia-{p}{f'[{EXTRAS[p]}]' if p in EXTRAS else ''} @ {wheel(out, f'entelia-{p}').as_uri()}" for p in ps]
        req = locks / f"{env}.in"
        req.write_text("\n".join(lines) + "\n")
        run("uv", "pip", "compile", "--quiet", "--generate-hashes", "--python-version", PYTHON,
            "-o", str(locks / f"{env}.txt"), str(req))


def third_party(lockfile: Path) -> str:
    """The lockfile's entries that come from the package index (not the artifacts' own wheels),
    each with its hashes."""
    out, keep = [], True
    for line in lockfile.read_text().split("\n"):
        if line and not line.startswith((" ", "#")):
            keep = "file://" not in line
        if keep:
            out.append(line)
    return "\n".join(out)


def wheelhouse(out: Path) -> None:
    house = out / "wheelhouse"
    house.mkdir(parents=True, exist_ok=True)
    for lockfile in sorted((out / "locks").glob("*.txt")):
        req = house / f".{lockfile.stem}.txt"
        req.write_text(third_party(lockfile))
        run("uvx", "--quiet", "--from", "pip", "pip", "download", "--quiet", "--require-hashes", "--no-deps",
            "--only-binary=:all:", "--python-version", PYTHON, "--implementation", "cp", "--dest", str(house),
            "-r", str(req))
        req.unlink()


def offline_args(out: Path) -> list[str]:
    return ["--offline", "--no-index", "--find-links", str(out / "wheels"), "--find-links", str(out / "wheelhouse")]


def install(out: Path, offline: bool = False) -> None:
    for name, ps in environments().items():
        env = out / "envs" / name
        run("uv", "venv", "--quiet", "--clear", "--python", PYTHON, str(env))  # a new one, from the lockfile alone
        run("uv", "pip", "install", "--quiet", "--python", str(env / "bin" / "python"), "--require-hashes",
            *(offline_args(out) if offline else []), "-r", str(out / "locks" / f"{name}.txt"))
        (env / "packages.txt").write_text("\n".join(f"entelia/{p}" for p in ps) + "\n")


def extract(whl: Path, module: str, target: Path) -> str:
    """A package's metadata from its wheel (its manifest and descriptors, none of its code) into
    ``target``; the package's name."""
    with zipfile.ZipFile(whl) as z:
        prefix = f"{module}/"
        for name in z.namelist():
            rel = name[len(prefix):]
            if name.startswith(prefix) and (rel == "entelia.yaml" or (rel.startswith("init/") and rel.endswith(".json"))):
                (target / rel).parent.mkdir(parents=True, exist_ok=True)
                (target / rel).write_bytes(z.read(name))
    return yaml.safe_load((target / "entelia.yaml").read_text())["metadata"]["name"]


def package_lock(out: Path) -> None:
    """The lock of every package catalogued in ``out`` (its manifest from the catalog, its digest
    from its wheel)."""
    import json

    from entelia_std import lock as L
    entries = {}
    for d in sorted((out / "catalog").iterdir()):
        manifest = yaml.safe_load((d / "entelia.yaml").read_text())
        dist = "entelia-" + d.name if (ROOT / "packages" / d.name).exists() else d.name
        entries[manifest["metadata"]["name"]] = L.entry(manifest, L.wheel_digest(wheel(out, dist), dist.replace("-", "_")))
    (out / "lock.json").write_text(json.dumps(entries, indent=1, sort_keys=True))


def catalog(out: Path) -> None:
    for p in packages():
        extract(wheel(out, f"entelia-{p}"), f"entelia_{p}", out / "catalog" / p)


def add(out: Path, project: Path) -> None:
    """An independent package: built, locked, installed and catalogued as the standard ones are."""
    dist = tomllib.loads((project / "pyproject.toml").read_text())["project"]["name"]
    run("uv", "build", "--wheel", "--quiet", "--out-dir", str(out / "wheels"), str(project))
    whl = wheel(out, dist)
    (out / "locks").mkdir(parents=True, exist_ok=True)
    req = out / "locks" / f"{dist}.in"
    req.write_text("\n".join([f"entelia @ {wheel(out, 'entelia').as_uri()}",
                              f"entelia-std @ {wheel(out, 'entelia-std').as_uri()}", f"{dist} @ {whl.as_uri()}"]) + "\n")
    run("uv", "pip", "compile", "--quiet", "--generate-hashes", "--python-version", PYTHON,
        "-o", str(out / "locks" / f"{dist}.txt"), str(req))
    env = out / "envs" / dist
    run("uv", "venv", "--quiet", "--clear", "--python", PYTHON, str(env))  # a new one, from the lockfile alone
    run("uv", "pip", "install", "--quiet", "--python", str(env / "bin" / "python"), "--require-hashes",
        "-r", str(out / "locks" / f"{dist}.txt"))
    name = extract(whl, dist.replace("-", "_"), out / "catalog" / dist)
    (env / "packages.txt").write_text(name + "\n")


def prune(out: Path, locks: list[Path]) -> list[str]:
    """The package wheels named by none of ``locks``, deleted; their names."""
    import json

    from entelia_std import lock as L
    if not locks:
        raise SystemExit("prune: give the current lock and every retained backup's lock")
    kept = {(name, e.get("digest")) for f in locks for name, e in json.loads(f.read_text()).items()}
    gone = []
    for whl in sorted((out / "wheels").glob("*.whl")):
        dist = whl.name.split("-")[0].replace("_", "-")
        if dist in ("entelia", "entelia-std"):
            continue
        module = dist.replace("-", "_")
        with zipfile.ZipFile(whl) as z:
            manifest = z.read(f"{module}/entelia.yaml") if f"{module}/entelia.yaml" in z.namelist() else None
        if manifest is None:
            continue  # not a Worker Package
        name = yaml.safe_load(manifest)["metadata"]["name"]
        if (name, L.wheel_digest(whl, module)) not in kept:
            whl.unlink()
            gone.append(whl.name)
    return gone


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("step", choices=["build", "lock", "install", "catalog", "all", "add", "lock-file", "check-lock", "prune",
                                    "wheelhouse"])
    a.add_argument("out", type=Path)
    a.add_argument("project", type=Path, nargs="*", help="add: the independent package's project; check-lock: the lock "
                   "file; prune: the locks to keep")
    a.add_argument("--sdk", type=Path, default=ROOT.parent / "entelia" / "sdk" / "python")
    a.add_argument("--offline", action="store_true", help="install: from <out>/wheels and <out>/wheelhouse only")
    args = a.parse_args()
    out = args.out.resolve()
    if args.step in ("build", "all"):
        build(out, args.sdk.resolve())
    if args.step in ("lock", "all"):
        lock(out)
    if args.step in ("install", "all"):
        install(out, args.offline)
    if args.step == "wheelhouse":
        wheelhouse(out)
    if args.step in ("catalog", "all"):
        catalog(out)
    if args.step == "add":
        add(out, args.project[0].resolve())
    if args.step in ("all", "add", "lock-file"):
        package_lock(out)
    if args.step == "check-lock":
        import json

        from entelia_std import lock as L
        bad = L.restore_problems(json.loads(args.project[0].read_text()), out / "wheels")
        if bad:
            raise SystemExit("not restorable: " + "; ".join(bad))
    if args.step == "prune":
        for name in prune(out, args.project):
            print("pruned", name)


if __name__ == "__main__":
    main()
