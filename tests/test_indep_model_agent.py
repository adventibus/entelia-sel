"""The General Agent, unchanged, with the independent Model (``indep.model``, independent/model) bound in place of
``std.model``: the standard definition with only the model service's type and creation changed, its package on a
Worker pool of its own. A conversation runs two turns, the first with a tool call: the Agent uses the Model through
model.md Part I alone (composition, README §0)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from deployment import POOLS

sys.path.insert(0, str(Path(__file__).resolve().parent / "contract"))
from fakes import inference_fake  # noqa: E402

ALICE = "tok-alice"
PLAN = "/users/alice/notes/plan.md"
FAKE: dict = {}


def indep_model(doc: dict) -> None:
    fake = FAKE["fake"] = inference_fake.serve()
    fake.script = [{"text": "", "calls": [{"id": "r1", "name": "workspace__read", "input": {"path": PLAN}}]},
                   {"text": "It is a plan."}, {"text": "Second turn."}]
    doc["services"]["model"]["type"] = "indep.model"
    doc["services"]["model"]["init"] = {"target": {"endpoint": fake.url}, "model": "fake", "manage": "$self"}


@pytest.mark.definition(indep_model, {})
@pytest.mark.pools({**POOLS, "agents": ["entelia/agent", "entelia/interaction"], "indep": ["indep/model"]})
def test_the_agent_converses_with_the_independent_model(deployment):
    d = deployment
    fake = FAKE["fake"]
    try:
        sid = d.session(ALICE)

        def post(key: str, **body) -> dict:
            status, out = d.post(ALICE, sid, key, body)
            assert status == 202, out
            return d.done(ALICE, sid, key)["result"]

        assert "ok" in post("c1", op="open")
        first = post("m1", op="message", conversation="c1", text="What is in my plan?")
        assert first["ok"]["text"] == "It is a plan.", first
        sent = json.dumps(fake.requests[1])
        assert "ship the standard library" in sent and "r1" in sent     # the tool's result reached the model
        second = post("m2", op="message", conversation="c1", text="And now?")
        assert second["ok"]["text"] == "Second turn.", second
        assert "What is in my plan?" in json.dumps(fake.requests[2])      # the conversation is the Agent's, sent whole
        assert [t for _, t, _, _ in d.states() if t == "std.model"] == []
        assert [t for _, t, _, _ in d.states() if t == "indep.model"] == ["indep.model"]
    finally:
        fake.stop()
