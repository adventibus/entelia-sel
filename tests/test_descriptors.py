"""The standard types' initialization descriptors (worker-package.md §5): current with their state
classes (``scripts/descriptors.py --check``) and verified against the implementation — for the
default parameters and for an example of every parameter, the descriptor builds exactly the
initial state the program's own code builds and checks. A type with an initial predicate of its own
(``std.sessions``) has none."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from entelia import initialization, packages

HERE = Path(__file__).parent
REF = {"chan": {"alloc": [1, 0, 1]}, "sign": "+"}


def example(schema: dict):
    """A value the schema accepts, not the default one."""
    if "anyOf" in schema:
        return example(next(o for o in schema["anyOf"] if o.get("type") != "null"))
    if "enum" in schema:
        return schema["enum"][0]
    t = schema.get("type")
    if t == "endpoint":
        return REF
    if t == "object" and "properties" in schema:
        return {k: example(v) for k, v in schema["properties"].items() if k in schema.get("required", [])}
    if t == "object":
        extra = schema.get("additionalProperties", {})
        return {"k": example(extra)} if extra else {"k": 1}
    return {"array": [], "string": "s", "integer": 1, "boolean": True}.get(t, [])


def test_descriptors_are_current():
    subprocess.run([sys.executable, str(HERE.parent / "scripts" / "descriptors.py"), "--check"], check=True)


def test_descriptors_build_the_states_the_programs_build():
    seen = []
    for p in packages.installed().values():
        if not p.name.startswith("entelia/"):
            continue
        for sp in p.specs:
            d = packages.descriptor(sp.type)
            if d is None:
                assert sp.type == "std.sessions"
                continue
            samples = [{k: example(s)} for k, s in d["params"].items()]
            if "env" in d["params"]:
                samples += [{"env": {"pending": REF}}, {"env": {"self": True}}]
            initialization.verify(packages.program(sp.type), d, samples)
            seen.append(sp.type)
    assert len(seen) == 12


def test_the_third_partys_descriptor_is_its_own():
    sys.path.insert(0, str(HERE / "thirdparty"))
    try:
        from acme_echo import Echo
        d = json.loads((HERE / "thirdparty" / "acme_echo" / "init" / "acme.echo.json").read_text())
        assert initialization.dumps(Echo.descriptor()) == initialization.dumps(d)
        initialization.verify(Echo, d, [{}])
    finally:
        sys.path.remove(str(HERE / "thirdparty"))


def test_a_packages_descriptor_holds_none_of_seLs_internal_fields():
    """production.md A4: a descriptor holds the public initialization and the type's own fields.
    SEL's internal fields (``omit_defaults``) are encoded only when they differ from their
    defaults, so no initial state, and no descriptor, contains them: changing them changes no
    package's descriptor."""
    from entelia_std.tool import ToolState

    sys.path.insert(0, str(HERE / "thirdparty"))
    try:
        from acme_echo import Echo
        d = Echo.descriptor()
        own = set(Echo.State.field_schemas()) - set(ToolState.omit_defaults)
        assert set(d["state"]) <= own and not set(d["params"]) & set(ToolState.omit_defaults)
    finally:
        sys.path.remove(str(HERE / "thirdparty"))
