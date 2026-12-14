"""The system's package lock (proposals/package-lifecycle.md §1).

A lock entry is ``{version, digest, types: {type: state_version}}`` for each package. The
Configurator holds the committed lock, and its ``upgrade`` and ``uninstall`` change it.

- **Digest.** The package's own files, as ``path,sha256=…`` lines (a wheel's RECORD format), sorted
  and hashed. From a wheel, it is read from the wheel. From an installed package, every file is
  hashed again from disk and must equal its RECORD entry, so the digest names the code that would
  run.
- **State version.** Each program's manifest entry may declare ``state: {version: N, accepts: [M,
  N]}``: the version of the states its code writes, and the range it reads. Without it, version 1
  and accepts [1, 1].
- **Compatible upgrade.** For every type of the locked package, the new manifest still has the
  type, and its ``accepts`` contains the locked state version (existing states keep their
  meaning). It keeps every operation, and each new input schema requires no field the old one did
  not and keeps every old property with the same type (pending operations keep their meaning).
- **Hosting.** A Worker given a lock hosts a package only if its installed version and digest are
  the locked ones.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata as md
import importlib.util
import zipfile
from pathlib import Path
from typing import Any


def _digest(lines: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()


def wheel_digest(wheel: Path, module: str) -> str:
    with zipfile.ZipFile(wheel) as z:
        record = next(n for n in z.namelist() if n.endswith(".dist-info/RECORD"))
        lines = [ln for ln in z.read(record).decode().splitlines() if ln.startswith(f"{module}/") and ",sha256=" in ln]
    return _digest([ln.rsplit(",", 1)[0] for ln in lines])


class LockError(Exception):
    """An installed package whose files differ from its record, or that is not the locked one."""


def installed_digest(module: str) -> str:
    """The digest of an installed package's files as they are on disk (each checked against its
    RECORD entry)."""
    spec = importlib.util.find_spec(module)
    origin = Path(spec.origin).resolve() if spec is not None and spec.origin else None
    dists = [d for d in md.distributions()
             if any(str(f) == f"{module}/__init__.py" and Path(f.locate()).resolve() == origin for f in d.files or [])]
    if len(dists) != 1:  # the distribution whose record has the module that would be imported
        raise LockError(f"{module}: not one installed distribution for {origin} ({[d.metadata['Name'] for d in dists]})")
    dist = dists[0]
    lines = []
    for f in dist.files or []:
        if not str(f).startswith(f"{module}/") or f.hash is None or f.hash.mode != "sha256":
            continue
        actual = base64.urlsafe_b64encode(hashlib.sha256(Path(f.locate()).read_bytes()).digest()).rstrip(b"=").decode()
        if actual != f.hash.value:
            raise LockError(f"{module}: {f} differs from its record")
        lines.append(f"{f},sha256={actual}")
    return _digest(lines)


def state_version(program: dict) -> tuple[int, list[int]]:
    st = program.get("state") if isinstance(program.get("state"), dict) else {}
    version = st.get("version", 1)
    accepts = st.get("accepts", [version, version])
    return version, accepts


def entry(manifest: dict, digest: str) -> dict:
    """A package's lock entry: its version, digest, each type's state version and operations'
    input schemas (what an upgrade must keep)."""
    return {"name": manifest["metadata"]["name"], "version": str(manifest["metadata"]["version"]), "digest": digest,
            "types": {p["type"]: state_version(p)[0] for p in manifest.get("programs", [])},
            "ops": {p["type"]: {op: spec.get("input_schema") or {}
                                for op, spec in ((p.get("description") or {}).get("operations") or {}).items()}
                    for p in manifest.get("programs", [])}}


def _widens(old: dict, new: dict) -> bool:
    """Every input the old schema accepts, the new one does (checked conservatively)."""
    if not set(new.get("required") or []) <= set(old.get("required") or []):
        return False
    op, np_ = old.get("properties") or {}, new.get("properties") or {}
    return all(k in np_ and (np_[k].get("type") == v.get("type")) for k, v in op.items())


def incompatible(locked: dict, new_manifest: dict) -> str | None:
    """Why ``new_manifest`` cannot replace the locked package; None if it can."""
    if new_manifest.get("metadata", {}).get("name") != locked["name"]:
        return "another package"
    programs = {p["type"]: p for p in new_manifest.get("programs", [])}
    for t, v in locked["types"].items():
        if t not in programs:
            return f"type {t} removed"
        lo, hi = state_version(programs[t])[1]
        if not lo <= v <= hi:
            return f"type {t}: state version {v} not accepted ({lo}..{hi})"
    new = entry(new_manifest, "")["ops"]
    for t, ops in locked["ops"].items():
        for op, schema in ops.items():
            if op not in new.get(t, {}):
                return f"operation {op} of {t} removed"
            if not _widens(schema, new[t][op]):
                return f"operation {op} of {t}: its input schema narrows"
    return None


def hosting_problems(lock: dict, packages: list[Any]) -> list[str]:
    """For a Worker about to host ``packages`` (``entelia.packages.Package``): those not locked as
    installed."""
    bad = []
    for p in packages:
        want = lock.get(p.name)
        if want is None:
            bad.append(f"{p.name}: not in the system's lock")
            continue
        if str(p.version) != want["version"]:
            bad.append(f"{p.name}: version {p.version}, locked {want['version']}")
            continue
        try:
            got = installed_digest(p.module)
        except LockError as e:
            bad.append(str(e))
            continue
        if want.get("digest") and got != want["digest"]:
            bad.append(f"{p.name}: installed files are not the locked ones")
    return bad


def restore_problems(lock: dict, wheels: Path) -> list[str]:
    """Before Workers resume on a restored generation: every package its lock names must be
    available as a wheel with the locked digest (``wheels``: the operator's artifacts)."""
    bad = []
    for name, want in sorted(lock.items()):
        dist = name.split("/", 1)[1] if name.startswith("entelia/") else name.replace("/", "-")
        dist = f"entelia-{dist}" if name.startswith("entelia/") else dist
        module = dist.replace("-", "_")
        found = [w for w in sorted(wheels.glob(f"{module}-{want['version']}-*.whl"))]
        if not found:
            bad.append(f"{name} {want['version']}: no wheel")
        elif want.get("digest") and all(wheel_digest(w, module) != want["digest"] for w in found):
            bad.append(f"{name} {want['version']}: no wheel with the locked digest")
    return bad
