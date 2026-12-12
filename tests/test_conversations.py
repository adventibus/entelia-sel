"""Conversations through the User API (production.md B5, decision 2; docs/spec/agent.md §2, §8):
one long-lived Agent per conversation. ``open`` makes it; ``message`` requests are its turns, the
context kept across them; ``stop`` ends the current turn; ``close`` makes the Agent return every
end it holds and end; ``end`` closes every conversation of the session."""

from __future__ import annotations

import json

import pytest
from deployment import until

ALICE = "tok-alice"
PLAN = "/users/alice/notes/plan.md"


def post(d, sid: str, key: str, **body) -> dict:
    status, out = d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": key, **body})
    assert status == 202, out
    return d.done(ALICE, sid, key)["result"]


def agents(d) -> int:
    return sum(t == "std.agent" for _, t, _, _ in d.states())


@pytest.mark.definition(lambda doc: None, {"model": "chat"})
def test_a_conversation_lives_across_turns_stops_and_closes(deployment):
    d = deployment
    sid = d.session(ALICE)

    def kept() -> set:
        """Channels whose both ends one executor holds."""
        final = d.history()[-1]
        return {(k, final.states.get(c["+"]["owner"], ("?",))[0]) for k, c in final.channels.items()
                if c["+"]["owner"] == c["-"]["owner"]}
    before = kept()  # e.g. U's own spawn channel, given to it whole by the Session Provider
    assert post(d, sid, "c1", op="open") == {"ok": {"conversation": "c1"}}
    assert post(d, sid, "m1", op="message", conversation="c1", text="hello") == {"ok": {"text": "echo: hello (turn 1)"}}
    out = post(d, sid, "m2", op="message", conversation="c1", text=f"read {PLAN}")["ok"]["text"]
    assert out == (d.dir / "ws" / PLAN.lstrip("/")).read_text().splitlines()[0], out
    assert post(d, sid, "m3", op="message", conversation="c1", text="again") == {"ok": {"text": "echo: again (turn 3)"}}
    assert agents(d) == 1  # one Agent, kept between turns

    # Stop during a held inference: the turn ends at once; the late answer is dropped
    hold = d.dir / "model-hold"
    hold.write_text("")
    log = d.dir / "model.log"
    seen = len(log.read_text().splitlines()) if log.exists() else 0
    d.call("POST", f"/v1/sessions/{sid}/requests", ALICE, {"key": "m4", "op": "message", "conversation": "c1",
                                                            "text": "slow"})
    until(lambda: log.exists() and len(log.read_text().splitlines()) > seen, what="the inference held")
    assert post(d, sid, "s1", op="stop", conversation="c1") == {"ok": {"stopped": True}}
    assert d.done(ALICE, sid, "m4")["result"] == {"ok": {"text": "stopped"}}
    hold.unlink()
    assert post(d, sid, "m5", op="message", conversation="c1", text="after")["ok"]["text"].startswith("echo: after")

    # Close: the Agent answers, returns its ends and ends; the conversation refuses messages
    assert post(d, sid, "x1", op="close", conversation="c1") == {"ok": {}}
    until(lambda: agents(d) == 0, what="the Agent ended")
    assert post(d, sid, "m6", op="message", conversation="c1", text="late") == {"refused": "closed"}
    assert post(d, sid, "m7", op="message", conversation="nope", text="x") == {"refused": "unknown_conversation"}
    u = next(x for _, t, x, _ in d.states() if t == "std.session")
    assert u["conversations"]["c1"]["status"] == "closed" and u["spawned"] == []  # its channel closed

    # the transcript, one file per event, in Alice's workspace
    root = d.dir / "ws" / "users" / "alice" / ".entelia" / "conversations" / "c1" / "transcript"
    events = [json.loads(f.read_text()) for f in sorted(root.glob("*.json"))]
    assert [e["text"] for e in events if e["kind"] == "user"] == ["hello", f"read {PLAN}", "again", "slow", "after"]

    # End: every open conversation closed, then nothing new
    assert post(d, sid, "c2", op="open") == {"ok": {"conversation": "c2"}}
    until(lambda: agents(d) == 1, what="the second Agent")
    assert post(d, sid, "e1", op="end") == {"ok": {}}
    until(lambda: agents(d) == 0, what="every Agent ended")
    assert post(d, sid, "c3", op="open") == {"refused": "ended"}

    # every end an ended Agent returned went back to its peer, which closed the channel: no channel
    # is left with both ends at one executor (registry, services, the Agent's own Model, U)
    until(lambda: kept() <= before, 30, "every returned channel closed")


@pytest.mark.definition(lambda doc: None, {"model": "delegating"})
def test_a_subagent_works_with_a_narrowed_workspace_and_its_own_auth_end(deployment):
    """B5 subagents (agent.md §5.7) in a deployment: the parent provisions a one-shot child from the
    ``agents`` provider, narrows its workspace to the file's directory and derives a new Auth end
    for it; the child sees only the tools it was allowed, reads inside the prefix, and its MCP call
    gets a credential by reference through its own Auth end; it ends and both channels close."""
    d = deployment
    sid = d.session(ALICE)
    out = post(d, sid, "t1", text=f"delegate {PLAN}")["ok"]["text"]
    assert out.startswith("subagent: tools ['mcp__word_stats', 'workspace__read']; words "), out
    assert "'ok'" in out and "refused" not in out, out  # the MCP call ran, with a credential
    auth = next(x for _, t, x, _ in d.states() if t == "std.auth")
    assert len({b[1] for b in auth["bound"]}) <= 1  # every end, the derived one too, bound to alice
    until(lambda: agents(d) == 0, 60, "both Agents ended")
