"""The Agent's moves, on the program alone (``translate``, no server)."""

from __future__ import annotations

from entelia.program import translate
from entelia.wire import Endpoint, Init, Payload, View
from entelia_agent import Agent, AgentState, next_move

REG, CALLER = Endpoint(Init(0), "+"), Endpoint(Init(1), "+")


class G:  # a guard's view: the state and the ends it owns
    def __init__(self, s):
        self.state = s

    def owns(self, e):
        return True


def test_a_decided_final_action_ends_the_task_even_without_a_model():
    """A Model that cannot be had (lookup or provisioning refused) sets a final action; the Agent
    finishes instead of asking again (found by review)."""
    task = {"via": CALLER.to_json(), "key": 1, "req": {"op": "task", "text": "t"}}
    for src in [{"mode": "service", "name": "model"}, {"mode": "provision", "provider": "models", "def": {}}]:
        s = AgentState(model_source=src, task=task, action={"action": "final", "text": "no model: refused"},
                       tools={"models": REG} if src["mode"] == "provision" else {})
        assert next_move(G(s)) == "finish"
