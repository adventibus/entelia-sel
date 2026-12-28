"""Initialization policies (docs/plans/sel-target.md §6.1): what a caller may set in an executor it
asks a provider for, and nothing else.

A policy for one type is ``{"init": template, "overrides": {field: schema}, "all"?: schema, "manage"?: bool}``:

- the **template** is the provider's: every field the caller may not set, including every end.
  Ends are named by object tokens, ``{"$ref": "self"}``, ``{"$ref": "handover"}`` and
  ``{"$ref": "grant:<name>"}`` (``<name>``: one of the provider's grants). Object tokens are
  untouched by a registry's ``create``, which substitutes only the texts ``"$self"`` and
  ``"$grant:…"``, so a provider's templates pass through the definition that creates it.
- **Only the executor made now is filled** (provider.md §2). A template is filled for the one executor a ``prov``
  makes: its object tokens at any depth are that executor's ends. A subtree marked ``{"$template": value}`` is not
  this executor's: it is data for a Provider made here to use later (a ``std.provider`` child's ``policies``), so
  filling takes the marker off, one level, and keeps ``value`` exactly as written, its tokens unresolved and not
  counted among the ends this one needs. A further ``$template`` inside it is the next level's. So a right this
  Provider holds never ends up inside a template another Provider fills.
- the **overrides** are the fields a caller may set, each with a schema; ``all``, optional, is a
  schema over the final parameters — the template with the caller's ``def`` over it, every end
  token standing for an end — for rules across fields. Schemas are checked by the SDK's
  one checker (``entelia.initialization``: the same vocabulary as initialization descriptors,
  fail-closed). A policy using a keyword outside it is malformed: a definition carrying it is
  refused when loaded (``malformed``), and a provider holding it refuses every ``prov`` for that
  type (``bad_policy``) — a schema is never partly applied.
- ``manage: true``, the operator's explicit permission, gives the caller the child's management end ``m`` with
  ``g`` (provider.md §2); without it the provider keeps that end.

A caller's ``def`` is refused (``bad_def: <field>``) if it has a field outside ``overrides``, a field the program does not
declare public (its ``PARAMS``: the program's own initialization schema; internal and authority
fields — ``env``, ``ctr``, ``calls``, ``work``, ``record``, ``admins``, ``grants``, ``scopes``, … —
are never in it), a value either schema refuses, an end token (object or text), or anything shaped
like an end reference (a map with ``chan`` and ``sign``) at any depth. A name is not an end, but a
state must not be built with one in a field the caller chose.
"""

from __future__ import annotations

from typing import Any

from entelia import initialization
from entelia.initialization import InitError


TEMPLATE = "$template"


def is_template(v: Any) -> bool:
    """A subtree marked as a later Provider's template: ``{"$template": value}``."""
    return isinstance(v, dict) and set(v) == {TEMPLATE}


def is_token(v: Any) -> bool:
    """An end token of either form: an object ``{"$ref": …}`` or a text ``"$self"``,
    ``"$handover"``, ``"$grant:…"``; for a caller, a ``$template`` marker counts as one."""
    if isinstance(v, dict):
        return "$ref" in v or TEMPLATE in v
    return isinstance(v, str) and (v in ("$self", "$handover") or v.startswith("$grant:"))


def is_end_shaped(v: Any) -> bool:
    """A value shaped like an end reference (``{"chan": …, "sign": …}``) or an end."""
    from entelia.wire import Endpoint
    return isinstance(v, Endpoint) or (isinstance(v, dict) and "chan" in v and "sign" in v)


def has_token(v: Any) -> bool:
    if is_token(v) or is_end_shaped(v):
        return True
    if isinstance(v, dict):
        return any(has_token(w) for w in v.values())
    if isinstance(v, list):
        return any(has_token(w) for w in v)
    return False


def tokens(v: Any) -> set[str]:
    """The object tokens of a template: ``{"self", "handover", "grant:<name>", …}``; none inside a ``$template``."""
    if isinstance(v, dict):
        if is_template(v):
            return set()
        if "$ref" in v:
            return {v["$ref"]} if isinstance(v["$ref"], str) else {""}
        return set().union(*(tokens(w) for w in v.values())) if v else set()
    if isinstance(v, list):
        return set().union(*(tokens(w) for w in v)) if v else set()
    return set()


def fill(v: Any, ends: dict[str, Any]) -> Any:
    """The template with every object token replaced by ``ends[token]``; a ``$template`` subtree unmarked and kept
    as written."""
    if isinstance(v, dict):
        if is_template(v):
            return v[TEMPLATE]
        if "$ref" in v:
            return ends[v["$ref"]]
        return {k: fill(w, ends) for k, w in v.items()}
    if isinstance(v, list):
        return [fill(w, ends) for w in v]
    return v


def stray_marker(v: Any) -> bool:
    """A ``$template`` key beside other keys, outside any ``$template`` (inside one it is the next level's)."""
    if isinstance(v, dict):
        if is_template(v):
            return False
        return TEMPLATE in v or any(stray_marker(w) for w in v.values())
    return isinstance(v, list) and any(stray_marker(w) for w in v)


def valid(value: Any, schema: Any) -> bool:
    """``value`` satisfies ``schema`` (the SDK's checker; a malformed schema satisfies nothing)."""
    try:
        initialization.check(schema, value)
        return True
    except InitError:
        return False


def malformed(pol: Any) -> str | None:
    """Why a policy for one type is malformed, or ``None``."""
    if not isinstance(pol, dict) or not set(pol) <= {"init", "overrides", "all", "manage"} \
            or not isinstance(pol.get("overrides") or {}, dict) or not isinstance(pol.get("manage", False), bool):
        return "a policy is {init, overrides, all?, manage?: bool}"
    if stray_marker(pol.get("init")):
        return "a $template marker is the only key of its map"
    try:
        for field, schema in (pol.get("overrides") or {}).items():
            initialization.check_schema(schema, f"overrides.{field}")
        if "all" in pol:
            initialization.check_schema(pol["all"], "all")
    except InitError as e:
        return str(e)
    return None


def refusal(definition: Any, policy: Any, params: dict[str, Any]) -> str | None:
    """Why a caller's ``def`` is refused under ``policy`` for a program whose public initialization
    parameters are ``params``, or ``None``: ``bad_policy`` for the operator's policy, ``bad_def: <field>`` naming the
    field of ``def`` that is refused (``bad_def: all`` for the policy's rule across fields)."""
    if not isinstance(policy, dict) or malformed(policy) is not None:
        return "bad_policy"
    if not isinstance(definition, dict):
        return "bad_def: def"
    overrides = policy.get("overrides") or {}
    for field, value in sorted(definition.items()):
        if has_token(value) or field not in overrides or field not in params \
                or not valid(value, overrides[field]) or not valid(value, params[field]):
            return f"bad_def: {field}"
    if "all" in policy:  # over the final parameters: the template with the def over it
        template = policy.get("init") or {}
        merged = fill({**template, **definition}, {t: PROBE for t in tokens(template)})
        if not valid(merged, policy["all"]):
            return "bad_def: all"
    return None


PROBE = {"chan": {"init": 0}, "sign": "+"}  # stands for an end in a check; the spawn uses its own
