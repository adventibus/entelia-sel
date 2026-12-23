"""The system's package lock (proposals/package-lifecycle.md §1).

A lock entry is ``{version, digest, types: {type: state_version}, states: {type: [state_version]}, …}`` for
each package: ``types`` the locked version's, ``states`` every version its executors may still hold (each version
locked before: an executor that has not run since keeps its state). The
Configurator holds the committed lock, and its ``upgrade`` and ``uninstall`` change it.

The rules of the package standard (digest, state versions, compatible replacement) are entelia's
(``entelia.artifacts``, worker-package.md §9); this module adds SEL's lock and what SEL requires of a
replacement on top (its protocol, effect classes and operations).

- **Digest.** The package's own files, as ``path,sha256=…`` lines (a wheel's RECORD format), sorted
  and hashed. From a wheel, it is read from the wheel. From an installed package, every file is
  hashed again from disk and must equal its RECORD entry, so the digest names the code that would
  run.
- **State version.** Each program's manifest entry may declare ``state: {version: N, accepts: [M,
  N]}``: the version of the states its code writes, and the range it reads. Without it, version 1
  and accepts [1, 1]. Each committed state says its own version too (``format``), so code that is
  given no lock finds out from the first state it reads (``unreadable``).
- **Compatible upgrade.** For every type of the locked package, the new manifest still has the
  type, and its ``accepts`` contains every state version in ``states`` (existing states keep their
  meaning); the new entry keeps them (``successor``). It keeps every operation, and each new input schema requires no field the old one did
  not and keeps every old property with the same type (pending operations keep their meaning).
- **Hosting.** A Worker given a lock hosts a package only if its installed version and digest are
  the locked ones and its code reads every state version in ``states``.
"""

from __future__ import annotations

import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from entelia import artifacts
from entelia.artifacts import ArtifactError as LockError  # an installed package whose files differ from its record
from entelia.artifacts import installed_digest, state_version, successor, wheel_digest

__all__ = ["LockError", "entry", "hosting_problems", "incompatible", "installed_digest", "restore_problems",
           "state_version", "successor", "told", "unreadable", "wheel_digest"]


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
    return {**artifacts.entry(manifest, digest),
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
    if why := artifacts.incompatible(locked, new_manifest):  # the package standard's rule: types and state versions
        return why
    if "interop" in locked and (new_manifest.get("interop") or {}) != locked["interop"]:
        return "its protocol (interop) changed"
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
        held = want.get("states")
        if not isinstance(held, dict):
            bad.append(f"{p.name}: its lock entry records no state versions (an earlier lock format: lock it again)")
            continue
        for t, sp in ((sp["type"], sp) for sp in p.manifest.get("programs", [])):
            (lo, hi) = state_version(sp)[1]
            if stranded := [v for v in held.get(t, []) if not lo <= v <= hi]:
                bad.append(told({"type": t, "found": stranded[0], "accepts": [lo, hi]}))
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
    available as a wheel with the locked digest (``wheels``: the operator's artifacts). A wheel is a
    package's when the manifest it carries names that package and version: its file name is its
    distribution's, which need not follow the package's name (``ge/graph`` may come as
    ``graph_engineering-….whl``)."""
    carried: dict[tuple[str, str], list[Path]] = {}
    unreadable = []                         # not a zip, or a manifest that is no YAML mapping: reported, never raised
    for w in sorted(wheels.glob("*.whl")):
        try:
            manifest = artifacts.wheel_manifest(w)
        except LockError:
            continue                        # not a Worker Package: the SDK, the library
        except (zipfile.BadZipFile, yaml.YAMLError, OSError) as e:
            unreadable.append(f"{w.name}: {type(e).__name__}")
            continue
        meta = manifest.get("metadata") if isinstance(manifest, dict) else None
        if not isinstance(meta, dict):
            unreadable.append(f"{w.name}: a manifest without metadata")
            continue
        carried.setdefault((str(meta.get("name")), str(meta.get("version"))), []).append(w)
    bad = []
    for name, want in sorted(lock.items()):
        found = carried.get((name, str(want["version"])), [])
        if not found:
            bad.append(f"{name} {want['version']}: no wheel" + (f" (unreadable: {'; '.join(unreadable)})" if unreadable else ""))
            continue
        digests, broken = [], []
        for w in found:
            try:
                digests.append(wheel_digest(w))
            except (LockError, zipfile.BadZipFile, OSError) as e:   # a file differs from the wheel's RECORD, or none is there
                broken.append(str(e))
        if want.get("digest") and want["digest"] not in digests:
            bad.append(f"{name} {want['version']}: no wheel with the locked digest"
                       + (f" ({'; '.join(broken)})" if broken else ""))
    return bad
