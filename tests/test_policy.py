"""Initialization policies (entelia_core.policy; sel-target.md §6.1): what a caller may set in an
executor a provider makes for it."""

from entelia_core import policy

PARAMS = {"script": {"type": "string", "maxLength": 64}, "budget": {"type": "integer", "minimum": 1},
          "options": {"type": "object"}}
POLICY = {"init": {"model": {"$ref": "grant:model"}},
          "overrides": {"script": {"type": "string", "enum": ["echo", "summarize"]},
                        "budget": {"type": "integer", "maximum": 1000},
                        "options": {"type": "object"},
                        "env": {"type": "object"}}}  # a policy that lists an internal field


def refused(d: dict) -> bool:
    """Refused, naming the field (P2): ``bad_def: <field>``."""
    return policy.refusal(d, POLICY, PARAMS) == f"bad_def: {sorted(d)[0]}"


def test_only_public_overridable_fields_with_valid_values():
    assert policy.refusal({}, POLICY, PARAMS) is None
    assert policy.refusal({"script": "echo", "budget": 10}, POLICY, PARAMS) is None
    assert refused({"script": "other"})  # outside the policy's enumeration
    assert refused({"budget": 0}) and refused({"budget": 1001})  # outside either schema's bounds
    assert refused({"budget": True})  # a boolean is not an integer
    assert refused({"model": "x"})  # a template field: the provider's, not the caller's


def test_internal_and_authority_fields_are_never_overridable():
    # the policy lists env, but the program does not declare it public
    assert refused({"env": {"endpoint": {"chan": {"init": 1}, "sign": "+"}}})
    for field in ("env", "ctr", "calls", "work", "record", "admins", "grants", "scopes"):
        assert refused({field: {}}), field


def test_no_end_in_any_form_at_any_depth():
    assert refused({"options": {"x": {"$ref": "handover"}}})
    assert refused({"options": {"x": "$grant:model"}})
    assert refused({"options": {"x": "$self"}})
    assert refused({"options": {"deep": [{"chan": {"init": 1}, "sign": "+"}]}})
    assert policy.refusal({"options": {"chan": "a name, not an end"}}, POLICY, PARAMS) is None
    assert policy.refusal({"budget": 5, "script": "other"}, POLICY, PARAMS) == "bad_def: script"   # the field refused


def test_one_checker_fail_closed_with_rules_across_fields():
    # a keyword the checker does not have refuses the policy, at any depth, never ignored
    loose = {"init": {}, "overrides": {"budget": {"type": "integer", "multipleOf": 10}}}
    assert policy.malformed(loose) and policy.refusal({"budget": 7}, loose, PARAMS) == "bad_policy"
    deep = {"init": {}, "overrides": {"options": {"type": "object",
                                                  "properties": {"x": {"format": "uri"}}}}}
    assert policy.refusal({}, deep, PARAMS) == "bad_policy"
    # a rule over the whole def: a script with a budget only for "summarize"
    pol = {**POLICY, "all": {"anyOf": [{"properties": {"script": {"const": "summarize"}}},
                                       {"not_budget": True}]}}
    assert policy.malformed(pol)  # "not_budget" is no keyword
    pol = {**POLICY, "all": {"anyOf": [{"properties": {"script": {"const": "summarize"}}, "required": ["script"]},
                                       {"type": "object", "properties": {"budget": False}}]}}
    assert policy.malformed(pol) is None
    assert policy.refusal({"script": "summarize", "budget": 5}, pol, PARAMS) is None
    assert policy.refusal({"script": "echo"}, pol, PARAMS) is None
    assert refused_by(pol, {"script": "echo", "budget": 5})


def refused_by(pol: dict, d: dict) -> bool:
    """Refused by the policy's rule across fields."""
    return policy.refusal(d, pol, PARAMS) == "bad_def: all"


def test_the_rule_across_fields_sees_the_template_too():
    # the template fixes the script; the caller may set a budget only if the script is "summarize"
    pol = {"init": {"script": "echo", "model": {"$ref": "grant:model"}},
           "overrides": {"budget": {"type": "integer"}},
           "all": {"anyOf": [{"properties": {"script": {"const": "summarize"}}},
                             {"type": "object", "properties": {"budget": False}}]}}
    assert policy.refusal({}, pol, PARAMS) is None
    assert refused_by(pol, {"budget": 5})  # the merged parameters say "echo"


def test_only_the_executor_made_now_is_filled():
    """provider.md change 5: a ``$template`` subtree is the next Provider's: unmarked one level, kept as written, its
    tokens neither resolved nor counted; a top-level token is resolved; a caller's ``def`` may not carry the marker."""
    template = {"parent": {"$ref": "handover"},
                "policies": {"$template": {"t": {"init": {"x": {"$ref": "grant:model"}, "y": {"$template": {"z": {"$ref": "self"}}}}}}}}
    assert policy.tokens(template) == {"handover"}
    filled = policy.fill(template, {"handover": "H"})
    assert filled == {"parent": "H", "policies": {"t": {"init": {"x": {"$ref": "grant:model"}, "y": {"$template": {"z": {"$ref": "self"}}}}}}}
    assert policy.fill(filled["policies"]["t"]["init"], {"grant:model": "M"}) == {"x": "M", "y": {"z": {"$ref": "self"}}}
    assert policy.malformed({"init": template, "overrides": {}}) is None
    assert policy.malformed({"init": {"p": {"$template": {}, "q": 1}}, "overrides": {}})
    assert refused({"options": {"$template": {}}})
