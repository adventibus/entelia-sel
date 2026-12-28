"""System definitions (docs/plans/sel-target.md §8): a YAML document compiled into the plan the
configurator runs (``std.configurator``). Names in a definition are not ends: every end is obtained
by the configurator's ordinary calls.

```yaml
apiVersion: entelia.adventibus.com/v1
kind: SystemDefinition
metadata: {name: standard-agent-system}
parameters:                      # values given at install; "${name}" as a whole value
  workspace_root: {type: string}
  model_script: {type: string, default: summarize}
services:                        # Root entries, created in the order their grants need
  model:     {type: std.model, init: {script: "${model_script}"}, description: {kind: model}}
  sandbox:   {type: std.provider, init: {policies: {std.sandbox: {init: {}, overrides: {}}}}}
  sessions:  {type: std.sessions, init: {grants: {model: "$grant:model"}}, move: [workspace]}
```

Each service becomes a step ``create`` on Root (``create:<name>``): ``init`` as written, with
``"$self"`` and ``"$grant:<entry>"`` for the registry's ``create`` (Core C11.1), ``move`` and
``description``. A service runs after every service its ``"$grant:"`` placeholders name. Parameter
values are checked against their schemas (``entelia_core.policy``) before anything is sent.

**A provider's administrative end** (proposals/package-switch.md C3, Option A). Each ``std.provider``
service gets an end ``admin`` at creation, whose dual the Admin User keeps. Three steps make it:
``admin:<name>``, a ``lookup`` of the configurator's own Root entry with ``pair`` (the configurator
then holds both ends of a new channel); ``register:<name>.admin``, the peer end registered in Root
as ``<name>.admin``; and the provider's ``create`` with ``init.admin = "$grant:<name>.admin"`` and
that entry in ``move`` (the entry's own end moves to the provider and leaves the table). The other
end stays with the configurator under ``admin:<name>`` and is given back with the run's ``left``
ends: the Admin User keeps it as ``<run key>:admin:<name>`` (``bootstrap:run:admin:<name>``).

**Auth's operator settlement end** (admin.md B.9 change 3). Each ``std.auth`` service gets, by the same
pairing, an end ``operator`` for settlement only (``unsettled``, ``resolve``): steps ``settle:<name>`` and
``register:<name>.settle``, ``init.operator = "$grant:<name>.settle"`` with that entry in ``move``. Its
``admins`` are as written. The Admin User keeps the other end as ``bootstrap:run:settle:<name>``.

``diagnose(plan)`` reads the installed packages' manifests (never their code) for the program
types the plan names — the services' types, every ``type`` in their inits (what they create:
``std.sandbox``, ``std.agent``, …) and the bootstrap's — and reports types not known here and
interfaces none of them provides. It is a diagnostic only (worker-package.md §4): a type may be
installed on another machine, and an interface may be served by an executor outside the plan,
reached through an existing registry, a provider or an end delivered later. Nothing is refused for it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from entelia import packages

from . import policy

BOOTSTRAP_TYPES = ["std.admin", "std.registry", "std.configurator"]
HOSTED = ["std.wait"]  # spawned by timed executors whatever the plan (timing.md B): hosted and in every plan
CONFIGURATOR = "configurator"  # the configurator's Root entry (entelia_core.bootstrap)
PROVIDER = "std.provider"
PAIRED = {PROVIDER: ("admin", "admin"), "std.auth": ("settle", "operator")}  # type: (role, init field) of the end made


def admin_steps(name: str, configurator: str = CONFIGURATOR, role: str = "admin") -> tuple[list[dict], str]:
    """The steps that make service ``name``'s end of ``role`` (a provider's administrative end, C3; Auth's
    settlement end), and the Root entry its create moves into the service."""
    entry = f"{name}.{role}"
    return [{"id": f"{role}:{name}", "to": "root", "req": {"op": "lookup", "name": configurator}, "pair": True},
            {"id": f"register:{entry}", "to": "root", "req": {"op": "register", "name": entry},
             "give": f"{role}:{name}:peer", "after": [f"{role}:{name}"]}], entry
SCHEMAS = ("descriptions", "overrides", "operations")  # JSON Schemas and descriptions: their "type" is not a program's


class DefinitionError(Exception):
    """A definition that is malformed, or parameters it refuses."""


def _params(v: Any, values: dict[str, Any]) -> Any:
    if isinstance(v, str) and v.startswith("${") and v.endswith("}"):
        name = v[2:-1]
        if name not in values:
            raise DefinitionError(f"unknown parameter {name!r}")
        return values[name]
    if isinstance(v, dict):
        return {k: _params(w, values) for k, w in v.items()}
    if isinstance(v, list):
        return [_params(w, values) for w in v]
    return v


def _grants(v: Any) -> set[str]:
    if isinstance(v, str) and v.startswith("$grant:"):
        return {v[len("$grant:"):]}
    if isinstance(v, dict):
        return set().union(*(_grants(w) for w in v.values())) if v else set()
    if isinstance(v, list):
        return set().union(*(_grants(w) for w in v)) if v else set()
    return set()


def type_description(type_: str) -> dict:
    """What a type's package declares callers see of it (its manifest's ``description``: e.g. its
    operations with their input schemas): ``{}`` for a type not known here or declaring none. A
    description grants nothing (SEL8)."""
    try:
        pkg, _ = packages.spec(type_)
    except packages.PackageError:
        return {}
    d = next((p.get("description") for p in pkg.manifest.get("programs") or [] if p.get("type") == type_), None)
    return dict(d) if isinstance(d, dict) else {}


def described(type_: str | None, desc: Any) -> Any:
    """A definition's description of a service, over its type's own (the definition's keys win)."""
    return {**type_description(type_), **desc} if isinstance(type_, str) and isinstance(desc, dict) else desc


def session_descriptions(init: dict, services: dict) -> dict:
    """A Session Provider's descriptions, each over the type of the service it names: a shared or
    scoped entry's granted service, a provisioned entry's ``call.type``, a session entry's ``type``."""
    def type_of(entry: dict) -> str | None:
        if entry.get("kind") in ("shared", "scoped"):
            grant = (init.get("grants") or {}).get(entry.get("grant"))
            name = grant[len("$grant:"):] if isinstance(grant, str) and grant.startswith("$grant:") else None
            return (services.get(name) or {}).get("type") if name else None
        if entry.get("kind") == "provisioned":
            return (entry.get("call") or {}).get("type")
        return entry.get("type")
    types = {e.get("name"): type_of(e) for e in init.get("services") or [] if isinstance(e, dict)}
    return {n: described(types.get(n), d) for n, d in (init.get("descriptions") or {}).items()}


def compile_definition(d: Any, given: dict[str, Any] | None = None, approved: list[str] | None = None,
                       approved_at: int = 0) -> list[dict]:
    """The configurator's plan for definition ``d`` with parameter values ``given``. ``approved``: the lock's types,
    given to every ``std.registry`` service whose ``init`` names none, at version ``approved_at`` (the lock's
    generation; registry.md §2, D2)."""
    if not isinstance(d, dict) or d.get("apiVersion") != "entelia.adventibus.com/v1" or d.get("kind") != "SystemDefinition":
        raise DefinitionError("not a SystemDefinition")
    given = dict(given or {})
    values = {}
    for name, schema in (d.get("parameters") or {}).items():
        if name in given:
            value = given.pop(name)
        elif isinstance(schema, dict) and "default" in schema:
            value = schema["default"]
        else:
            raise DefinitionError(f"parameter {name!r} is required")
        bare = {k: v for k, v in schema.items() if k != "default"} if isinstance(schema, dict) else schema
        if not policy.valid(value, bare):  # the SDK's checker; ``default`` is the definition's own
            raise DefinitionError(f"parameter {name!r}: {value!r} does not match {schema}")
        values[name] = value
    if given:
        raise DefinitionError(f"unknown parameters {sorted(given)}")
    services = d.get("services") or {}
    if not isinstance(services, dict) or not services:
        raise DefinitionError("no services")
    plan, done = [], set[str]()
    pending = list(services)
    while pending:  # services in the order their grants need, the written order otherwise
        name = next((n for n in pending if _grants(services[n].get("init") or {}) <= done), None)
        if name is None:
            raise DefinitionError(f"unresolvable grants among {pending}")
        svc = services[name]
        if not isinstance(svc, dict) or not isinstance(svc.get("type"), str):
            raise DefinitionError(f"service {name!r}: no type")
        init = _params(svc.get("init") or {}, values)
        if svc["type"] == "std.registry" and approved is not None and "approved" not in init:
            init = {**init, "approved": sorted(approved), "approved_at": approved_at}
        if svc["type"] == "std.sessions" and isinstance(init.get("descriptions"), dict):
            init = {**init, "descriptions": session_descriptions(init, services)}
        if svc["type"] == "std.provider":  # its policies' schemas, checked when configured; and those of the
            todo = [("", init.get("policies") or {})]  # Providers below, written as a $template (provider.md §2)
            while todo:
                at, pols = todo.pop()
                for t, pol in (pols.items() if isinstance(pols, dict) else ()):
                    why = policy.malformed(pol)
                    if why is not None:
                        raise DefinitionError(f"service {name!r}: the policy for {at}{t}: {why}")
                    below = (pol.get("init") or {}).get("policies") if t == PROVIDER else None
                    if policy.is_template(below):
                        todo.append((f"{at}{t} > ", below[policy.TEMPLATE]))
        needs = sorted(_grants(init))
        unknown = [n for n in needs if n not in services]
        if unknown:
            raise DefinitionError(f"service {name!r} grants unknown services {unknown}")
        move = list(svc.get("move") or [])
        if not set(move) <= set(needs):
            raise DefinitionError(f"service {name!r} moves what it is not granted: {move}")
        after = [f"create:{n}" for n in needs]
        if svc["type"] in PAIRED:  # a provider's administrative end (C3); Auth's settlement end (B.9 change 3)
            role, field = PAIRED[svc["type"]]
            if field in init:
                raise DefinitionError(f"service {name!r}: its {field} end is made by the plan")
            steps, entry = admin_steps(name, role=role)
            if entry in services:
                raise DefinitionError(f"service {entry!r}: the name of {name!r}'s {field} entry")
            plan += steps
            init = {**init, field: f"$grant:{entry}"}
            move = [*move, entry]
            after.append(steps[-1]["id"])
        req = {"op": "create", "name": name, "type": svc["type"], "init": init, "move": move}
        if "description" in svc:
            req["desc"] = described(svc["type"], svc["description"])
        plan.append({"id": f"create:{name}", "to": "root", "req": req, "after": after})
        done.add(name)
        pending.remove(name)
    return plan


def types(plan: list[dict]) -> list[str]:
    """The program types a plan composes: the bootstrap's and ``std.wait`` (admin.md B.9 change 2), each created
    type, every ``type`` its init names, and every type a provider's ``policies`` lets it make."""
    found: list[str] = [*BOOTSTRAP_TYPES, *HOSTED]

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            if isinstance(v.get("type"), str):
                found.append(v["type"])
            pols = v.get("policies")
            pols = pols[policy.TEMPLATE] if policy.is_template(pols) else pols  # a later Provider's (provider.md §2)
            if isinstance(pols, dict):
                found.extend(t for t in pols if isinstance(t, str))
            for k, x in v.items():
                if k not in SCHEMAS:
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    for step in plan:
        if step.get("req", {}).get("op") != "create":
            continue
        found.append(step["req"]["type"])
        walk(step["req"].get("init"))
    return sorted(set(found))


def diagnose(plan: list[dict]) -> list[str]:
    """Notes on the plan's types from the manifests known here; never a refusal."""
    t = types(plan)
    notes = [f"type {x} is not known here (installed elsewhere?)" for x in packages.unknown(t)]
    notes += [f"{i}, required by {', '.join(ts)}, is provided by no type of the plan: it must come from "
              "outside it (an existing registry, a provider, a later delivery)" for i, ts in packages.unmet(t).items()]
    return notes


def load(path: str | Path, given: dict[str, Any] | None = None, approved: list[str] | None = None) -> list[dict]:
    """The plan of the definition in the YAML file ``path``."""
    return compile_definition(yaml.safe_load(Path(path).read_text()), given, approved)
