"""The prototypes as real Workers host them, with a user and a file service of which every effect can be counted."""
import json
import os
import time
from pathlib import Path

import entelia.packages as packages
from entelia.raw import Endpoint
from entelia.standard import Message, StandardExecutor, State, handle, on_input, state
from entelia_std import effects, lock, runtime
from entelia_std import protocol as P

import registry as R
import tool as T
from agent import Agent, AgentState
from model import Model
from registry import Registry


class Ask(Message, tag="ask"):
    key: int
    req: dict


class UserState(State):
    end: Endpoint
    new: dict[int, dict] = {}
    got: dict[int, dict] = {}


class User(StandardExecutor[UserState]):
    type = "t.user"

    @on_input(Ask)
    def ask(self, ctx, m):
        ctx.state.new[m.key] = m.req

    @state
    def send(self, ctx):
        for key, req in ctx.state.new.items():
            ctx.send(ctx.state.end, P.Call(key, req))
        ctx.state.new = {}

    @handle(P.Reply)
    def reply(self, ctx, m):
        ctx.state.got.setdefault(m.key, m.out)


def point(name: str) -> None:
    """Says it is here, and waits while the test holds it."""
    d = runtime.config().get("points")
    if d and (hold := Path(d) / f"hold.{name}").exists():
        (Path(d) / f"at.{name}").write_text(str(os.getpid()))
        while hold.exists():
            time.sleep(0.01)


class Files(T.ToolService):
    """Non-repeatable. Its effect: one line in a file, with the time it began."""
    type = "t.files"
    OPS = frozenset({"write", "narrow", "read"})
    LOCAL = frozenset({"narrow"})
    effect = "nonrepeatable"

    def reserve(self, s, call):
        out = super().reserve(s, call)
        if out:
            point("reserved")               # then the last check that the right is still held
        return out

    def invoke(self, s, req):
        point("start")                      # the check is past: nothing of ours stops the call any more
        if req["op"] == "read":
            return P.ok({"text": runtime.config().get("text", "")})
        slow = runtime.config().get("effect_ms", 0) / 2000
        time.sleep(slow)
        with open(runtime.config()["effects_log"], "a") as f:
            f.write(json.dumps({"path": req["path"], "pid": os.getpid(), "at": time.time(), "call_id": effects.current_call_id()}) + "\n")
        time.sleep(slow)
        point("made")
        return P.ok({"written": req["path"]})

    def local(self, ctx, job):
        return P.ok({"ep": P.ref(ctx.duplicate(job.via).dual)})


class Ui(T.ToolService):
    type = "t.ui"
    OPS = frozenset({"ask"})
    effect = "read"

    def invoke(self, s, req):
        return P.ok({"answer": "yes"})


class Provider(T.ToolService):
    type = "t.provider"
    OPS = LOCAL = frozenset({"prov"})
    effect = "idempotent"

    def local(self, ctx, job):
        end = ctx.spawn(Agent, lambda me: AgentState(env_from=me))
        ctx.transfer(end, via=job.via)
        return P.ok({"ep": P.ref(end)})


class Script(Model):
    """A Model without a provider: what it does is in the user's text, ``two 7`` writes ``7a`` and ``7b``."""
    type = "t.script"

    def invoke(self, s, req):
        ms = req["messages"]
        at = max(i for i, m in enumerate(ms) if m["role"] == "user")
        what, _, tag = ms[at]["text"].partition(" ")
        n = sum(m["role"] == "tool" for m in ms[at:])
        calls = {"two": [("workspace__write", {"path": tag + "a"}), ("workspace__write", {"path": tag + "b"})],
                 "one": [("workspace__write", {"path": tag})],
                 "child": [("agents__delegate", {"task": "one " + tag + "c", "prefix": "/x", "write": True})]}.get(what, [])
        if calls and n == 0:
            return P.ok({"text": "", "calls": [{"id": str(i), "name": a, "input": b} for i, (a, b) in enumerate(calls)], "stop": "tool"})
        return P.ok({"text": f"done {what} {n}", "calls": [], "stop": "end"})


CLASSES = {c.type: c for c in (User, Files, Ui, Provider, Script, Agent, Registry, Model)}


def initial(type_, params):
    cls = CLASSES[type_]
    return cls.initial(cls.State.from_value({**cls.State().to_value(), **params}))


# the prototypes stand where the installed packages would be: the same types, another implementation and format
packages._classes.update(CLASSES)
packages.initial_payload = initial
lock.unreadable = lambda type_, state: None
R.known = lambda t: t in CLASSES
