"""SEL4 on the Tool base (docs/spec/programs.md §6): one effect class per Tool, and H_NR's items 2
and 3 on the Worker side — an invocation is started at most once per introducing activation, even
when it fails or the transition is computed again, and an ended activation starts none."""

from __future__ import annotations

import pytest
from entelia_std import runtime
from entelia_std.tool import ToolService


def test_a_tool_has_one_effect_class():
    with pytest.raises(TypeError, match="EFFECT one of"):
        type("Bad", (ToolService,), {"type": "test.bad", "EFFECT": "sometimes", "OPS": {"x": "invoke"}})
    with pytest.raises(TypeError, match="OPS values"):
        type("Bad2", (ToolService,), {"type": "test.bad2", "EFFECT": "read", "OPS": {"x": "read"}})


def test_an_invocation_is_started_at_most_once_per_activation():
    calls = []

    def invoke():
        calls.append(1)
        return {"n": len(calls)}

    assert runtime.once(9001, ["c", 1], invoke) == {"n": 1}
    assert runtime.once(9001, ["c", 1], invoke) == {"n": 1}  # computed again: the first result
    assert runtime.once(9002, ["c", 1], invoke) == {"n": 2}  # another right is another activation
    runtime._forget(9001)
    runtime._forget(9002)


def test_a_failed_invocation_is_never_repeated():
    calls = []

    def invoke():
        calls.append(1)
        raise OSError("the effect may have happened")

    for _ in range(3):
        with pytest.raises(runtime.InvocationFailed):
            runtime.once(9003, ["c", 2], invoke)
    assert calls == [1]
    runtime._forget(9003)


def test_an_ended_activation_starts_no_invocation(monkeypatch):
    class Ended:
        ended = True
    monkeypatch.setattr(runtime, "current", lambda: Ended())
    with pytest.raises(runtime.ActivationOver):
        runtime.activation_live()
    monkeypatch.setattr(runtime, "current", lambda: None)
    runtime.activation_live()  # outside any activation: nothing to check
