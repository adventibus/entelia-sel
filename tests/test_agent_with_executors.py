"""The General Agent, unchanged, composed with real executors in one process (``inprocess.Timed``, no server): the
test plays the Agent's creator (its owner end) and every other party is a real program. Phase 3, steps 5-7:

5. a minimal Agent, only a Model bound (agent.md I.2.2: "Only the Model is required"), answers a turn and makes
   nothing else;
6. its ``workspace`` binding moves from ``std.workspace`` to ``indep.workspace`` mid-conversation by ``configure
   {bindings: {workspace: <end>}}`` (I.4.1, I.7): the next turn uses the new end, the old one goes back;
7. against the independent executors: a narrowed ``indep.workspace`` end refuses a path out of its scope; a late
   ``indep.model`` answer after the Agent's deadline (README §8c); an ``indep.model`` Worker lost mid-call, its call
   ``uncertain`` and then settled through the Agent's ``resolve`` (I.6.3)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from entelia import codec
from entelia.budget import Budget
from entelia.testing.system import Crash
from entelia_agent import Agent, AgentState
from entelia_std import bounds, effects, effects_admin, runtime, timing
from entelia_std import protocol as P
from entelia_workspace import EffectClass, Scope, Workspace, WorkspaceState
from entelia_workspace.storage import LocalStorage
from entelia_workspace import targets
from indep_model import Model as IndepModel, ModelState as IndepModelState, Wait as IndepWait
from indep_workspace import Workspace as IndepWorkspace, WorkspaceState as IndepWorkspaceState

from inprocess import Timed

sys.path.insert(0, str(Path(__file__).resolve().parent / "contract"))
from fakes import inference_fake  # noqa: E402

PLAN = "/users/a/plan.md"
PROGRAMS = (Agent, Workspace, IndepModel, IndepWait, IndepWorkspace)


class Held(Timed):
    """``Timed``, whose executors named in ``held`` are not activated: their Worker is slow (a late answer)."""

    held: set = set()

    def executable(self) -> list[str]:
        return [n for n in super().executable() if n not in self.held]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Storage for ``std.workspace`` (resource ``r``) and for ``indep.workspace``, each with its own ``plan.md``, the
    fake inference server, and the Workers' clock (``timing.clock``) as the system's time."""
    old = dict(runtime.config())
    (tmp_path / "std/users/a").mkdir(parents=True)
    (tmp_path / "std/users/a/plan.md").write_text("plan kept by std.workspace\n")
    for d in ("a", "b"):
        (tmp_path / f"indep/users/{d}").mkdir(parents=True)
    (tmp_path / "indep/users/a/plan.md").write_text("plan kept by indep.workspace\n")
    (tmp_path / "indep/users/b/secret.txt").write_text("not for a\n")
    cfg = {"effect_ledger": str(tmp_path / "e.sqlite"), "system_namespace": effects.new_namespace(),
           "storage": {"r": str(tmp_path / "std")}}
    effects_admin.create(Path(cfg["effect_ledger"]), cfg["system_namespace"])
    runtime.configure(cfg)
    targets.stamp(LocalStorage(cfg), "r")
    fake = inference_fake.serve()
    w = type("World", (), {"dir": tmp_path, "fake": fake, "s": None})()
    monkeypatch.setattr(timing, "clock", lambda: 1_000_000 + (w.s.time if w.s is not None else 0))
    yield w
    fake.stop()
    runtime.configure(old)


class Run:
    """The Agent (``agent``) bound to an ``indep.model`` (``model``), with ``std_ws`` also to a ``std.workspace``
    (``files``) at creation; with ``indep_ws`` an ``indep.workspace`` (``ws``) whose end of that prefix the test holds.
    The test holds the Agent's creation end ``u``."""

    def __init__(self, w, effect: str = "read", std_ws: bool = False, indep_ws: str | None = None) -> None:
        for p in PROGRAMS:
            p.budget = Budget(bytes=bounds.commit_bytes())
        s = self.s = w.s = Held(PROGRAMS)
        s.keep, s.held = True, set()
        self.fake = w.fake
        mine: list = []
        u, ua = s.channel()
        m, mm = s.channel()
        mg, mgm = s.channel()
        s.add("model", IndepModel, IndepModelState(target={"endpoint": w.fake.url}, model="fake", effect=effect,
                                                     retry_s=None, manage=mgm), [mm, mgm])
        bindings = {"model": m}
        if std_ws:
            f, fw = s.channel()
            s.add("files", Workspace, WorkspaceState(resource="r", effect_class=EffectClass.IDEMPOTENT,
                                                     scopes=[Scope(fw, "/users/a", "r")]), [fw])
            bindings["workspace"] = self.std_end = f
        if indep_ws is not None:
            b, bw = s.channel()
            g, gw = s.channel()
            s.add("ws", IndepWorkspace, IndepWorkspaceState(
                resource="files", root=str(w.dir / "indep"), scopes=[{"end": bw.to_json(), "prefix": indep_ws, "mode": "r"}],
                manage=gw.to_json()), [bw, gw])
            self.ws_end = b
            mine += [b, g]
        s.add("agent", Agent, AgentState(bindings=bindings, features={"archive": False}), [ua, *bindings.values()])
        self.me = s.outside("u", [u, mg, *mine])
        self.u = u
        self.key = 100

    def ask(self, req: dict, end=None, give=None) -> dict:
        """A call from the test through ``end`` (the Agent's creation end by default), ``give`` transferred with it;
        run until everything rests; its one answer."""
        end = end or self.u
        self.key += 1
        self.me.send(end, P.Call(self.key, req))
        if give is not None:
            self.me.give(give, via=end)
        self.s.run()
        return self.answer(self.key, end)

    def answer(self, key, end=None) -> dict | None:
        got = [m.out for m in self.me.read(P.Reply, end or self.u) if m.key == key]
        assert len(got) <= 1, got
        return got[0] if got else None

    def infer_with_the_model(self) -> None:
        """Runs with the Model's Worker slow, letting it take only the ``describe``, until the Agent's ``infer`` waits
        for it; the Model is then still held."""
        self.s.held = {"model"}
        for _ in range(10):
            self.s.run()
            if any(p.purpose == "infer" for p in self.agent().pending.values()):
                return
            self.s.activate("model")
        raise AssertionError("no infer sent")

    def types(self) -> set[str]:
        return {codec.decode_typed(e.data)[0] for n, e in self.s.executors.items() if n != "u"
                and codec.decode_typed(e.data) is not None}

    def agent(self) -> AgentState:
        return self.s.state("agent")


# ---- step 5: a minimal Agent ----------------------------------------------------------------------------------


def test_an_agent_with_only_a_model_answers_a_turn_and_makes_nothing_else(world):
    """agent.md I.2.2, I.8.1 ("No Workspace is required"): bound to a Model alone, the Agent answers a turn; it asks
    no service but the Model, and nothing but its own deadline Wait (timing.md) is spawned besides."""
    world.fake.script = [{"text": "Hello from the model."}]
    r = Run(world)
    out = r.ask({"op": "message", "text": "hi"})
    assert out == {"ok": {"text": "Hello from the model.", "status": "completed"}}, out
    assert {c.req["op"] for c in r.s.sent(P.Call)} == {"describe", "infer"}           # the Agent's calls
    assert len(world.fake.requests) == 1
    assert r.types() <= {"std.agent", "indep.model", "std.wait"}, r.types()
    assert not {"std.workspace", "std.sandbox", "std.auth", "std.mcp", "std.interaction"} & r.types()
    assert set(r.agent().active_bindings) == {"model"}


# ---- step 6: the workspace binding moves while the Agent runs ------------------------------------------------


def test_the_workspace_binding_moves_from_std_to_indep_between_turns(world):
    """agent.md I.7 ("A binding changes at once"): ``configure {bindings: {workspace: <indep end>}}`` gives the role a
    new binding; the next turn reads the new end's published tools and its file; the std end, unused, goes back to
    ``std.workspace`` (README §6). The Agent's program and state form are the same throughout."""
    world.fake.script = [
        {"text": "", "calls": [{"id": "r1", "name": "workspace__read", "input": {"path": PLAN}}]},
        {"text": "first done"},
        {"text": "", "calls": [{"id": "r2", "name": "workspace__workspace_read", "input": {"path": PLAN}}]},
        {"text": "second done"}]
    r = Run(world, std_ws=True, indep_ws="/users/a")
    assert r.ask({"op": "message", "text": "read my plan"})["ok"]["text"] == "first done"
    assert "plan kept by std.workspace" in json.dumps(world.fake.requests[1])
    before = r.agent().active_bindings["workspace"]

    out = r.ask({"op": "configure", "bindings": {"workspace": P.ref(r.ws_end)}}, give=r.ws_end)
    assert out["ok"]["releasing"] == ["workspace"] and out["ok"]["changed"] == ["bindings"], out
    assert r.agent().active_bindings["workspace"] != before

    assert r.ask({"op": "message", "text": "read it again"})["ok"]["text"] == "second done"
    tools = {t["function"]["name"] for t in world.fake.requests[2]["tools"]}
    assert "workspace__workspace_read" in tools and "workspace__read" not in tools   # the new end's tools only
    assert "plan kept by indep.workspace" in json.dumps(world.fake.requests[3])
    agent_ends = r.s.executors["agent"].endpoints
    assert r.std_end not in agent_ends and r.ws_end in agent_ends                    # the old end is given back
    assert all(r.std_end not in e.endpoints for n, e in r.s.executors.items() if n != "files")
    assert [b["role"] for b in r.ask({"op": "inspect"})["ok"]["bindings"]].count("workspace") == 1


# ---- step 7: against the independent executors ---------------------------------------------------------------


def test_a_narrowed_indep_workspace_end_refuses_a_path_out_of_its_scope(world):
    """workspace.md §4 (``narrow``) and §6.2: the Agent holds an end ``indep.workspace`` narrowed to ``/users/a``; the
    Model's read of ``/users/b`` goes to that Workspace and is refused there ``out_of_scope {prefix}``; the refusal is
    the tool's result the Model sees, and nothing of the file."""
    world.fake.script = [
        {"text": "", "calls": [{"id": "r1", "name": "workspace__workspace_read", "input": {"path": "/users/b/secret.txt"}}]},
        {"text": "could not read it"}]
    r = Run(world, indep_ws="/users")
    narrowed = r.ask({"op": "narrow", "prefix": "/users/a", "mode": "r"}, end=r.ws_end)
    end = P.ep(narrowed["ok"]["ep"])
    assert end in r.me.endpoints
    assert "ok" in r.ask({"op": "configure", "bindings": {"workspace": P.ref(end)}}, give=end)
    assert r.ask({"op": "message", "text": "read b's secret"})["ok"]["text"] == "could not read it"
    tool = json.dumps(world.fake.requests[1])
    assert "out_of_scope" in tool and "/users/a" in tool and "not for a" not in tool
    reads = [c.req for c in r.s.sent(P.Call) if c.req.get("op") == "read" and "AGENTS.md" not in c.req["path"]]
    assert reads == [{"op": "read", "path": "/users/b/secret.txt"}]               # sent: the Workspace refused it


def test_a_late_indep_model_answer_is_digested_and_never_the_turns_result(world):
    """README §8c, agent.md T2: the Model's Worker is slow; the Agent's 10-minute due passes on its Wait and the turn
    fails ``no_answer``. The answer that then comes is digested against the call as sent (its record ends) and is not
    taken as a result: no assistant event, no reply, nothing unsettled (a ``read`` Model's ``ok``)."""
    world.fake.script = [{"text": "too late"}]
    r = Run(world)
    r.me.send(r.u, P.Call(1, {"op": "message", "text": "hi"}))
    r.infer_with_the_model()
    [(k, p)] = [(k, p) for k, p in r.agent().pending.items() if p.purpose == "infer"]
    r.s.time = p.due - 1_000_000                                  # nothing arrives: the Wait's time comes
    r.s.run()
    out = r.answer(1)
    assert out["ok"]["status"] == "failed" and out["ok"]["reason"] == "no_answer", out
    assert k in r.agent().pending and r.agent().pending[k].abandoned       # the wait ended, not the call
    events = len(r.agent().events)
    r.s.held = set()
    r.s.run()                                                     # the Model answers now
    assert len(world.fake.requests) == 1
    a = r.agent()
    assert a.pending == {} and a.unsettled == [] and len(a.events) == events
    assert not any(e["kind"] == "assistant" for e in a.events) and r.answer(1) is None


def test_an_indep_model_worker_lost_mid_call_is_uncertain_and_settled_through_the_agent(world):
    """model.md (a nonrepeatable Model counts the attempt in a commit before the backend call) and agent.md I.6.3,
    H37, H16, H49: the Model's Worker dies right after that commit; the next Worker answers ``uncertain {call_id}``
    and never sends it; the Agent keeps it as an unsettled entry on the model binding and names it in the turn's
    answer; the owner's ``resolve`` is passed to the Model (``check_effect``, ``record_resolution``) and settles it on
    both sides."""
    r = Run(world, effect="nonrepeatable")
    r.me.send(r.u, P.Call(1, {"op": "message", "text": "hi"}))
    r.infer_with_the_model()
    r.s.held = set()
    r.s.crash_at = len(r.s.journal) + 1
    with pytest.raises(Crash):
        r.s.run()
    assert r.s.journal[-1][0] == "model"
    r.s.run()
    assert world.fake.requests == []                              # never sent after a possible landing
    out = r.answer(1)
    [u] = r.agent().unsettled
    assert u.binding == r.agent().active_bindings["model"], u
    assert u.call_id in json.dumps(out), out
    # evidence and note given: without them the Agent's Resolution carries ``evidence: null, note: null``, which
    # tool.md §4.2 types ``evidence?: str``, ``note?: str``, and indep.model refuses ``bad_request`` (reported to the lead)
    resolved = r.ask({"op": "resolve", "call_id": u.call_id, "disposition": "happened", "by": "alice",
                      "evidence": "the provider's usage page shows the request", "note": "billed once"})
    assert resolved == {"ok": {"resolved": u.call_id}}, resolved
    assert r.agent().unsettled == [] and u.call_id in r.agent().settled
    [rec] = [c.req for c in r.s.sent(P.Call) if c.req["op"] == "record_resolution"]
    assert rec["call_id"] == u.call_id and rec["resolution"]["disposition"] == "happened"
    [c] = [c for c in r.s.state("model").calls if c.get("call_id") == u.call_id]
    assert c["unsettled"] is False and c["resolution"]["resolution_id"] == rec["resolution"]["resolution_id"]
