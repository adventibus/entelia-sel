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


def test_two_tasks_read_in_one_commit_take_one_and_refuse_the_other():
    """construction-review.md F1, reproduced before the fix: the second task overwrote the first."""
    from entelia_std import protocol as P
    A, B = Endpoint(Init(0), "+"), Endpoint(Init(1), "+")
    p = Agent()
    msg = lambda t: P.Call(1, {"op": "task", "text": t}).payload()  # noqa: E731
    s = AgentState()
    texts, replies = set(), []
    for i, chans in enumerate([{A: msg("first"), B: msg("second")}, {}, {}, {}]):
        c = translate(p, View(p.typed_state(s), {A: chans.get(A, Payload([])), B: chans.get(B, Payload([]))}),
                      x=5 + i, n=1)
        s = c.states[-1]
        texts.add(s.task["req"]["text"])
        for st in c.steps:
            if type(st).__name__ == "Write":
                for m, _ in st.value.items():
                    r = P.Reply.from_bytes(m)
                    if type(r) is P.Reply:
                        replies.append(r.out)
    assert len(texts) == 1  # one task, never replaced
    assert replies == [P.refused("busy")]
