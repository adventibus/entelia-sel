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


def compile_definition(d: Any, given: dict[str, Any] | None = None) -> list[dict]:
    """The configurator's plan for definition ``d`` with parameter values ``given``."""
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
    plan, done = [], set()
    pending = list(services)
    while pending:  # services in the order their grants need, the written order otherwise
        name = next((n for n in pending if _grants(services[n].get("init") or {}) <= done), None)
        if name is None:
            raise DefinitionError(f"unresolvable grants among {pending}")
        svc = services[name]
        if not isinstance(svc, dict) or not isinstance(svc.get("type"), str):
            raise DefinitionError(f"service {name!r}: no type")
        init = _params(svc.get("init") or {}, values)
        if svc["type"] == "std.provider":  # its policies' schemas, checked when configured
            for t, pol in (init.get("policies") or {}).items():
                why = policy.malformed(pol)
                if why is not None:
                    raise DefinitionError(f"service {name!r}: the policy for {t}: {why}")
        needs = sorted(_grants(init))
        unknown = [n for n in needs if n not in services]
        if unknown:
            raise DefinitionError(f"service {name!r} grants unknown services {unknown}")
        move = list(svc.get("move") or [])
        if not set(move) <= set(needs):
            raise DefinitionError(f"service {name!r} moves what it is not granted: {move}")
        req = {"op": "create", "name": name, "type": svc["type"], "init": init, "move": move}
        if "description" in svc:
            req["desc"] = svc["description"]
        plan.append({"id": f"create:{name}", "to": "root", "req": req, "after": [f"create:{n}" for n in needs]})
        done.add(name)
        pending.remove(name)
    return plan


def types(plan: list[dict]) -> list[str]:
    """The program types a plan composes: each created type and every ``type`` its init names."""
    found: list[str] = list(BOOTSTRAP_TYPES)

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            if isinstance(v.get("type"), str):
                found.append(v["type"])
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    for step in plan:
        found.append(step["req"]["type"])
        walk(step["req"]["init"])
    return sorted(set(found))


def diagnose(plan: list[dict]) -> list[str]:
    """Notes on the plan's types from the manifests known here; never a refusal."""
    t = types(plan)
    notes = [f"type {x} is not known here (installed elsewhere?)" for x in packages.unknown(t)]
    notes += [f"{i}, required by {', '.join(ts)}, is provided by no type of the plan: it must come from "
              "outside it (an existing registry, a provider, a later delivery)" for i, ts in packages.unmet(t).items()]
    return notes


def load(path: str | Path, given: dict[str, Any] | None = None) -> list[dict]:
    """The plan of the definition in the YAML file ``path``."""
    return compile_definition(yaml.safe_load(Path(path).read_text()), given)
