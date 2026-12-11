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
    return policy.refusal(d, POLICY, PARAMS) == "not_allowed"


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
