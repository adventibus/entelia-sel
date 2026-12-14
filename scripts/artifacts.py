"""Worker Package artifacts (production.md D: artifacts, installation and hosting).

    python scripts/artifacts.py build   <out> [--sdk <entelia>/sdk/python]
    python scripts/artifacts.py lock    <out>
    python scripts/artifacts.py install <out>
    python scripts/artifacts.py catalog <out>
    python scripts/artifacts.py all     <out> [--sdk …]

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

A Worker runs from its environment and hosts exactly its packages (``<env>/bin/entelia-worker
--packages entelia/<package>,…``; ``<out>/envs/<env>/packages.txt``).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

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


def install(out: Path) -> None:
    for name, ps in environments().items():
        env = out / "envs" / name
        run("uv", "venv", "--quiet", "--python", PYTHON, str(env))
        run("uv", "pip", "install", "--quiet", "--python", str(env / "bin" / "python"), "--require-hashes",
            "-r", str(out / "locks" / f"{name}.txt"))
        (env / "packages.txt").write_text("\n".join(f"entelia/{p}" for p in ps) + "\n")


def catalog(out: Path) -> None:
    import zipfile
    for p in packages():
        target = out / "catalog" / p
        with zipfile.ZipFile(wheel(out, f"entelia-{p}")) as z:
            prefix = f"entelia_{p}/"
            for name in z.namelist():
                rel = name[len(prefix):]
                if name.startswith(prefix) and (rel == "entelia.yaml" or (rel.startswith("init/") and rel.endswith(".json"))):
                    (target / rel).parent.mkdir(parents=True, exist_ok=True)
                    (target / rel).write_bytes(z.read(name))


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("step", choices=["build", "lock", "install", "catalog", "all"])
    a.add_argument("out", type=Path)
    a.add_argument("--sdk", type=Path, default=ROOT.parent / "entelia" / "sdk" / "python")
    args = a.parse_args()
    out = args.out.resolve()
    if args.step in ("build", "all"):
        build(out, args.sdk.resolve())
    if args.step in ("lock", "all"):
        lock(out)
    if args.step in ("install", "all"):
        install(out)
    if args.step in ("catalog", "all"):
        catalog(out)


if __name__ == "__main__":
    main()
