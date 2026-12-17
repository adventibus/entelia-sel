"""Does ``projection.py`` hide anything? Faults are put into good histories, in the prototypes' own states, and SEL's
checkers have to find each **through the projection**. And no field of a state may be left out of it in silence."""
import copy
from dataclasses import fields

import pytest
from entelia import codec
from entelia.raw import Endpoint
from entelia.wire import Init, Payload
from entelia_std import protocol as P

import agent as A
import registry as R
import tool as T
from agent import AgentState
from entelia_std.keyed import Answer, Job
from projection import violations
from registry import RegistryState
from test_look import Files, build, ledger, types  # noqa: F401
from test_rules import REQUESTS, one_tool, registry

GHOST = Endpoint(Init(77), "-")


def decoded(s, snap, name):
    e = snap["executors"].get(name)
    t, v = codec.decode_typed(Payload.from_json(e["data"])) if e else (None, None)
    return s.programs[t].State.from_value(v) if t in s.programs else None


def found(s, name, change, when=lambda x: True, last=True, kept=False):
    """The checkers' report after ``change`` was made to the state of ``name``, from the first committed state where
    ``when`` holds on (``last``), or in that one only. ``kept``: from the commit after it, so that something committed is lost."""
    h, hit, before = copy.deepcopy(s.history), None, not kept
    for i, snap in enumerate(h):
        x = decoded(s, snap, name)
        own = i and s.records[i - 1]["actor"] == name     # a commit of its own: nothing else can change its state
        if hit is None and own and x is not None and when(x) and not before:
            before = True
            continue
        if x is None or (hit is None and not (own and when(x))) or (hit is not None and not last):
            continue
        hit = i if hit is None else hit
        change(x)
        cls = s.programs[codec.decode_typed(Payload.from_json(snap["executors"][name]["data"]))[0]]
        snap["executors"][name]["data"] = codec.typed(cls.type, x.to_value()).to_json()
    assert hit is not None, "the fault was never put in"
    return [b for b in violations(h, s.records, {p.type: p for p in s.programs.values()}) if "is not a member: u has" not in b]


@pytest.fixture
def reg():
    s = registry(REQUESTS, (0, 1, 2), 0)
    s.run()
    s.u.send(s.a, P.Call(9, {"op": "members"}))       # one more commit, after all of it is there
    s.run()
    assert found(s, "reg", lambda x: None) == []
    return s


@pytest.fixture
def tool():
    s = one_tool()
    for k, path in enumerate(("a", "b", "boom")):
        s.u.send(s.a, P.Call(k, {"op": "write", "path": path}))
        s.run()
        s.u.read(P.Reply)
    assert found(s, "t", lambda x: None) == []
    return s


@pytest.fixture
def agent():
    s, d = build("two", approve=["workspace__*"], close=False)
    d(s)
    assert found(s, "agent", lambda x: None) == []
    return s


REGISTRY = {
    "an administrator nobody appointed": (lambda x: x.admins.add(GHOST), lambda x: True),
    "an administrator that was appointed is gone": (lambda x: x.admins.discard(max(x.admins, key=Endpoint.sort_key)), lambda x: len(x.admins) > 1),
    "a name nobody registered": (lambda x: x.table.update(z=R.Entry(GHOST)), lambda x: True),
    "a name leads to another end": (lambda x: setattr(x.table["model"], "end", GHOST), lambda x: True),
    "a registered name is gone": (lambda x: x.table.pop("m2"), lambda x: "m2" in x.table),
    "a member nobody announced": (lambda x: x.members.add(GHOST), lambda x: True),
    "a member is gone without leaving": (lambda x: x.members.clear(), lambda x: bool(x.members)),
    "a request read and left for a later commit": (lambda x: x.now.append(Job(GHOST, 9, {"op": "list"})), lambda x: True),
}


@pytest.mark.parametrize("fault", REGISTRY)
def test_faults_in_a_registry(reg, fault):
    change, when = REGISTRY[fault]
    assert found(reg, "reg", change, when, kept="gone" in fault), f"not found: {fault}"


def first(st):
    return lambda x: next((k for k in x.record if k.st is st), None)


def set_(get, **kw):
    return lambda x: [setattr(k, n, v) for k in [get(x)] if k for n, v in kw.items()]


done, intent, unsure = first(T.St.DONE), first(T.St.INTENT), first(T.St.UNCERTAIN)
TOOL = {
    "an intent is removed": (lambda x: [x.record.remove(k) for k in [unsure(x)] if k], unsure, True),
    "a result is removed": (lambda x: [x.record.remove(k) for k in [done(x)] if k], done, True),
    "a result was never an intent": (lambda x: [x.record.remove(k) for k in [intent(x)] if k], intent, False),
    "the recorded answer is not the sent one": (set_(done, out=P.ok({"written": "other"})), done, True),
    "an intent changes its request": (lambda x: [setattr(k.job, "req", {"op": "write", "path": "z"}) for k in [unsure(x)] if k], unsure, True),
    "keys released that nobody released": (lambda x: x.low.update({x.record[0].job.via: 2}), done, True),
}


@pytest.mark.parametrize("fault", TOOL)
def test_faults_in_a_tool(tool, fault):
    change, when, last = TOOL[fault]
    assert found(tool, "t", change, when, last), f"not found: {fault}"


def test_what_a_history_cannot_show(tool):
    """That an unknown effect is called done: an intent may become done (Formal, T0), and only the ledger knows that nobody
    learned it. So the checkers accept it, and the ledger's own tests and the count of real effects have to find it."""
    assert found(tool, "t", set_(unsure, st=T.St.DONE, out=P.ok({"written": "boom"})), unsure) == []


def event(kind):
    return lambda x: next((e for e in x.events if e["kind"] == kind), None)


AGENT = {
    "a message nobody sent": (lambda x: event("user")(x).update(text="other"), event("user"), True),
    "an answer the model did not give": (lambda x: event("assistant")(x).update(text="other"), event("assistant"), True),
    "a call the model did not make": (lambda x: event("assistant")(x)["calls"][0]["input"].update(path="z"), event("assistant"), True),
    "a result no tool gave": (lambda x: event("result")(x).update(cid="nobody"), event("result"), True),
    "a refusal told as a success": (lambda x: x.events.append({**event("result")(x), "seq": x.next_event, "content": P.ok({"written": "z"})})
                                    or setattr(x, "next_event", x.next_event + 1), event("result"), True),
    "the user was told something else": (lambda x: event("answer")(x).update(text="other"), event("answer"), True),
    "a turn ends for no reason": (lambda x: x.turn and (setattr(x.turn, "end", "stopped"), setattr(x.turn, "stopped", True)), lambda x: x.turn is not None, False),
    "an event is gone": (lambda x: x.events.pop(0), event("assistant"), True),
    "its way to its registry is another": (lambda x: setattr(x, "env", GHOST), lambda x: bool(x.listed), True),
}


@pytest.mark.parametrize("fault", AGENT)
def test_faults_in_an_agent(agent, fault):
    change, when, last = AGENT[fault]
    assert found(agent, "agent", change, when, last), f"not found: {fault}"


# What the projection does not show the checkers, and why that hides no breach of a contract of theirs.
UNSHOWN = {
    RegistryState: {"format": "a number", "next_key": "keys are judged by the calls written", "links": "releases are judged by the messages written",
                    "strays": "a counter", "phase": "the end is judged by the steps (xfer, term)", "stopping": "noted only; it gives nothing up",
                    "retired": "ends still owned, which no rule speaks of", "record": "repeated answers are judged by the replies written"},
    T.ToolState: {"format": "a number", "next_key": "as above", "links": "as above", "strays": "a counter",
                  "answers": "refusals sent in the next commit; judged when written", "ledger_id": "the ledger's checker", "ledger_seq": "the ledger's checker",
                  "resolvers": "no contract of theirs speaks of them: test_rules.py, what a resolver can do"},
    AgentState: {"format": "a number", "next_key": "as above", "links": "as above", "strays": "a counter", "answers": "judged when written",
                 "env_from": "until the environment is there", "listed": "the notice is judged when written", "services": "descriptions",
                 "tools": "ends; calls are judged when written", "approve": "the operator's setting", "once": "a subagent's setting", "turns": "a counter",
                 "children": "subagents are judged by the spawn, the messages and the ends", "closer": "its answer is judged when written",
                 "askers": "their answers are judged when written", "heir": "test_rules.py: nothing is left untold at the end"},
}


@pytest.mark.parametrize("cls", UNSHOWN, ids=lambda c: c.__name__)
def test_no_field_is_left_out_in_silence(cls):
    """A field the projection reads is found by what it reads; every other one has to be listed above."""
    import projection
    read = set()

    class Seen:
        def __init__(self, s): self.s = s
        def __getattr__(self, n):
            read.add(n)
            return getattr(self.s, n)
    of = {RegistryState: projection.registry, T.ToolState: lambda s: projection.tool(s, "nonrepeatable"), AgentState: projection.agent}[cls]
    of(Seen(cls()))
    names = {f.name for f in fields(cls)}
    assert names - read - {"now", "upstream"} == set(UNSHOWN[cls]) - {"now", "upstream"}, "a new field: show it, or say why not"
