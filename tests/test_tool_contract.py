"""What a Tool's class may say (docs/spec/programs.md §6), and when an activation may start an invocation."""

from __future__ import annotations

import types

import pytest
from entelia_std import runtime
from entelia_std.tool import EFFECT_OPS, SHARED, ToolService, ToolState

OPS = frozenset({"a", "b"})


def tool(**said) -> type:
    return types.new_class("T", (ToolService[ToolState],), {}, lambda ns: ns.update({"type": "t.t", "OPS": OPS, **said}))


@pytest.mark.parametrize("said", [{"effect": "sometimes"}, {"LOCAL": frozenset({"c"})}, {"READS": frozenset({"c"})},
                                  {"effect": "idempotent", "LOCAL": OPS, "READS": OPS},
                                  {"effect": "nonrepeatable", "READS": OPS}])  # T2: each of its results comes from an intent
def test_a_tool_that_contradicts_itself_is_no_class(said):
    with pytest.raises(TypeError, match="^T: "):
        tool(**said)


def test_a_tool_that_says_nothing_is_nonrepeatable_and_every_tool_with_effects_answers_about_them():
    silent = tool()
    assert silent.effect == "nonrepeatable" and silent.OPS == OPS | EFFECT_OPS | SHARED
    assert tool(effect="read").OPS == OPS | SHARED  # ``describe``: every Tool says what it promises of its effects


def test_an_ended_activation_starts_no_invocation(monkeypatch):
    class Ended:
        ended = True
    monkeypatch.setattr(runtime, "current", lambda: Ended())
    with pytest.raises(runtime.ActivationOver):
        runtime.activation_live()
    monkeypatch.setattr(runtime, "current", lambda: None)
    runtime.activation_live()  # outside any activation: nothing to check
    runtime.commits_left(9)
