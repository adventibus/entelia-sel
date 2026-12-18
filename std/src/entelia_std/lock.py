"""The system's package lock (proposals/package-lifecycle.md §1).

A lock entry is ``{version, digest, types: {type: state_version}}`` for each package. The
Configurator holds the committed lock, and its ``upgrade`` and ``uninstall`` change it.

- **Digest.** The package's own files, as ``path,sha256=…`` lines (a wheel's RECORD format), sorted
  and hashed. From a wheel, it is read from the wheel. From an installed package, every file is
  hashed again from disk and must equal its RECORD entry, so the digest names the code that would
  run.
- **State version.** Each program's manifest entry may declare ``state: {version: N, accepts: [M,
  N]}``: the version of the states its code writes, and the range it reads. Without it, version 1
  and accepts [1, 1]. Each committed state says its own version too (``format``), so code that is
  given no lock finds out from the first state it reads (``unreadable``).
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
from functools import lru_cache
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
    st = program.get("state")
    if not isinstance(st, dict):
        st = {}
    version = st.get("version", 1)
    accepts = st.get("accepts", [version, version])
    return version, accepts


@lru_cache(maxsize=None)
def _reads(type_: str) -> tuple[int, int] | None:
    """The state versions the installed code of ``type_`` reads; None: not a type whose states say
    theirs, or its code is not here."""
    from entelia import packages
    try:
        package, _ = packages.spec(type_)
        state = getattr(packages.program(type_), "State")  # any program class: one without a State is caught below
        if "format" not in state.field_schemas():
            return None
    except (packages.PackageError, AttributeError):
        return None
    lo, hi = state_version(next(p for p in package.manifest["programs"] if p["type"] == type_))[1]
    return lo, hi


def unreadable(type_: str, state: Any) -> dict | None:
    """``{type, found, accepts}`` if the code here does not read this committed state of ``type_``: it
    is of another version, or says none (``found``: None). ``None`` if it does, or if this is not
    known here."""
    reads = _reads(type_)
    if reads is None:
        return None
    found = state.get("format") if isinstance(state, dict) else None
    if type(found) is int and reads[0] <= found <= reads[1]:
        return None
    return {"type": type_, "found": found, "accepts": list(reads)}


def told(why: dict) -> str:
    """``unreadable``'s answer in words."""
    lo, hi = why["accepts"]
    found = "of no recorded format" if why["found"] is None else f"of format {why['found']}"
    return (f"{why['type']}: its states are {found}, this code reads {lo if lo == hi else f'{lo} to {hi}'}; "
            "the data is unchanged (docs/operations/formats.md)")


def entry(manifest: dict, digest: str) -> dict:
    """A package's lock entry: its version, digest, each type's state version and operations'
    input schemas (what an upgrade must keep)."""
    return {"name": manifest["metadata"]["name"], "version": str(manifest["metadata"]["version"]), "digest": digest,
            "types": {p["type"]: state_version(p)[0] for p in manifest.get("programs", [])},
            "ops": {p["type"]: {op: spec.get("input_schema") or {}
                                for op, spec in ((p.get("description") or {}).get("operations") or {}).items()}
                    for p in manifest.get("programs", [])},
            "interop": manifest.get("interop") or {},
            "effects": {p["type"]: (p.get("description") or {}).get("effect") for p in manifest.get("programs", [])}}


NOTES = {"description", "title", "default", "examples", "$comment"}  # say nothing of what is accepted
LOWER = ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties")  # new may be lower
UPPER = ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties")  # new may be higher
HANDLED = {"type", "required", "properties", "additionalProperties", "items", "enum", "const", *LOWER, *UPPER}


def _types(schema: dict) -> set | None:
    t = schema.get("type")
    return None if t is None else {t} if isinstance(t, str) else set(t)


def _widens(old: Any, new: Any) -> bool:
    """Every input ``old`` accepts, ``new`` accepts too: checked conservatively. Only the keywords
    it understands may change, each in the widening direction; any other constraint must be the
    same in both. When in doubt, it is a narrowing."""
    if new in ({}, True) or new == old:
        return True
    if old is False:
        return True
    if not isinstance(old, dict) or not isinstance(new, dict):
        return False
    old = {k: v for k, v in old.items() if k not in NOTES}
    new = {k: v for k, v in new.items() if k not in NOTES}
    for k in set(old) | set(new):  # constraints it does not understand: unchanged, or narrowing
        if k not in HANDLED and old.get(k) != new.get(k):
            return False
    ot, nt = _types(old), _types(new)
    if nt is not None:  # new limits the type: old must have, to types new covers (an integer is a number)
        covered = nt | ({"integer"} if "number" in nt else set())
        if ot is None or not ot <= covered:
            return False
    if not set(new.get("required") or []) <= set(old.get("required") or []):
        return False
    if "enum" in new and ("enum" not in old or not all(v in new["enum"] for v in old["enum"])):
        return False
    if "const" in new and old.get("const", object()) != new["const"]:
        return False
    for k in LOWER:
        if k in new and (k not in old or new[k] > old[k]):
            return False
    for k in UPPER:
        if k in new and (k not in old or new[k] < old[k]):
            return False
    if "items" in new and not _widens(old.get("items", {}), new["items"]):
        return False
    op, np_ = old.get("properties") or {}, new.get("properties") or {}
    oa, na = old.get("additionalProperties", True), new.get("additionalProperties", True)
    for k, v in op.items():  # each property the old accepted: the new must accept it as well
        if not _widens(v, np_[k] if k in np_ else na):
            return False
    for k, v in np_.items():  # a property new names: what old accepted under that name (its extras)
        if k not in op and not _widens(oa, v):
            return False
    return _widens(oa, na)


def incompatible(locked: dict, new_manifest: dict) -> str | None:
    """Why ``new_manifest`` cannot replace the locked package; None if it can. Conservative: what
    cannot be shown compatible from the manifests (state versions, the SEL protocol, each type's
    declared effect class, each operation and its input schema) is refused."""
    if new_manifest.get("metadata", {}).get("name") != locked["name"]:
        return "another package"
    if "interop" in locked and (new_manifest.get("interop") or {}) != locked["interop"]:
        return "its protocol (interop) changed"
    programs = {p["type"]: p for p in new_manifest.get("programs", [])}
    for t, v in locked["types"].items():
        if t not in programs:
            return f"type {t} removed"
        lo, hi = state_version(programs[t])[1]
        if not lo <= v <= hi:
            return f"type {t}: state version {v} not accepted ({lo}..{hi})"
    for t, effect in (locked.get("effects") or {}).items():
        if effect != entry(new_manifest, "")["effects"].get(t):
            return f"type {t}: its effect class changed"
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
        for t, sp in ((sp["type"], sp) for sp in p.manifest.get("programs", [])):
            (lo, hi), v = state_version(sp)[1], want["types"].get(t)
            if v is not None and not lo <= v <= hi:
                bad.append(told({"type": t, "found": v, "accepts": [lo, hi]}))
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
