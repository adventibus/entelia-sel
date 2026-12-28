"""SEL-03, the interaction lifecycle (interaction-lifecycle.md revision 2, approved 2026-12-16):
acceptance I-01…I-14 on the programs, and the independent checker's mutations (I-11).

The programs run in a small world: the User executor ``U``, the Interaction service ``UI`` and an
asker that is not a program (it writes calls on its end and reads the answers). Each commit is
``translate``'s, applied to the world as the CEM applies local steps; the world also keeps the
retained history in the Engine's inspection format, so every test runs the checker
(``checks.interaction``) on what the programs did. The checker's own tests (I-11) change one thing
in a history the checker passed, as the proposal forbids it, and expect exactly that rule's tag.

Deployment tests of the same rules (gateway, Workers, restore) are in ``test_e2e.py`` and at the end
of this file."""

from __future__ import annotations

import copy
import json

import pytest
from entelia.standard import state
from entelia.wire import Close, Dup, Endpoint, Init, Payload, Read, Term, View, Write, Xfer
from entelia_conformance import checks
from entelia_conformance.contracts import checked
from entelia_interaction import SERVE, InteractionState, UserInteraction
from entelia_session.state import SessionState, Stage, prompt_id
from entelia_session.user import UserSession
from entelia_std import authz, jcs, runtime
from entelia_std import protocol as P
from entelia_std.record import St
from translated import translate, typed

LANE, CTRL, BOBS = "0123456789abcdef0123456789abcdef", "c" * 32, "b" * 32
ALLOW = {"alice": ["session:task", "session:reserve", "session:release", "session:lane_close", "session:respond",
                   "session:delegate", "delegate-to:bob"],
         "bob": ["session:reserve", "session:release", "session:lane_close", "session:respond"],
         "carol": ["session:reserve", "session:respond"]}


@pytest.fixture(autouse=True)
def worker(request, tmp_path):
    if "deployment" in request.fixturenames:  # the deployment's Workers have their own configuration
        yield
        return
    (tmp_path / "key").write_text("k")
    runtime.configure({"assertion_key_file": str(tmp_path / "key"), "policy": {"allow": ALLOW}})
    yield
    runtime.configure({})


def req(op: str, who: str = "alice", **x) -> bytes:
    return json.dumps({"op": op, **x, "assertion": authz.identity().mint(who, "session.cccccccc")}).encode()


# ---- the world -----------------------------------------------------------------------------------

def allowed(u: str, q: str) -> bool:
    return q in ALLOW.get(u, ())


def contracts(h: list, records: list) -> list[str]:
    """What SEL3–SEL13's checkers report of the programs. The asker is no program: these tests make
    it break the caller's discipline (it releases calls it read no answer to), whatever the service
    then has to keep. Its own commits are therefore not judged."""
    return [p for p in checked(h, records, allowed)[0] if not p.split("] ", 1)[1].split(": ")[0].endswith(" asker")]


class World:
    """``U`` and ``UI`` joined by ``UI.parent``, and the asker's channel to ``UI``. Commits are
    applied as the CEM's local steps (api.md §2.3); the history (states after each commit, and each
    commit's record) is kept in the Engine's inspection format for the checker."""

    def __init__(self, keep_history: bool = True) -> None:
        self.keep_history = keep_history
        self.saved: list = []
        self.dirty = {"U", "UI"}  # the programs whose view changed since their last empty translate
        self.own: dict[Endpoint, str] = {}
        self.inc: dict[Endpoint, Payload] = {}
        self.prog = {"U": UserSession(), "UI": UserInteraction()}
        self.x = 0
        parent = Endpoint(Init(1), "+")  # UI's end; U holds the dual
        self.asker = Endpoint(Init(2), "-")  # the asker's end; UI holds the dual
        for e, o in ((parent, "UI"), (parent.dual, "U"), (self.asker, "asker"), (self.asker.dual, "UI")):
            self.own[e], self.inc[e] = o, Payload()
        # the session's limits are committed at its creation (session.md §9): those a Session Provider configured so would give it
        self.state = {"U": SessionState(principal="alice", session="cccccccc", alias="session.cccccccc",
                                        limits=dict(runtime.config().get("session_limits") or {})),
                      # no expiry: this world applies no spawn, and these scenarios are not about time (the expiry's
                      # own tests are in test_interaction_executor.py)
                      "UI": InteractionState(parent=parent, expiry_ms=None)}
        self.inputs: list[bytes] = []
        self.next_key = 1
        self.history = [self.snapshot()] if keep_history else []
        self.records: list[dict] = []
        self.save()

    # -- what the asker and the user do (outside the programs) --
    def ask(self, question: str = "ok?", responders: list | None = None, observers: list | None = None, **what) -> int:
        k = self.next_key
        self.next_key += 1
        only = {k: v for k, v in (("responders", responders), ("observers", observers)) if v is not None}
        self.put(self.asker, P.Call(k, {"op": "ask", "question": question, **only, **what}))
        return k

    def put(self, end: Endpoint, m: P.StdMessage) -> None:
        """``m`` written on ``end`` (held outside the programs) in a commit of its writer's: incoming
        at its dual."""
        self.inc[end.dual] = self.inc[end.dual] + m.payload()
        self.dirty.add(self.own[end.dual])
        if self.keep_history:
            self.records.append({"actor": self.own[end], "steps": [{"op": "write", "ep": P.ref(end), "value": m.payload().to_json()}]})
            self.history.append(self.snapshot())
            self.save()

    def submit(self, *bodies: bytes) -> None:
        self.inputs += bodies
        self.dirty.add("U")

    def replies(self) -> list:
        out = []
        for m, n in self.inc[self.asker].items():
            v = P.Reply.from_bytes(m)
            if type(v) is P.Reply:
                out += [v] * n
        return out

    # -- commits --
    def view(self, name: str) -> View:
        return View(typed(self.prog[name], self.state[name]),
                    {e: self.inc[e] for e, o in self.own.items() if o == name})

    def commit(self, name: str, apply: bool = True):
        """One commit of ``name`` (the pending inputs, for ``U``); None if it has nothing to do."""
        if name not in self.dirty:  # translate is a function of the view: still nothing to do
            return None
        self.x += 1
        inputs = list(enumerate(self.inputs)) if name == "U" else []
        c = translate(self.prog[name], self.view(name), x=self.x, n=0, inputs=inputs)
        if c.kind != "step":
            self.dirty.discard(name)
            return None
        if apply:
            self.apply(name, c)
        return c

    def apply(self, name: str, c) -> None:
        before, realized = dict(self.own), []
        if name == "U":
            taken = set(c.inputs)
            self.inputs = [b for i, b in enumerate(self.inputs) if i not in taken]
        for st in c.steps:
            realized.append(self.realized(st))
            if isinstance(st, Write):
                if st.ep.dual in self.own:
                    self.inc[st.ep.dual] = self.inc[st.ep.dual] + st.value
            elif isinstance(st, Read):
                self.inc[st.ep] = st.rest
            elif isinstance(st, Dup):
                e = Endpoint(st.chan, st.sign)
                self.own[e], self.inc[e] = name, Payload()
                self.own[e.dual] = name if self.own.get(st.via.dual) == name else self.own[st.via.dual]
                self.inc[e.dual] = Payload()
            elif isinstance(st, Xfer):
                self.own[st.ep] = self.own[st.via.dual]
            elif isinstance(st, Close):
                for e in (Endpoint(st.chan, "+"), Endpoint(st.chan, "-")):
                    self.own.pop(e, None)
                    self.inc.pop(e, None)
            elif isinstance(st, Term):
                del self.prog[name]
        if name in self.state:
            self.state[name] = c.states[-1]
        touched = {st.ep.dual for st in c.steps if isinstance(st, Write)} | {st.ep for st in c.steps if isinstance(st, Xfer)}
        self.dirty |= {name} | {o for e, o in self.own.items() if e in touched or before.get(e) != o}
        if self.keep_history:
            self.records.append({"actor": name, "steps": realized})
            self.history.append(self.snapshot())
            self.save()

    def realized(self, st) -> dict:
        """The step as the Engine's journal has it: a read names the end its message was written
        through, and an end given away names who received it."""
        out = st.to_json()
        if isinstance(st, Read):
            out["ep"] = P.ref(st.ep.dual)
        elif isinstance(st, Xfer):
            out["target"] = self.own[st.via.dual]
        return out

    def save(self) -> None:
        if self.keep_history:
            self.saved.append(copy.deepcopy((self.own, self.inc, self.state, set(self.prog))))

    def restore(self, i: int) -> None:
        """A restore to after commit ``i``: the states and channels of then; the retained history
        is its prefix, and goes on from there (D6 restore). Inputs not yet taken are fenced (E-09):
        none is taken after the restore."""
        own, inc, state, names = copy.deepcopy(self.saved[i])
        self.own, self.inc, self.state = own, inc, state
        self.prog = {n: p for n, p in self.prog.items() if n in names}
        self.history, self.records, self.saved = self.history[:i + 1], self.records[:i], self.saved[:i + 1]
        self.inputs = []
        self.dirty = set(self.prog)

    def settle(self, *names: str, limit: int = 200) -> int:
        """Commits of ``names`` (default both) until none has anything to do; the number made."""
        names = names or ("U", "UI")
        made = 0
        for _ in range(limit):
            stepped = False
            for n in names:
                if n in self.prog and self.commit(n) is not None:
                    stepped, made = True, made + 1
            if not stepped:
                return made
        raise AssertionError("the world did not settle")

    def snapshot(self) -> checks.Snapshot:
        s = checks.Snapshot({"executors": {n: {"data": typed(self.prog[n], self.state[n]).to_json()} for n in self.prog}, "channels": {}})
        chans: dict = {}
        for e, o in self.own.items():
            side = chans.setdefault(checks.key(e.chan.to_json()), {"+": {"owner": None, "h": []}, "-": {"owner": None, "h": []}})
            side[e.sign]["owner"] = o
            side[e.dual.sign]["h"] = self.inc[e].to_json()  # messages to e, held on its writer's side
        s.channels = chans
        return s

    def violations(self, settled: int = checks.SETTLED_PROMPTS) -> list[str]:
        return checks.interaction(self.history, self.records, settled) + checks.tool_records(self.history) \
            + checks.ingress(self.history, allowed) + contracts(self.history, self.records)

    # -- reading --
    @property
    def u(self) -> SessionState:
        return self.state["U"]

    @property
    def ui(self) -> InteractionState:
        return self.state["UI"]

    def written(self, cls) -> list:
        """Every ``cls`` message written, by any program, over the history."""
        out = []
        for r in self.records:
            for st in r["steps"]:
                if st["op"] == "write":
                    for m, n in Payload.from_json(st["value"]).items():
                        v = cls.from_bytes(m)
                        if type(v) is cls:
                            out += [v] * n
        return out

    def prompt(self) -> dict:
        [p] = self.u.prompts
        return p

    def by_seq(self, seq: int) -> dict:
        return self.u.requests[str(seq)]

    def seen(self, seq: int, who: str = "alice") -> dict:
        """What the User API shows ``who`` of request ``seq`` (``status``, ``result``, ``observation``)."""
        from entelia_session.gateway import request_view
        return request_view(self.u, str(seq), who)


def world(*delegate: str) -> World:
    """A world whose ``U`` granted alice a work lane [0, 1024) and a control lane [1024, 2048); with
    ``delegate``, alice delegated ``respond``, ``reserve`` and ``release`` to each, in an earlier
    commit, and each reserved a control lane of its own."""
    w = World()
    w.submit(req("reserve", lane=LANE, at=0))
    w.settle("U")
    w.submit(req("reserve", lane=CTRL, at=1024, kind="control"))
    w.settle("U")
    for n, who in enumerate(delegate):
        w.submit(req("delegate", lane=LANE, seq=n, key=f"g{n}", to=who, scope=["respond", "reserve", "release"]))
        w.settle("U")
        w.submit(req("reserve", who=who, lane=BOBS[:-1] + str(n), at=w.u.next_seq, kind="control"))
        w.settle("U")
    return w


def respond(seq: int, answer, who: str = "alice", prompt: str | None = None, lane: str = CTRL, w: World | None = None) -> bytes:
    pid = prompt if prompt is not None else checks.key(P.ref(w.prompt().iota)["chan"])
    return req("respond", who=who, lane=lane, seq=seq, key=f"r{seq}", prompt=pid, answer=answer)


def pid_of(w: World) -> str:
    return prompt_id(w.prompt().iota)


def asked(*delegate: str) -> World:
    w = world(*delegate)
    w.ask()
    w.settle()
    assert w.prompt().status == "pending"
    return w


# ---- I-01…I-07 -------------------------------------------------------------------------------------

def test_i01_a_response_is_dispatched_then_done_from_the_services_resolution():
    w = asked()
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    w.settle("U")
    r = w.by_seq(1024)
    assert r.status is Stage.DISPATCHED and w.prompt().status == "pending"  # U resolved nothing itself
    assert [(m.answer, m.principal) for m in w.written(P.Respond)] == [("yes", "alice")]
    assert w.ui.record[0].st is St.INTENT
    w.settle("UI")  # the service's resolving commit
    assert w.ui.record[0].st is St.DONE and w.by_seq(1024).status is Stage.DISPATCHED
    w.settle()
    assert w.by_seq(1024).out == P.ok({"answer": "yes", "by": "alice"})
    assert w.prompt().status == "resolved" and (w.prompt().answer, w.prompt().by) == ("yes", "alice")
    assert [r.out for r in w.replies()] == [P.ok({"answer": "yes", "by": "alice"})]
    assert len(w.written(P.Resolved)) == 1
    assert w.violations() == []


def test_i02_the_same_request_retried_writes_nothing_more():
    w = asked()
    body = req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes")
    w.submit(body)
    w.settle()
    w.submit(body, body)
    w.settle()
    assert len(w.written(P.Respond)) == 1 and w.u.conflicts == []
    assert w.by_seq(1024).out == P.ok({"answer": "yes", "by": "alice"})
    assert w.violations() == []


def test_i03_approve_and_refuse_at_once_have_one_resolution():
    w = asked("bob")
    bob = BOBS[:-1] + "0"
    w.submit(req("respond", lane=CTRL, seq=1024, key="a", prompt=pid_of(w), answer="yes"),
             req("respond", who="bob", lane=bob, seq=2048, key="b", prompt=pid_of(w), answer="no"))
    w.settle()
    assert len(w.written(P.Respond)) == 1  # the first in U's input order
    one = P.ok({"answer": "yes", "by": "alice"})
    assert w.by_seq(1024).status is Stage.DONE and w.by_seq(1024).out == one
    # bob's was never dispatched: it has no result, and stays accepted (I0); what it sees is apart
    assert w.by_seq(2048).status is Stage.ACCEPTED and w.by_seq(2048).out is None
    assert w.seen(2048, "bob") == {"status": "accepted", "observation": {
        "status": "already_resolved", "resolution": {"answer": "yes", "by": "alice"}}}
    assert w.seen(1024) == {"status": "done", "result": one}
    assert [r.out for r in w.replies()] == [one]
    assert w.violations() == []


def test_i03_a_later_response_is_never_dispatched_and_observes_the_resolution():
    w = asked()
    w.submit(req("respond", lane=CTRL, seq=1024, key="a", prompt=pid_of(w), answer="yes"))
    w.settle()
    w.submit(req("respond", lane=CTRL, seq=1025, key="b", prompt=pid_of(w), answer="no"))
    w.settle()
    assert w.by_seq(1025).status is Stage.ACCEPTED and w.by_seq(1025).out is None
    assert w.seen(1025)["observation"] == {"status": "already_resolved", "resolution": {"answer": "yes", "by": "alice"}}
    assert len(w.written(P.Respond)) == 1
    assert w.violations() == []
    w.submit(req("release", lane=CTRL, below=1026))  # I0: the acknowledgement retires an accepted entry
    w.settle()
    assert not {"1024", "1025"} & set(w.u.requests) and w.violations() == []


def test_a_response_to_a_pending_prompt_is_not_released():
    w = asked()
    w.submit(req("respond", lane=CTRL, seq=1024, key="a", prompt=pid_of(w), answer="yes"))
    w.settle("U")
    w.submit(req("release", lane=CTRL, below=1025))
    w.settle("U")
    assert w.by_seq(1024).status is Stage.DISPATCHED and w.u.refused >= 1 and w.violations() == []


def test_i04_an_unauthorized_response_changes_nothing_and_writes_nothing():
    w = asked()
    # carol: no delegation (BoundAuthorized refuses): only the refused count changes
    w.submit(req("reserve", who="carol", lane="d" * 32, at=w.u.next_seq, kind="control"))
    w.submit(req("respond", who="carol", lane="d" * 32, seq=w.u.next_seq, key="c", prompt=pid_of(w), answer="no"))
    before = (copy.deepcopy(w.u.requests), copy.deepcopy(w.u.prompts))
    w.settle()
    assert (w.u.requests, w.u.prompts) == before and w.u.refused >= 1
    assert w.written(P.Respond) == [] and w.ui.record[0].st is St.INTENT
    assert w.violations() == []


def test_i04_a_delegate_added_after_the_prompt_is_not_its_responder():
    """R7, U's own policy: fixed when U takes the prompt; a later delegation does not widen it."""
    w = world()
    w.ask()
    w.settle()
    w.submit(req("delegate", lane=LANE, seq=0, key="g", to="bob", scope=["respond", "reserve"]))
    w.settle("U")
    w.submit(req("reserve", who="bob", lane=BOBS, at=w.u.next_seq, kind="control"))
    w.settle("U")
    w.submit(req("respond", who="bob", lane=BOBS, seq=w.u.next_seq - 1024, key="b", prompt=pid_of(w), answer="no"))
    w.settle()
    [r] = [r for r in w.u.requests.values() if r.op == "respond"]
    assert r.out == P.refused("not_permitted") and w.written(P.Respond) == []
    assert w.prompt().status == "pending" and w.prompt().allowed == ["alice"]
    assert w.violations() == []


def test_i05_a_delegate_in_a_responds_and_is_recorded_as_the_responder():
    w = asked("bob")
    assert w.prompt().allowed == ["alice", "bob"] and w.prompt().responders is None
    w.submit(req("respond", who="bob", lane=BOBS[:-1] + "0", seq=2048, key="b", prompt=pid_of(w), answer="from bob"))
    w.settle()
    out = P.ok({"answer": "from bob", "by": "bob"})
    assert w.by_seq(2048).by == "bob" and w.by_seq(2048).out == out
    assert w.prompt().by == "bob" and w.ui.record[0].out == out  # I-14: the delegate, not the principal
    assert w.violations() == []


def test_i04_the_askers_restriction_and_us_policy_both_apply():
    """R7: the asker restricts its prompt to bob and carol. Alice, allowed by U's policy, is
    outside the asker's restriction: refused ``not_responder``. Carol, named by the asker but with
    no delegation, cannot even number a request in the session. Bob passes both."""
    w = world("bob")
    w.ask(responders=["bob", "carol"])
    w.settle()
    assert w.prompt().responders == ["bob", "carol"] and w.prompt().allowed == ["alice", "bob"]
    w.submit(req("respond", lane=CTRL, seq=1024, key="a", prompt=pid_of(w), answer="no"))
    w.settle()
    assert w.by_seq(1024).out == P.refused("not_responder") and w.written(P.Respond) == []
    w.submit(req("reserve", who="carol", lane="d" * 32, at=w.u.next_seq, kind="control"))
    w.settle()
    assert w.u.refused >= 1  # carol: no delegation, so not even a lane (BoundAuthorized)
    w.submit(req("respond", who="bob", lane=BOBS[:-1] + "0", seq=2048, key="b", prompt=pid_of(w), answer="yes"))
    w.settle()
    assert w.by_seq(2048).out == P.ok({"answer": "yes", "by": "bob"})
    assert w.violations() == []


def test_i04_a_malformed_restriction_is_refused_at_the_ask():
    w = world()
    w.ask(responders="bob")
    w.settle()
    assert w.u.prompts == [] and [r.out for r in w.replies()] == [P.refused("bad_request")]


def test_i06_the_service_ending_withdraws_its_pending_prompt():
    w = asked()
    w.put(w.ui.parent.dual, P.Stop())  # U stops it (the session's end)
    w.settle("UI")
    assert "UI" not in w.prog or w.ui.step == "ENDED"
    w.settle()
    assert w.prompt().status == "withdrawn"
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    w.settle()
    assert w.by_seq(1024).status is Stage.ACCEPTED and w.by_seq(1024).out is None
    assert w.seen(1024) == {"status": "accepted", "observation": {"status": "withdrawn"}}
    assert w.written(P.Respond) == []
    assert w.violations() == []


def test_i06_a_dispatched_response_has_no_result_when_the_prompt_is_withdrawn():
    """The service gave ι back before reading the response U had written: U reads its own
    ``Respond`` back and withdraws the prompt. The response was dispatched and nobody replied to it:
    it stays ``dispatched`` with no result, and observes the withdrawal."""
    w = asked()
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    w.settle("U")
    iota = w.prompt().iota
    w.own[iota.dual] = "U"  # the service handed its end over, the Respond unread on it
    w.dirty.add("U")
    w.history[-1] = w.snapshot()
    w.settle("U")
    assert w.prompt().status == "withdrawn"
    assert w.by_seq(1024).status is Stage.DISPATCHED and w.by_seq(1024).out is None
    assert w.seen(1024) == {"status": "dispatched", "observation": {"status": "withdrawn"}}
    w.submit(req("release", lane=CTRL, below=1025))
    w.settle("U")
    assert "1024" not in w.u.requests
    assert w.violations() == []


@pytest.mark.parametrize("lost", range(12))
def test_i07_a_lost_commit_changes_no_outcome(lost):
    """A Worker fault at each commit of the flow: that commit is computed and not applied (its
    Worker died before committing); the next activation computes it again. One Respond, one
    Resolved, one answer, the same results."""
    w = asked()
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    n = 0
    for _ in range(50):
        stepped = False
        for name in ("U", "UI"):
            if n == lost:
                w.commit(name, apply=False)
                n += 1
            if w.commit(name) is not None:
                stepped, n = True, n + 1
        if not stepped:
            break
    assert len(w.written(P.Respond)) == 1 and len(w.written(P.Resolved)) == 1
    assert w.by_seq(1024).out == P.ok({"answer": "yes", "by": "alice"}) and len(w.replies()) == 1
    assert w.violations() == []


# ---- I-08 restore, I-09 release ---------------------------------------------------------------------

def test_i08_a_response_restored_away_is_never_taken_and_a_new_one_resolves():
    w = asked()
    before = len(w.records)
    w.submit(req("respond", lane=CTRL, seq=1024, key="old", prompt=pid_of(w), answer="old"))
    w.settle()
    assert w.prompt().status == "resolved"
    w.restore(before)
    assert w.prompt().status == "pending" and "1024" not in w.u.requests and w.ui.record[0].st is St.INTENT
    w.settle()
    assert w.prompt().status == "pending"  # the old response is gone with its commits
    w.submit(req("respond", lane=CTRL, seq=1024, key="new", prompt=pid_of(w), answer="new"))
    w.settle()
    assert w.prompt().answer == "new" and w.by_seq(1024).out == P.ok({"answer": "new", "by": "alice"})
    assert w.violations() == []  # I-14: monotone within the retained history


def test_i09_a_release_removes_no_pending_prompt_and_no_intent():
    w = asked()
    w.ask("again?")
    w.settle()
    first = [p for p in w.u.prompts if p.question == "ok?"][0]
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=prompt_id(first.iota), answer="yes"))
    w.settle()
    w.submit(req("release", lane=CTRL, below=1025))
    w.put(w.asker, P.Release(10))
    w.settle()
    assert "1024" not in w.u.requests
    assert [p.status for p in w.u.prompts] == ["resolved", "pending"]  # within settled_prompts: kept
    assert [k.st.value for k in w.ui.record] == ["intent"]  # the done one released (T0), the intent kept
    assert w.violations() == []


# ---- I-10 bounded ------------------------------------------------------------------------------------

def _bounded_run(w: World, rounds: int, keep: int, batch: int = 1) -> int:
    """``rounds × batch`` prompts asked, answered and released, ``batch`` at a time; the state
    stays bounded throughout. Returns the largest number of prompts U held."""
    lane, at, n_lane = CTRL, 1024, 0
    seq = at
    most = 0
    for n in range(rounds):
        if seq + batch > at + 1024:  # the control lane is used up: released to its end (finished,
            n_lane += 1  # then dropped: request-identity.md R5), closed, and a new one reserved
            w.submit(req("release", lane=lane, below=at + 1024))
            w.settle()
            w.submit(req("lane_close", lane=lane))
            w.settle()
            lane, at = f"{n_lane:032x}", w.u.next_seq
            w.submit(req("reserve", lane=lane, at=at, kind="control"))
            w.settle()
            seq = at
        for k in range(batch):
            w.ask(f"q{n}.{k}")
        w.settle()
        pending = [p for p in w.u.prompts if p.status == "pending"]
        assert len(pending) == batch, (n, len(pending))
        for p in pending:
            w.submit(req("respond", lane=lane, seq=seq, key=f"r{seq}", prompt=prompt_id(p.iota), answer="yes"))
            seq += 1
        w.settle()
        assert not [p for p in w.u.prompts if p.status == "pending"], n
        most = max(most, len(w.u.prompts))
        w.submit(req("release", lane=lane, below=seq))
        w.put(w.asker, P.Release(w.next_key))
        w.inc[w.asker] = Payload()  # the asker read its answers
        w.settle()
        assert len(w.u.prompts) <= keep, (n, len(w.u.prompts))  # nothing unreleased names one
        assert not w.ui.record and len(w.ui.questions) <= keep and not w.ui.notices, n
        assert len(w.own) <= 2 * keep + 4, n  # the channels: ι of kept prompts, parent, asker
        assert not [r for r in w.u.requests.values() if r.op == "respond"], n
    return most


@pytest.mark.bounds
def test_i10_ten_thousand_prompts_stay_bounded():
    """10 000 prompts, 10 at a time, with ``settled_prompts`` 8: U keeps at most the last 8 settled
    ones plus those an unreleased response names; the service's record and identities, and the
    channels, follow. (The bound is the setting's; the SDK copies the state at each commit, so the
    run is about 4 commits per prompt on a state that stays this size.)"""
    runtime.configure({**runtime.config(), "session_limits": {"settled_prompts": 8}})
    w = world()
    w.keep_history = False
    most = _bounded_run(w, 1000, 8, batch=10)
    assert most <= 8 + 10, most
    assert len(w.u.prompts) == 8 and len(w.u.lanes) <= 3  # the work lane, the open control lane, one closing


@pytest.mark.bounds
def test_i10_a_thousand_prompts_with_the_default_limit():
    """The default ``settled_prompts`` (64), unset in the configuration: 1 000 prompts."""
    runtime.configure({k: v for k, v in runtime.config().items() if k != "session_limits"})
    w = world()
    w.keep_history = False
    most = _bounded_run(w, 100, 64, batch=10)
    assert most <= 64 + 10, most
    assert len(w.u.prompts) == 64


def test_i10_a_short_run_conforms_with_a_small_limit():
    runtime.configure({**runtime.config(), "session_limits": {"settled_prompts": 4}})
    w = world()
    _bounded_run(w, 12, 4, batch=3)
    assert w.violations(settled=4) == []


# ---- I-12 delivery, I-13 the asker gone, I-14 within one history -------------------------------------

class ReadsFirst(UserInteraction):
    """What was read goes in a commit of its own, as it does when the state is large."""

    @state(SERVE)
    def serve(self, ctx):
        ctx.commit()
        super().serve(ctx)


def resolved_not_delivered(program=ReadsFirst) -> World:
    """The service's resolving commit made, its ``Resolved`` queued and not yet written."""
    w = asked()
    w.prog["UI"] = program()
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    w.settle("U")
    w.commit("UI")
    assert w.ui.record[0].st is St.DONE and len(w.ui.notices) == 1 and w.written(P.Resolved) == []
    return w


def delivered(w: World) -> None:
    w.settle()
    assert [(m.answer, m.by) for m in w.written(P.Resolved)] == [("yes", "alice")]
    assert w.prompt().status == "resolved" and w.by_seq(1024).out == P.ok({"answer": "yes", "by": "alice"})
    assert w.violations() == []


def test_i12_the_service_ending_writes_the_resolution_first():
    w = resolved_not_delivered()
    w.put(w.ui.parent.dual, P.Stop())
    w.settle("UI")
    delivered(w)  # resolved, never withdrawn


def test_i12_a_worker_failure_loses_no_resolution():
    w = resolved_not_delivered()
    w.commit("UI", apply=False)  # the Worker died before committing the write
    delivered(w)


def test_i12_a_release_of_the_call_loses_no_resolution():
    w = resolved_not_delivered()
    w.put(w.asker, P.Release(10))
    w.settle("UI")
    assert w.ui.record == []  # the done entry released (T0)
    delivered(w)


def test_i12_the_askers_end_returned_loses_no_resolution():
    w = resolved_not_delivered()
    asker_ended(w)
    delivered(w)
    assert w.ui.record == [] and w.asker not in w.own  # told, then gone with its channel (T0″)


def asker_ended(w: World) -> None:
    """The asker read what it was answered and gave its end back (C6.5), in a commit of its own."""
    read = [{"op": "read", "ep": P.ref(w.asker.dual), "rest": [], "value": w.inc[w.asker].to_json()}]
    w.inc[w.asker] = Payload()
    w.own[w.asker] = "UI"
    w.dirty.add("UI")
    w.records.append({"actor": "asker", "steps": read + [{"op": "xfer", "ep": P.ref(w.asker), "via": P.ref(w.asker), "target": "UI"}]})
    w.history.append(w.snapshot())
    w.save()


def test_an_ended_askers_channel_takes_its_told_results_and_no_other():
    """T0″: the asker ended without releasing. Its channel is closed, its told results with it; the ι of
    the prompt stays U's to see. The question it withdrew stays recorded and holds nothing open:
    the service still ends with its session."""
    w = asked()
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    w.settle()
    again = w.ask("again?")
    w.settle()  # shown first: read together, the withdrawal could take it unshown (H7), as the order of reading decides
    w.put(w.asker, P.Withdraw(key=again))
    w.settle()
    asker_ended(w)
    w.settle()
    assert w.asker not in w.own and [(k.job.key, k.st.value) for k in w.ui.record] == [(2, "uncertain")]
    assert w.ui.low == {} and [p.status for p in w.u.prompts] == ["resolved", "withdrawn"]
    w.put(w.ui.parent.dual, P.Stop())
    w.settle()
    assert "UI" not in w.prog and w.violations() == []


@pytest.mark.parametrize("rotation", [0, 1])
def test_an_ask_and_its_withdraw_read_together_are_withdrawn_in_either_order(rotation):
    """interaction.md change 1: the scenario above with the ``ask`` and its ``withdraw`` read in one activation (the
    settle between them left out), in both orders the service can be offered them (rotated by the right's id): the
    question is never shown, the ``ask`` is ``refused(withdrawn)``, and the service still ends with its session."""
    w = asked()
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    w.settle()
    again = w.ask("again?")
    w.put(w.asker, P.Withdraw(key=again))
    w.x = 99 + rotation                     # the right of the service's next commit: 100 + rotation
    w.settle()
    assert [r.out for r in w.replies() if r.key == again] == [P.refused("withdrawn")]
    assert [p.status for p in w.u.prompts] == ["resolved"] and len(w.written(P.Prompt)) == 1
    assert [(k.job.key, k.st.value) for k in w.ui.record] == [(1, "done")] and not w.inc[w.asker.dual]
    asker_ended(w)
    w.settle()
    w.put(w.ui.parent.dual, P.Stop())
    w.settle()
    assert "UI" not in w.prog and w.violations() == []


def test_an_asker_that_ends_without_withdrawing_leaves_no_prompt_pending():
    """Nobody waits for the answer: as if withdrawn (R4), with no reply into a channel without a reader."""
    w = asked()
    asker_ended(w)
    w.settle()
    assert w.prompt().status == "withdrawn" and w.asker not in w.own and w.written(P.Reply) == []
    w.put(w.ui.parent.dual, P.Stop())
    w.settle()
    assert "UI" not in w.prog and w.violations() == []


def test_the_record_stays_bounded_over_askers_that_release_nothing():
    """Each asker asks, is answered and ends, releasing nothing: its told results go with its channel
    (T0″), their identities with ι, which U gives up with its prompt (R5). With T0's release alone
    the record would hold one entry for each call ever answered."""
    runtime.configure({**runtime.config(), "session_limits": {"settled_prompts": 2}})
    w = world()
    w.keep_history = False
    for n in range(100):
        w.asker = Endpoint(Init(10 + n), "-")
        for e, o in ((w.asker, "asker"), (w.asker.dual, "UI")):
            w.own[e], w.inc[e] = o, Payload()
        w.ask(f"q{n}")
        w.settle()
        w.submit(req("respond", lane=CTRL, seq=1024 + n, key=f"r{n}", prompt=prompt_id(w.u.prompts[-1].iota), answer="yes"))
        w.settle()
        assert [k.st.value for k in w.ui.record] == ["done"], n
        w.inc[w.asker], w.own[w.asker] = Payload(), "UI"  # it read its answer, and ended
        w.dirty.add("UI")
        w.submit(req("release", lane=CTRL, below=1025 + n))
        w.settle()
        assert w.ui.record == [] and w.ui.low == {} and w.asker not in w.own, n
        assert len(w.ui.questions) <= 2 and len(w.u.prompts) <= 2 and len(w.own) <= 4 + 2 * 2, n


def test_i13_the_asker_withdraws_its_prompt():
    w = asked()
    key = w.ui.record[0].job.key
    w.submit(req("respond", lane=CTRL, seq=1024, key="late", prompt=pid_of(w), answer="yes"))
    w.put(w.asker, P.Withdraw(key=key))
    w.settle("UI")
    w.settle()
    assert [r.out for r in w.replies()] == [P.UNCERTAIN]  # T3
    assert w.ui.record[0].st is St.UNCERTAIN  # T0: kept (Formal's intent), its outcome settled
    assert w.prompt().status == "withdrawn"
    assert w.by_seq(1024).status is Stage.ACCEPTED and w.by_seq(1024).out is None  # withdrawn first: nobody to send it to
    assert w.seen(1024) == {"status": "accepted", "observation": {"status": "withdrawn"}}
    assert w.violations() == []


def test_i13_a_question_withdrawn_before_it_was_shown_never_is():
    w = world()
    key = w.ask("is it needed?")
    w.put(w.asker, P.Withdraw(key=key))
    w.settle()
    assert [r.out for r in w.replies()] == [P.refused("withdrawn")] and w.u.prompts == [] and w.ui.record == []


def test_i13_a_response_not_admitted_is_told_before_the_question_is_withdrawn():
    w = world()
    w.ask(responders=["alice"])
    w.settle()
    key = w.ui.record[0].job.key
    iota = w.prompt().iota
    w.put(iota, P.Respond(iota=P.ref(iota)["chan"], request=7, principal="mallory", answer="yes"))
    w.put(w.asker, P.Withdraw(key=key))
    w.settle("UI")
    told = [P.NotAdmitted.from_bytes(m) for m, _ in w.inc[iota.dual].items()] + [P.NotAdmitted.from_bytes(m) for m, _ in w.inc[iota].items()]
    assert [(m.request, m.why) for m in told if isinstance(m, P.NotAdmitted)] == [(7, "not_responder")]
    w.settle()
    assert [r.out for r in w.replies()] == [P.UNCERTAIN]


def test_i13_a_response_read_before_the_withdrawal_resolves_it():
    w = asked()
    key = w.ui.record[0].job.key
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    w.settle("U")  # the Respond is on ι, unread
    w.put(w.asker, P.Withdraw(key=key))
    w.settle()
    assert [r.out for r in w.replies()] == [P.ok({"answer": "yes", "by": "alice"})]
    assert w.prompt().status == "resolved"
    assert w.violations() == []


def test_i14_settled_prompts_are_kept_then_reclaimed_with_their_channel():
    runtime.configure({**runtime.config(), "session_limits": {"settled_prompts": 1}})
    w = world()
    for n in range(3):
        w.ask(f"q{n}")
        w.settle()
        w.submit(req("respond", lane=CTRL, seq=1024 + n, key=f"r{n}", prompt=prompt_id(w.u.prompts[-1].iota), answer="y"))
        w.settle()
    assert len(w.u.prompts) == 3  # each named by an unreleased response
    w.submit(req("release", lane=CTRL, below=1027))
    w.put(w.asker, P.Release(10))
    w.settle()
    assert [p.question for p in w.u.prompts] == ["q2"]  # the last settled prompt is kept (R5)
    assert len(w.ui.questions) == 1 and w.ui.record == []  # the others' ι closed by the service, dropped from ids
    assert len(w.own) == 2 + 2 + 2  # parent, asker, and q2's ι
    assert w.violations(settled=1) == []


def test_i14_closing_iota_removes_no_entry_and_no_identity():
    """U drops its prompts (its lane released) and their ι close, while the asker released nothing:
    every ``done`` entry and its identity stay, until T0's release."""
    runtime.configure({**runtime.config(), "session_limits": {"settled_prompts": 1}})
    w = world()
    for n in range(3):
        w.ask(f"q{n}")
        w.settle()
        w.submit(req("respond", lane=CTRL, seq=1024 + n, key=f"r{n}", prompt=prompt_id(w.u.prompts[-1].iota), answer="y"))
        w.settle()
    w.submit(req("release", lane=CTRL, below=1027))
    w.settle()
    assert len(w.u.prompts) == 1 and sum(e in w.own for e in w.ui.questions) == 1  # two ι are closed
    assert [k.st.value for k in w.ui.record] == ["done"] * 3 and len(w.ui.questions) == 3
    assert w.violations(settled=1) == []
    w.put(w.asker, P.Release(10))
    w.settle()
    assert w.ui.record == [] and len(w.ui.questions) == 1
    assert w.violations(settled=1) == []


# ---- what a message is about (SEL10 ``response μ``, SEL7.3 ``reply μ``) -----------------------------

def test_a_response_and_its_resolution_name_the_question_and_the_request():
    w = asked()
    iota = P.ref(w.prompt().iota)["chan"]
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    w.settle()
    assert [(m.iota, m.request, m.principal, m.answer) for m in w.written(P.Respond)] == [(iota, 1024, "alice", "yes")]
    assert [(m.iota, m.request, m.by, m.answer) for m in w.written(P.Resolved)] == [(iota, 1024, "alice", "yes")]


def test_the_service_refuses_a_response_naming_another_question():
    w = asked()
    w.ask("other?")
    w.settle()
    one, two = (p.iota for p in w.u.prompts)
    before = copy.deepcopy(w.ui.record)
    w.put(one, P.Respond(iota=P.ref(two)["chan"], request=1, answer="yes", principal="alice"))
    w.settle("UI")
    assert w.ui.record == before and w.ui.notices == [] and w.written(P.Resolved) == [] and w.ui.strays == 1


def test_u_refuses_a_resolution_naming_another_question():
    w = asked()
    w.ask("other?")
    w.settle()
    one, two = (p.iota for p in w.u.prompts)
    w.put(one.dual, P.Resolved(iota=P.ref(two)["chan"], request=1, answer="yes", by="alice"))
    w.settle("U")
    assert [p.status for p in w.u.prompts] == ["pending", "pending"] and w.u.strays == 1


# ---- announced before removed (Announced; T0 allows the removal, it does not hurry it) --------------

BESIDE = {  # what may share the release's commit, each taking that commit's transition
    "nothing": lambda w: None,
    "an unknown op": lambda w: w.put(w.asker, P.Call(90, {"op": "nope"})),
    "a released key": lambda w: w.put(w.asker, P.Call(1, {"op": "ask", "question": "again?"})),
    "a new ask": lambda w: w.put(w.asker, P.Call(91, {"op": "ask", "question": "new?"})),
}


@pytest.mark.parametrize("beside", BESIDE)
def test_a_released_result_is_announced_before_it_is_removed(beside):
    w = resolved_not_delivered()
    w.put(w.asker, P.Release(10))
    BESIDE[beside](w)
    w.settle()
    assert [(m.answer, m.by) for m in w.written(P.Resolved)] == [("yes", "alice")]
    told = next(i for i, r in enumerate(w.records) if any(isinstance(m, P.Resolved) for _, m in checks.written(r)))
    iota = P.ref(w.u.prompts[0].iota)["chan"]
    held = [e for s in w.history[told:told + 2] for e in s.states["UI"][1]["record"]
            if e["iota"]["chan"] == iota and e["st"] == "done"]
    assert held, "the resolution was told when neither the view nor the final state recorded it"
    assert all(k.st is St.INTENT for k in w.ui.record)  # the release was honoured, not ignored
    assert w.violations() == []


def test_a_release_read_before_the_response_still_removes_the_result():
    """The asker releases its key while the question is pending (T0 keeps the intent); once it is
    resolved and told, the result is below ``low`` and goes."""
    w = asked()
    w.put(w.asker, P.Release(10))
    w.settle()
    assert [k.st.value for k in w.ui.record] == ["intent"]
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    w.settle()
    assert w.ui.record == [] and [r.out for r in w.replies()] == [P.ok({"answer": "yes", "by": "alice"})]
    assert w.prompt().status == "resolved" and w.violations() == []


# ---- the question says who may answer and who may observe (mayRespond, mayObserve) ------------------

def test_the_service_itself_refuses_a_responder_the_question_excludes():
    w = world("bob")
    w.ask(responders=["bob"])
    w.settle()
    iota = w.prompt().iota
    before = copy.deepcopy(w.ui.record)
    w.put(iota, P.Respond(iota=P.ref(iota)["chan"], request=7, answer="yes", principal="alice"))  # past U's check
    w.settle("UI")
    assert w.ui.record == before and w.replies() == [] and w.written(P.Resolved) == []
    [no] = w.written(P.NotAdmitted)
    assert (no.iota, no.request, no.why) == (P.ref(iota)["chan"], 7, "not_responder")  # and nothing more
    w.settle()
    w.submit(req("respond", who="bob", lane=BOBS[:-1] + "0", seq=2048, key="b", prompt=pid_of(w), answer="yes"))
    w.settle()
    assert w.by_seq(2048).out == P.ok({"answer": "yes", "by": "bob"})  # the question still open to bob


def test_a_question_is_shown_only_to_its_observers():
    from entelia_session.gateway import visible_prompt
    w = world("bob")
    w.ask(responders=["alice", "bob"], observers=["bob"])
    w.settle()
    p = w.prompt()
    assert visible_prompt(p, "bob") and not visible_prompt(p, "alice") and not visible_prompt(p, "carol")
    w.submit(req("respond", who="bob", lane=BOBS[:-1] + "0", seq=2048, key="b", prompt=pid_of(w), answer="secret"))
    w.settle()
    w.submit(req("respond", lane=CTRL, seq=1024, key="a", prompt=pid_of(w), answer="mine"))
    w.settle()
    assert w.seen(1024) == {"status": "accepted", "observation": {"status": "already_resolved"}}  # no resolution
    assert "secret" not in json.dumps(w.seen(2048, "alice"))  # the principal sees the status, not the answer
    assert w.seen(2048, "bob")["result"] == P.ok({"answer": "secret", "by": "bob"})
    assert w.violations() == []


def test_the_observers_default_to_the_responders_rule():
    from entelia_session.gateway import visible_prompt
    w = world("bob")
    w.ask(responders=["bob"])
    w.settle()
    assert visible_prompt(w.prompt(), "bob") and not visible_prompt(w.prompt(), "alice")


# ---- I-11: the checker's mutations ------------------------------------------------------------------
#
# Each starts from a run the checker passes and changes one thing the proposal forbids; the
# checker must report exactly that rule's tag. The mutated histories are copies: the programs
# never produced them.

def _run_resolved() -> World:
    w = asked("bob")
    w.submit(req("respond", who="bob", lane=BOBS[:-1] + "0", seq=2048, key="b", prompt=pid_of(w), answer="ok"))
    w.settle()
    assert w.violations() == []
    return w


def _run_withdrawn() -> World:
    w = asked()
    w.submit(req("respond", lane=CTRL, seq=1024, key="late", prompt=pid_of(w), answer="yes"))
    w.put(w.asker, P.Withdraw(key=w.ui.record[0].job.key))
    w.settle("UI")
    w.settle()
    assert w.violations() == []
    return w


def _where(w: World, pred) -> int:
    """The first history index whose snapshot satisfies ``pred``."""
    return next(i for i, s in enumerate(w.history) if pred(s))


def _u_of(s) -> dict:
    return s.states["U"][1]


def _ui_of(s) -> dict:
    return s.states["UI"][1]


def _status(s) -> str | None:
    ps = _u_of(s).get("prompts", [])
    return ps[0]["status"] if ps else None


def _mutated(w: World, change) -> list[str]:
    """What the checker reports of ``w``'s history after ``change``. Not vacuous: the checker passes
    the history as it was, and ``change`` changed it."""
    assert checks.interaction(w.history, w.records) == []
    h, rec = copy.deepcopy(w.history), copy.deepcopy(w.records)
    change(h, rec)
    assert [x.states for x in h] != [x.states for x in w.history] or rec != w.records, "the mutation changed nothing"
    return checks.interaction(h, rec)


def _edit(rec, op: str, cls, fn) -> int:
    """Every ``cls`` message the ``op`` steps of one commit's record carry becomes ``fn(m)`` (None: it
    goes); the number changed. Payloads are decoded, never searched as text."""
    n = 0
    for st in rec["steps"]:
        if st["op"] != op:
            continue
        out = Payload()
        for raw, k in Payload.from_json(st["value"]).items():
            m = cls.from_bytes(raw)
            hit = type(m) is cls
            new = fn(m) if hit else None
            n += k if hit else 0
            for _ in range(k):
                out = out + (new.payload() if hit and new is not None else Payload() if hit else Payload({raw: 1}))
        st["value"] = out.to_json()
    return n


def _edit_all(recs, op: str, cls, fn) -> None:
    assert sum(_edit(r, op, cls, fn) for r in recs), f"no {cls.__name__} to change"


def _with(m, **x):
    return type(m)(**{**{f: getattr(m, f) for f in type(m).__annotations__ if f != "omit_defaults"}, **x})


def _tags(problems: list[str]) -> set[str]:
    return {p.split("]")[0].removeprefix("[interaction/") for p in problems}


def test_i11_mirror_a_resolution_changed():
    w = _run_resolved()
    i = _where(w, lambda s: _status(s) == "resolved")

    assert _status(w.history[-1]) == "resolved" and i < len(w.history)

    def change(h, rec):  # a later commit of U's changes the resolution
        h.append(copy.deepcopy(h[-1]))
        _u_of(h[-1])["prompts"][0]["answer"] = "changed"
        rec.append({"actor": "U", "steps": []})
    assert _tags(_mutated(w, change)) == {"mirror"}


def test_i11_mirror_resolved_without_reading_the_resolution():
    w = _run_resolved()
    i = _where(w, lambda s: _status(s) == "resolved")

    def change(h, rec):
        rec[i - 1]["steps"] = [st for st in rec[i - 1]["steps"] if st["op"] != "read"]
    assert "mirror" in _tags(_mutated(w, change))


def test_i11_respond_a_second_respond_written():
    w = _run_resolved()
    i = next(n for n, r in enumerate(w.records)
             if any(st["op"] == "write" and "chan" in st["ep"] and r["actor"] == "U" for st in r["steps"]))

    def change(h, rec):
        rec[i]["steps"] += [st for st in rec[i]["steps"] if st["op"] == "write"]
    assert _tags(_mutated(w, change)) == {"respond"}


def test_i11_respond_done_with_another_answer():
    w = _run_resolved()
    i = _where(w, lambda s: _u_of(s)["requests"].get("2048", {}).get("status") == "done")

    def change(h, rec):
        for s in h[i:]:
            _u_of(s)["requests"]["2048"]["out"] = P.ok({"answer": "other", "by": "bob"})
    assert _tags(_mutated(w, change)) == {"result"}


def test_i11_withdrawn_a_response_answered_ok():
    w = _run_withdrawn()
    i = _where(w, lambda s: _status(s) == "withdrawn")

    def change(h, rec):
        for s in h[i:]:
            _u_of(s)["requests"]["1024"].update(status="done", out=P.refused("withdrawn"))
    assert _tags(_mutated(w, change)) == {"result", "withdrawn"}


def test_i11_responder_a_response_by_someone_outside_a():
    w = _run_resolved()
    i = _where(w, lambda s: "2048" in _u_of(s)["requests"])

    def change(h, rec):
        for s in h[i:]:
            _u_of(s)["requests"]["2048"]["by"] = "carol"
    assert "responder" in _tags(_mutated(w, change))


def test_i11_responder_a_widened():
    w = _run_resolved()
    i = _where(w, lambda s: _status(s) is not None)

    def change(h, rec):
        for s in h[i + 1:]:
            _u_of(s)["prompts"][0]["allowed"] = ["alice", "bob", "carol"]
    assert _tags(_mutated(w, change)) == {"responder"}


def test_i11_service_a_resolution_dropped_before_delivery():
    """I-12 as a mutation: the queued ``Resolved`` lost (here, by a release) before it is written."""
    w = resolved_not_delivered()
    w.settle()
    i = _where(w, lambda s: _ui_of(s).get("notices"))

    def change(h, rec):
        j = i
        while j < len(h) and _ui_of(h[j]).get("notices"):
            _ui_of(h[j])["notices"] = []
            j += 1
        _edit_all(rec, "write", P.Resolved, lambda m: None)
    assert "service" in _tags(_mutated(w, change))


def test_i11_admitted_resolved_without_reading_a_response():
    w = _run_resolved()
    assert "admitted" in _tags(_mutated(w, lambda h, rec: _edit_all(rec, "read", P.Respond, lambda m: None)))


def test_i11_reclaim_a_pending_prompt_dropped():
    w = asked()
    w.settle()

    def change(h, rec):
        h.append(copy.deepcopy(h[-1]))
        _u_of(h[-1])["prompts"] = []
        rec.append({"actor": "U", "steps": []})
    assert _tags(_mutated(w, change)) == {"reclaim"}


def test_i11_reclaim_a_settled_prompt_dropped_within_the_limit():
    w = _run_resolved()
    w.submit(req("release", who="bob", lane=BOBS[:-1] + "0", below=2049))
    w.settle()
    assert len(w.u.prompts) == 1 and w.violations() == []  # one settled, limit 64: kept

    def change(h, rec):
        h.append(copy.deepcopy(h[-1]))
        _u_of(h[-1])["prompts"] = []
        rec.append({"actor": "U", "steps": []})
    assert _tags(_mutated(w, change)) == {"reclaim"}


def test_i11_reclaim_a_removed_identity_recorded_again():
    runtime.configure({**runtime.config(), "session_limits": {"settled_prompts": 1}})
    w = world()
    for n in range(2):
        w.ask(f"q{n}")
        w.settle()
        w.submit(req("respond", lane=CTRL, seq=1024 + n, key=f"r{n}", prompt=prompt_id(w.u.prompts[-1].iota), answer="y"))
        w.settle()
    w.submit(req("release", lane=CTRL, below=1026))
    w.put(w.asker, P.Release(10))
    w.settle()
    assert w.violations(settled=1) == []
    gone = _ui_of(w.history[_where(w, lambda s: len(_ui_of(s)["ids"]) == 2)])["ids"][0]

    h, rec = copy.deepcopy(w.history), copy.deepcopy(w.records)  # (it passed above, at this limit)
    h.append(copy.deepcopy(h[-1]))
    assert gone not in _ui_of(h[-1])["ids"]
    _ui_of(h[-1])["ids"].append(gone)
    rec.append({"actor": "UI", "steps": []})
    assert _tags(checks.interaction(h, rec, 1)) == {"reclaim"}


# What a message is about, what a result is, and who the service admits (Formal v0.1.2).

OTHER = {"init": 77}


@pytest.mark.parametrize("cls", [P.Respond, P.Resolved])
def test_i11_message_naming_another_question(cls):
    w = _run_resolved()
    assert "message" in _tags(_mutated(w, lambda h, rec: _edit_all(rec, "write", cls, lambda m: _with(m, iota=OTHER))))


def test_i11_mirror_a_resolution_read_that_names_another_question():
    w = _run_resolved()
    got = _tags(_mutated(w, lambda h, rec: _edit_all(rec, "read", P.Resolved, lambda m: _with(m, iota=OTHER))))
    assert got == {"mirror", "result"}


def test_i11_result_a_reply_to_another_request():
    w = _run_resolved()
    got = _tags(_mutated(w, lambda h, rec: _edit_all(rec, "read", P.Resolved, lambda m: _with(m, request=7))))
    assert got == {"result"}


def _run_two_responses() -> World:
    """alice's response resolves; bob's was accepted in the same commit and never dispatched."""
    w = asked("bob")
    w.submit(req("respond", lane=CTRL, seq=1024, key="a", prompt=pid_of(w), answer="yes"),
             req("respond", who="bob", lane=BOBS[:-1] + "0", seq=2048, key="b", prompt=pid_of(w), answer="no"))
    w.settle()
    assert w.violations() == []
    return w


@pytest.mark.parametrize("own", [False, True])
def test_i11_result_an_undispatched_response_given_the_resolution(own):
    """What U did before Formal v0.1.2: bob's response done with alice's answer; and the same
    passed off as U's own answer."""
    w = _run_two_responses()
    i = _where(w, lambda s: _status(s) == "resolved")

    def change(h, rec):
        for s in h[i:]:
            _u_of(s)["requests"]["2048"].update(status="done", out=P.ok({"answer": "yes", "by": "alice"}), own=own)
    assert _tags(_mutated(w, change)) == {"result"}


def test_i11_result_an_answer_of_us_own_not_marked():
    w = world("bob")
    i = _where(w, lambda s: "0" in _u_of(s)["requests"])
    assert _u_of(w.history[i])["requests"]["0"]["own"] is True  # the delegation: U's own decision

    def change(h, rec):
        for s in h[i:]:
            del _u_of(s)["requests"]["0"]["own"]
    assert _tags(_mutated(w, change)) == {"result"}


def test_i11_result_a_refusal_u_has_no_say_in():
    w = world("bob")
    i = _where(w, lambda s: "0" in _u_of(s)["requests"])

    def change(h, rec):
        for s in h[i:]:
            _u_of(s)["requests"]["0"]["out"] = P.refused("the agent said no")
    assert _tags(_mutated(w, change)) == {"result"}


def _relayed() -> tuple[list, list]:
    """A message relayed to a conversation's Agent and answered, as U commits it (states and records
    made by hand: the world has no Agent): request 0 accepted, dispatched as call 5, done."""
    end, call = Endpoint(Init(9), "+"), {"key": 5, "req": {"op": "message", "text": "x"}, "purpose": "conv", "request": "0"}
    out = P.ok({"text": "hello"})
    base = {"principal": "alice", "requests": {}, "calls": [], "prompts": []}
    r = {"op": "message", "by": "alice", "seq": 0, "text": "x"}
    states = [base, {**base, "requests": {"0": {**r, "status": "accepted", "out": None}}},
              {**base, "requests": {"0": {**r, "status": "dispatched", "out": None}}, "calls": [{"via": P.ref(end), **call}]},
              {**base, "requests": {"0": {**r, "status": "done", "out": out}}}]
    h = []
    for x in states:
        s = checks.Snapshot({"executors": {}, "channels": {}})
        s.states, s.channels = {"U": ("std.session", copy.deepcopy(x))}, {}
        h.append(s)
    reply = P.Reply(5, call["req"], out).payload().to_json()
    records = [{"actor": "U", "steps": []}, {"actor": "U", "steps": []},
               {"actor": "U", "steps": [{"op": "read", "ep": P.ref(end), "value": reply}]}]
    return h, records


@pytest.mark.parametrize("change", ["no reply", "another call's reply", "another result", "never dispatched"])
def test_i11_result_of_another_operation(change):
    h, rec = _relayed()
    assert checks.interaction(h, rec) == []
    if change == "no reply":
        assert _edit(rec[2], "read", P.Reply, lambda m: None) == 1
    elif change == "another call's reply":
        assert _edit(rec[2], "read", P.Reply, lambda m: _with(m, key=6)) == 1
    elif change == "another result":
        h[3].states["U"][1]["requests"]["0"]["out"] = P.ok({"text": "other"})
    else:
        h[2] = copy.deepcopy(h[1])
    assert _tags(checks.interaction(h, rec)) == {"result"}


def test_i11_announced_the_result_removed_before_it_is_told():
    """What the Tool did before: a release took the ``done`` entry while its notice was queued."""
    w = resolved_not_delivered()
    w.put(w.asker, P.Release(10))
    w.put(w.asker, P.Call(90, {"op": "nope"}))
    w.settle()
    i = _where(w, lambda s: _ui_of(s).get("low"))  # the release read: from here T0 lets the entry go
    j = next(n for n, r in enumerate(w.records) if any(isinstance(m, P.Resolved) for _, m in checks.written(r)))
    iota = P.ref(w.prompt().iota)["chan"]

    def change(h, rec):
        # as if the release had been read, and the entry removed, in the commit before the telling
        steps = [st for st in rec[i - 1]["steps"] if st["op"] == "read"]
        if i > j:
            rec[j - 1]["steps"] += steps
        for s in h[j:]:
            _ui_of(s)["record"] = [e for e in _ui_of(s)["record"] if e["iota"]["chan"] != iota]
    assert "announced" in _tags(_mutated(w, change))


def test_i11_announced_and_admitted_on_programs_that_break_them(monkeypatch):
    """The same rules against running programs: a Tool that removes a released result at once, and a
    service that leaves ``mayRespond`` to ``U``."""
    class Forgets(ReadsFirst):
        def untold(self, s, k):
            return False

    w = resolved_not_delivered(Forgets)
    w.put(w.asker, P.Release(10))
    w.put(w.asker, P.Call(90, {"op": "nope"}))
    w.settle()
    assert "announced" in _tags(checks.interaction(w.history, w.records))
    w = world("bob")
    w.ask(responders=["bob"])
    w.settle()
    iota = w.prompt().iota
    with monkeypatch.context() as broken:
        broken.setattr(P, "may_respond", lambda q, u: True)
        w.put(iota, P.Respond(iota=P.ref(iota)["chan"], request=7, answer="yes", principal="alice"))
        w.settle("UI")
    assert "admitted" in _tags(checks.interaction(w.history, w.records))


# T0″ at User Interaction: ``interaction`` and ``tool-contract`` on one history, the asker ended.

def _run_ended() -> World:
    """One question answered, one withdrawn; the asker ended, its channel closed."""
    w = asked()
    w.submit(req("respond", lane=CTRL, seq=1024, key="r", prompt=pid_of(w), answer="yes"))
    w.settle()
    again = w.ask("again?")
    w.settle()  # shown first: read together, the withdrawal could take it unshown (H7), as the order of reading decides
    w.put(w.asker, P.Withdraw(key=again))
    w.settle()
    asker_ended(w)
    w.settle()
    assert w.asker not in w.own and w.violations() == []
    return w


def _both(h: list, rec: list) -> set[str]:
    """The rules either checker reports: ``<checker>/<rule>``."""
    return {p.split("]")[0].removeprefix("[") for p in checks.interaction(h, rec) + contracts(h, rec)}


def _closing(w: World) -> int:
    """The commit that closes the asker's channel."""
    return next(i for i, r in enumerate(w.records, 1) if any(
        st["op"] == "close" and checks.key(st["chan"]) == checks.key(w.asker.chan.to_json()) for st in r["steps"]))


def test_i11_ended_the_withdrawn_question_removed_with_its_channel():
    """T0: a closed end ends no responsibility for an open question."""
    w = _run_ended()
    h, rec = copy.deepcopy(w.history), copy.deepcopy(w.records)
    for s in h[_closing(w):]:
        _ui_of(s)["record"] = []
    assert _both(h, rec) == {"tool-contract/intent-removed"}


def test_i11_ended_the_result_removed_with_the_channel_still_open():
    """The end come back is no ground by itself: only the close is (``ClosedBy``)."""
    w = _run_ended()
    h, rec, i = copy.deepcopy(w.history), copy.deepcopy(w.records), _closing(w)
    for s in h[i - 1:]:  # removed by the commit before the close
        _ui_of(s)["record"] = [e for e in _ui_of(s)["record"] if e["st"] != "done"]
    rec[i - 2]["actor"] = "UI"
    assert _both(h, rec) == {"interaction/reclaim", "tool-contract/entry-removed"}


def test_i11_ended_an_entry_for_a_closed_channel():
    w = _run_ended()
    h, rec = copy.deepcopy(w.history), copy.deepcopy(w.records)
    back = next(e for s in h for e in _ui_of(s)["record"] if e["st"] == "done")
    h.append(copy.deepcopy(h[-1]))
    _ui_of(h[-1])["record"].append(back)
    rec.append({"actor": "UI", "steps": []})
    assert "tool-contract/new-entry" in _both(h, rec)


@pytest.mark.parametrize("waits", [True, False])
def test_i11_ended_a_tool_closes_only_what_it_told(waits):
    """The rule's reason, against a running program. The close comes first here, so that only its guard
    (``needs``), not the order of what is done, keeps it behind the telling. Without the guard the
    results go while ``Resolved`` is queued: U is told a result recorded nowhere."""
    class ClosesFirst(UserInteraction):
        @state(SERVE)
        def serve(self, ctx):
            self.close_returned(ctx)
            ctx.commit()
            super().serve(ctx)

        if not waits:
            HISTORY = (*UserInteraction.HISTORY, "answers", "notices")

            def needs(self, s):
                return set()

    w = resolved_not_delivered()
    w.prog["UI"] = ClosesFirst()
    asker_ended(w)
    w.settle()
    assert w.ui.record == [] and w.asker not in w.own
    got = _both(w.history, w.records)
    assert got == set() if waits else "interaction/announced" in got, got


def test_i11_announced_a_result_told_to_the_asker_that_is_not_recorded():
    w = _run_resolved()
    got = _tags(_mutated(w, lambda h, rec: _edit_all(rec, "write", P.Reply, lambda m: _with(m, out=P.ok({"answer": "x", "by": "bob"})))))
    assert got == {"announced"}


def test_i11_announced_a_prompt_that_is_not_the_question():
    w = asked()
    got = _tags(_mutated(w, lambda h, rec: _edit_all(rec, "write", P.Prompt, lambda m: _with(m, question="other?"))))
    assert got == {"announced"}


OTHERWISE = [{"kind": "approve", "about": {"tool": "t", "input": {}}}, {"conversation": "alloc.9.9.9"}]


@pytest.mark.parametrize("what", OTHERWISE, ids=["kind", "conversation"])
def test_i11_announced_a_prompt_told_as_another_kind_or_of_another_conversation(what):
    w = asked()
    assert _tags(_mutated(w, lambda h, rec: _edit_all(rec, "write", P.Prompt, lambda m: _with(m, **what)))) == {"announced"}


@pytest.mark.parametrize("what", OTHERWISE, ids=["kind", "conversation"])
def test_i11_mirror_a_question_recorded_as_another_kind_or_of_another_conversation(what):
    w = asked()
    assert _tags(_mutated(w, lambda h, rec: [p.update(what) for s in h for p in _u_of(s)["prompts"]])) == {"mirror"}

    def change(h, rec):  # recorded as read, and changed later
        h.append(copy.deepcopy(h[-1]))
        _u_of(h[-1])["prompts"][0].update(what)
        rec.append({"actor": "U", "steps": []})
    assert _tags(_mutated(w, change)) == {"mirror"}


def test_a_question_keeps_its_kind_its_fields_and_its_conversation_to_the_user_api():
    from entelia_session.gateway import Gateway
    w = world()
    approval = {"tool": "t", "binding": "tools#1", "operation": "run", "revision": "1", "input": {"a": "b"},
                "input_digest": "sha256:" + jcs.sha256({"a": "b"}), "scope": None}
    w.ask("Allow t?", kind="approve", about=approval, conversation="alloc.1.2.3")
    w.ask("Open it", kind="authorize", about={"service": "mcp", "url": "https://idp.example/c"}, conversation="alloc.1.2.4")
    w.ask("which?")
    w.settle()
    g = object.__new__(Gateway)
    g.session_state = lambda sid, principal: ({"generation": 0}, w.u)
    shown = [{k: v for k, v in p.items() if k not in ("prompt", "status")} for p in g.get_prompts("alice", "cccccccc")[1]["prompts"]]
    assert sorted(shown, key=lambda p: p["question"]) == [
        {"kind": "approve", "conversation": "alloc.1.2.3", "question": "Allow t?", **approval},
        {"kind": "authorize", "conversation": "alloc.1.2.4", "question": "Open it", "service": "mcp", "url": "https://idp.example/c"},
        {"kind": "question", "conversation": None, "question": "which?"}]
    assert w.violations() == []


def test_i11_mirror_a_question_recorded_that_was_not_read():
    w = asked()
    got = _tags(_mutated(w, lambda h, rec: _edit_all(rec, "read", P.Prompt, lambda m: None)))
    assert got == {"mirror"}


def test_i11_responder_the_questions_observers_not_recorded():
    w = world("bob")
    w.ask(observers=["bob"])
    w.settle()
    i = _where(w, lambda s: _status(s) is not None)

    def change(h, rec):
        for s in h[i:]:
            _u_of(s)["prompts"][0]["observers"] = None
    assert _tags(_mutated(w, change)) == {"responder"}


def test_i11_admitted_a_responder_the_question_excludes():
    """The service resolved for alice a question that admits only bob, however the response came."""
    w = world("bob")
    w.ask(responders=["bob"])
    w.settle()
    w.submit(req("respond", who="bob", lane=BOBS[:-1] + "0", seq=2048, key="b", prompt=pid_of(w), answer="ok"))
    w.settle()
    i = _where(w, lambda s: _ui_of(s)["record"] and _ui_of(s)["record"][0]["st"] == "done")

    def change(h, rec):
        _edit_all(rec, "read", P.Respond, lambda m: _with(m, principal="alice"))
        for s in h[i:]:
            for e in _ui_of(s)["record"]:
                e["out"]["ok"]["by"] = "alice"
    assert "admitted" in _tags(_mutated(w, change))


def test_i11_admitted_the_resolution_told_to_a_response_that_was_not():
    w = _run_resolved()
    got = _tags(_mutated(w, lambda h, rec: _edit_all(rec, "write", P.Resolved, lambda m: _with(m, request=9))))
    assert got == {"admitted"}


def test_i11_identity_not_allocated_with_its_intent():
    w = asked()

    def change(h, rec):
        [r] = [r for r in rec if any(st["op"] == "dup" for st in r["steps"]) and r["actor"] == "UI"]
        r["steps"] = [st for st in r["steps"] if st["op"] != "dup"]
    assert _tags(_mutated(w, change)) == {"identity"}


def test_i11_identity_an_intent_without_one():
    w = asked()
    i = _where(w, lambda s: _ui_of(s)["record"])

    def change(h, rec):
        for s in h[i:]:
            del _ui_of(s)["record"][0]["iota"]
    assert "identity" in _tags(_mutated(w, change))


@pytest.mark.parametrize("what", ["identity", "responder"])
def test_i11_identity_changed_while_its_entry_is_kept(what):
    w = _run_resolved()

    def change(h, rec):
        h.append(copy.deepcopy(h[-1]))
        e = _ui_of(h[-1])["record"][0]
        if what == "identity":
            e["iota"] = {"chan": OTHER, "sign": "+"}
        else:
            e["out"]["ok"]["by"] = "alice"
        rec.append({"actor": "UI", "steps": []})
    assert "identity" in _tags(_mutated(w, change))


def test_i11_ingress_a_response_released_while_its_question_is_pending():
    """I0 with this User executor's rule: an acknowledgement retires a response without a result only
    once its question is settled. The same removal after the settling passes."""
    w = _run_two_responses()
    w.submit(req("release", who="bob", lane=BOBS[:-1] + "0", below=2049))
    w.settle()
    assert "2048" not in w.u.requests and w.violations() == []
    i = _where(w, lambda s: any(ln["low"] == 2049 for ln in _u_of(s)["lanes"].values()))
    h = copy.deepcopy(w.history)
    assert _status(h[i - 1]) == "resolved"
    _u_of(h[i - 1])["prompts"][0]["status"] = "pending"
    bad = checks.ingress(h, lambda u, q: q in ALLOW.get(u, ()))
    assert any("[ingress/entry-removed]" in b and "2048" in b for b in bad)


# ---- the same rules in a deployment (gateway, Workers, journal): the fixture's teardown runs the
# whole checker, ``interaction`` included, over the deployment's retained history ----------------

ALICE, BOB = "tok-alice", "tok-bob"
TASK = {"text": "summarize /users/alice/notes/plan.md"}


def _prompts(d, token, sid) -> list[dict]:
    return d.call("GET", f"/v1/sessions/{sid}/prompts", token)[1]["prompts"]


def _until_status(d, sid, pid, status, token=ALICE):
    from deployment import until
    return until(lambda: next((p for p in _prompts(d, token, sid) if p["prompt"] == pid and p["status"] == status), None),
                 90, f"prompt {pid} {status}")


def _approval_required(doc: dict) -> None:
    doc["services"]["sessions"]["init"]["target"]["init"]["approval"] = ["sandbox__run"]


def test_i13_a_stopped_turn_leaves_the_models_question_and_closing_withdraws_it(deployment):
    """The Model's question (an ``interaction__ask`` Tool call) is pending when the user stops the turn. The call was
    sent, so it stays and would be answered later (agent.md I.8.3, ACT guard 1: only the Agent's own questions are
    withdrawn at a stop); closing the conversation withdraws it (CLOSING C6): the prompt shows ``withdrawn``, a late
    answer observes that, and the close completes (nothing waits for the user)."""
    d = deployment
    sid = d.session(ALICE)
    conv = d.open(ALICE, sid, "o1")
    assert d.post(ALICE, sid, "m1", {"op": "message", "conversation": conv, **TASK})[0] == 202
    pid = d.prompted(ALICE, sid)["prompts"][0]["prompt"]
    assert d.post(ALICE, sid, "s1", {"op": "stop", "conversation": conv})[0] == 202
    d.done(ALICE, sid, "s1")
    assert d.done(ALICE, sid, "m1")["result"]["ok"]["status"] == "stopped"
    assert [p["status"] for p in _prompts(d, ALICE, sid) if p["prompt"] == pid] == ["pending"]
    assert d.post(ALICE, sid, "c1", {"op": "close", "conversation": conv})[0] == 202
    assert "ok" in d.done(ALICE, sid, "c1")["result"]
    _until_status(d, sid, pid, "withdrawn")
    d.respond(ALICE, sid, pid, "late", "yes")
    late = d.observed(ALICE, sid, "late")
    assert late["status"] == "accepted" and late["observation"] == {"status": "withdrawn"} and "result" not in late


@pytest.mark.definition(_approval_required, {})
def test_i13_a_closed_agent_withdraws_its_approval_question(deployment):
    """The Agent's own question (the approval of ``sandbox__run``) is pending when the user closes
    the conversation: the close completes, the prompt is ``withdrawn``, nothing ran."""
    d = deployment
    sid = d.session(ALICE)
    conv = d.open(ALICE, sid, "o1")
    d.post(ALICE, sid, "m1", {"op": "message", "conversation": conv, **TASK})
    pid = d.prompted(ALICE, sid)["prompts"][0]["prompt"]
    assert d.post(ALICE, sid, "c1", {"op": "close", "conversation": conv})[0] == 202
    assert "ok" in d.done(ALICE, sid, "c1")["result"]
    _until_status(d, sid, pid, "withdrawn")
    assert not (d.dir / "sandbox.log").exists()


def test_i12_a_resolution_survives_every_worker_killed(deployment):
    """The user answers; every Worker is killed at once, whatever each was doing, and replaced:
    the prompt is resolved with that answer (never withdrawn), the task completes with it, and
    the history passes the checker (the notice kept until written: rule ``service``)."""
    d = deployment
    sid = d.session(ALICE)
    d.post(ALICE, sid, "t1", TASK)
    pid = d.prompted(ALICE, sid)["prompts"][0]["prompt"]
    d.respond(ALICE, sid, pid, "r1", "killed")
    for name in list(d.workers):
        d.kill_worker(name)
    d.start_pools(generation=2)
    assert d.done(ALICE, sid, "r1")["result"] == {"ok": {"answer": "killed", "by": "alice"}}
    assert "style: killed" in d.done(ALICE, sid, "t1")["result"]["ok"]["text"]
    assert [p["status"] for p in _prompts(d, ALICE, sid) if p["prompt"] == pid] in ([], ["resolved"])


def test_i14_a_delegates_answer_records_the_delegate(deployment):
    """Bob, a delegate with ``respond`` when the prompt was taken, answers: the gateway's result,
    the prompt and the service's record all name Bob; Alice sees the same resolution."""
    d = deployment
    sid = d.session(ALICE)
    d.post(ALICE, sid, "g1", {"op": "delegate", "to": "bob", "scope": ["respond", "reserve"]})
    d.done(ALICE, sid, "g1")
    d.post(ALICE, sid, "t1", TASK)
    pid = d.prompted(BOB, sid)["prompts"][0]["prompt"]
    d.respond(BOB, sid, pid, "b1", "from bob")
    out = {"ok": {"answer": "from bob", "by": "bob"}}
    assert d.done(BOB, sid, "b1")["result"] == out
    d.respond(ALICE, sid, pid, "a1", "from alice")
    late = d.observed(ALICE, sid, "a1")  # never dispatched: no result, the one resolution observed
    assert late["status"] == "accepted" and "result" not in late
    assert late["observation"] == {"status": "already_resolved", "resolution": out["ok"]}
    p = _until_status(d, sid, pid, "resolved")
    assert (p["answer"], p["by"]) == ("from bob", "bob")


def test_i14_a_restore_starts_a_new_history_and_the_mirror_follows_it(deployment):
    """Resolved, then restored to before the answer: the prompt is pending again in the new
    history (MirrorMonotone is a property of one retained history, not across a restore); the
    old response is never taken again; a new one resolves; the checker passes on the history."""
    d = deployment
    sid = d.session(ALICE)
    d.post(ALICE, sid, "t1", TASK)
    before = d.prompted(ALICE, sid)["journal_length"]
    pid = d.prompted(ALICE, sid)["prompts"][0]["prompt"]
    d.respond(ALICE, sid, pid, "r1", "old")
    d.done(ALICE, sid, "t1")
    d.server.admin().restore(before)
    _until_status(d, sid, pid, "pending")
    d.respond(ALICE, sid, pid, "r2", "new")
    assert d.done(ALICE, sid, "r2")["result"] == {"ok": {"answer": "new", "by": "alice"}}
    assert "style: new" in d.done(ALICE, sid, "t1")["result"]["ok"]["text"]


def test_i11_responder_outside_the_askers_restriction():
    w = world("bob")
    w.ask(responders=["bob"])
    w.settle()
    w.submit(req("respond", who="bob", lane=BOBS[:-1] + "0", seq=2048, key="b", prompt=pid_of(w), answer="ok"))
    w.settle()
    assert w.violations() == []
    i = _where(w, lambda s: _status(s) is not None)

    def change(h, rec):
        for s in h[i:]:
            _u_of(s)["prompts"][0]["responders"] = ["alice"]
    assert _tags(_mutated(w, change)) == {"responder"}


def test_i11_identity_one_identity_names_two_calls_over_the_history():
    """Uniqueness over the whole retained history: an ι that identified a call, later released,
    named again by another call."""
    w = _run_resolved()
    w.put(w.asker, P.Release(10))
    w.settle()
    assert w.ui.record == [] and w.violations() == []
    iota = next(e["iota"] for s in w.history for e in _ui_of(s)["record"])

    def change(h, rec):
        h.append(copy.deepcopy(h[-1]))
        entry = {"via": {"chan": {"init": 2}, "sign": "+"}, "key": 99, "req": {"op": "ask", "question": "?"},
                 "st": "intent", "out": None, "x": None, "iota": iota}
        _ui_of(h[-1])["record"] = [entry]
        rec.append({"actor": "UI", "steps": []})
    assert _tags(_mutated(w, change)) == {"identity"}


def test_i11_reclaim_a_done_entry_removed_because_its_iota_closed():
    """Closing ι is no ground for removing the call's entry: only its release, or its channel."""
    w = _run_resolved()
    i = _where(w, lambda s: _ui_of(s)["record"] and _ui_of(s)["record"][0]["st"] == "done")

    def change(h, rec):
        h.append(copy.deepcopy(h[-1]))
        _ui_of(h[-1])["record"] = []
        rec.append({"actor": "UI", "steps": []})
    assert i and _tags(_mutated(w, change)) == {"reclaim"}


def test_i11_reclaim_an_identity_dropped_while_its_entry_is_kept():
    w = _run_resolved()

    def change(h, rec):
        h.append(copy.deepcopy(h[-1]))
        _ui_of(h[-1])["ids"] = []
        rec.append({"actor": "UI", "steps": []})
    assert _tags(_mutated(w, change)) == {"reclaim"}
