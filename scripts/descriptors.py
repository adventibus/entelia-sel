"""Writes (or, with --check, checks) the initialization descriptors of the standard types: for each
SEL package, ``init/<type>.json`` beside its manifest, for every type that has one
(``Std.descriptor``; worker-package.md §5). Run after changing a state class.

    python scripts/descriptors.py [--check]
"""

from __future__ import annotations

import sys

from entelia import initialization, packages


def descriptors() -> dict:
    """(path, text) of every standard descriptor, and the manifest entries naming them."""
    out = {}
    for p in packages.installed().values():
        if not p.name.startswith("entelia/") or not p.code:
            continue
        for sp in p.specs:
            d = packages.program(sp.type).descriptor()
            want = f"init/{sp.type}.json" if d is not None else None
            if sp.init != want:
                raise SystemExit(f"{p.name}: {sp.type} should have init: {want} in its manifest")
            if d is not None:
                out[p.root / want] = initialization.dumps(d)
    return out


def main() -> None:
    stale = []
    for path, text in descriptors().items():
        if not path.is_file() or path.read_text() != text:
            stale.append(path)
            if "--check" not in sys.argv:
                path.parent.mkdir(exist_ok=True)
                path.write_text(text)
    if stale and "--check" in sys.argv:
        raise SystemExit("stale descriptors: " + ", ".join(map(str, stale)))


if __name__ == "__main__":
    main()
