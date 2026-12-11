"""Initialization policies (docs/plans/sel-target.md §6.1): what a caller may set in an executor it
asks a provider for, and nothing else.

A policy for one type is ``{"init": template, "overrides": {field: schema}}``:

- the **template** is the provider's: every field the caller may not set, including every end.
  Ends are named by object tokens, ``{"$ref": "self"}``, ``{"$ref": "handover"}`` and
  ``{"$ref": "grant:<name>"}`` (``<name>``: one of the provider's grants). Object tokens are
  untouched by a registry's ``create``, which substitutes only the texts ``"$self"`` and
  ``"$grant:…"``, so a provider's templates pass through the definition that creates it.
- the **overrides** are the fields a caller may set, each with a schema: ``type`` (``string``,
  ``integer``, ``number``, ``boolean``, ``array``, ``object``), and optionally ``enum``,
  ``minimum``, ``maximum``, ``maxLength``, ``maxItems``.

A caller's ``def`` with a field outside ``overrides``, a value its schema refuses, or any end token
(object or text) is refused.
"""

from __future__ import annotations

from typing import Any

TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def is_token(v: Any) -> bool:
    """An end token of either form: an object ``{"$ref": …}`` or a text ``"$self"``,
    ``"$handover"``, ``"$grant:…"``."""
    if isinstance(v, dict):
        return "$ref" in v
    return isinstance(v, str) and (v in ("$self", "$handover") or v.startswith("$grant:"))


def has_token(v: Any) -> bool:
    if is_token(v):
        return True
    if isinstance(v, dict):
        return any(has_token(w) for w in v.values())
    if isinstance(v, list):
        return any(has_token(w) for w in v)
    return False


def tokens(v: Any) -> set[str]:
    """The object tokens of a template: ``{"self", "handover", "grant:<name>", …}``."""
    if isinstance(v, dict):
        if "$ref" in v:
            return {v["$ref"]} if isinstance(v["$ref"], str) else {""}
        return set().union(*(tokens(w) for w in v.values())) if v else set()
    if isinstance(v, list):
        return set().union(*(tokens(w) for w in v)) if v else set()
    return set()


def fill(v: Any, ends: dict[str, Any]) -> Any:
    """The template with every object token replaced by ``ends[token]``."""
    if isinstance(v, dict):
        if "$ref" in v:
            return ends[v["$ref"]]
        return {k: fill(w, ends) for k, w in v.items()}
    if isinstance(v, list):
        return [fill(w, ends) for w in v]
    return v


def valid(value: Any, schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    t = TYPES.get(schema.get("type"))
    if t is None or not isinstance(value, t) or (isinstance(value, bool) and schema.get("type") != "boolean"):
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if isinstance(value, (int, float)):
        if "minimum" in schema and value < schema["minimum"]:
            return False
        if "maximum" in schema and value > schema["maximum"]:
            return False
    if isinstance(value, str) and "maxLength" in schema and len(value) > schema["maxLength"]:
        return False
    if isinstance(value, list) and "maxItems" in schema and len(value) > schema["maxItems"]:
        return False
    return True


def refusal(definition: Any, policy: Any) -> str | None:
    """Why a caller's ``def`` is refused under ``policy``, or ``None``."""
    if not isinstance(definition, dict) or not isinstance(policy, dict):
        return "not_allowed"
    overrides = policy.get("overrides") or {}
    if has_token(definition):
        return "not_allowed"
    for field, value in definition.items():
        if field not in overrides or not valid(value, overrides[field]):
            return "not_allowed"
    return None
