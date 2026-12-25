"""SEL13: the Agent's contract A1–A2 (``Agent.AdvanceOrStutter``, ``Agent.TaskRepliesGrounded``), from
the Lean statements (``SEL/Agent.lean``), on every ``std.agent`` executor. A3 is ``callers``'s.

**The instance read as Formal's.** The work state ``h`` is what the harness thinks with: the
transcript's events, the summary that stands for the older ones, and the turn. ``x`` is the rest;
the pending inputs committed in it are the queued messages and the outstanding calls. A step of
``𝓕_A`` adds an event only from its input (the messages the commit reads and the pending
inputs of its view), so a commit either leaves ``h`` unchanged or

- adds ``user`` events from a message queued in the view or read in this commit;
- adds the ``user`` event of a resolution (``resolves``: external-effects.md X4) from a ``resolve``
  request read and pending in the view, on the Tool's answer, read in this commit, that it may be
  made: what is committed as decided is what that request said;
- adds ``assistant`` events from the Model's answer, read in this commit, to an inference
  outstanding in the view, with the calls it names;
- adds a call's ``result``: for an ok or uncertain one, from an answer read in this commit to a call
  outstanding in the view made for that call of the transcript; a refusal may be the harness's own;
- ends the turn: with the text of the Model's answer read in this commit, or for a reason of its own;
- adds an ``answer`` event, the turn's end, with the reply to the turn's message (A2);
- replaces the oldest events by a summary: the text of an answer read in this commit to a summary
  request outstanding in the view, which names the last event replaced.

Rules: ``A1/<event kind>``, ``A1/turn``, ``A1/summary``, ``A1/changed`` (an event changed or lost
otherwise), ``A1/order``; ``A2``. What the harness makes of an input (which calls, which words) is
``𝓕_A``'s own: Formal constrains it no further."""

from __future__ import annotations

from typing import Any

from entelia import codec

from .checks import ANSWER
from .commits import Commit, Contract, end, ok, outcome

TASKS = ("message", "task")


def model_text(out: Any) -> str | None:
    """The text of a Model's answer."""
    r = ok(out)
    return r.get("text") if isinstance(r, dict) else None


def summary_text(out: Any) -> str | None:
    """The text of a Model's answer that is whole: one cut off or refused stands for nothing."""
    r = ok(out)
    return r.get("text") if isinstance(r, dict) and r.get("stop") == "end" else None


class Ends:
    """The texts a turn's end may have; ``None``: a reason of the harness's own, any."""

    def __init__(self, texts: list | None) -> None:
        self.texts = texts

    def __contains__(self, text: Any) -> bool:
        return isinstance(text, str) if self.texts is None else text in self.texts


def output(out: dict, said: list) -> str | None:
    """The output an answer states: its text; or, if it says it is cut, the whole one it is the
    beginning of. Only an output above half of an Agent's bound may be cut (programs.md §18)."""
    text, cut = out.get("text"), out.get("truncated")
    if cut is None:
        return text
    return next((t for t in said if isinstance(text, str) and t.startswith(text) and len(codec.encode(t)) > ANSWER // 2
                 and cut == {"chars": len(t), "kept": len(text)}), None)


class AgentContract(Contract):
    name = "agent"

    def step(self, c: Commit) -> None:
        if c.type != "std.agent":
            return
        if c.final is None:
            self.met["ending commit"] += 1
            return
        x0, x1 = c.view, c.final
        outstanding = {(end(k["via"]), k["key"]): k for k in x0.get("calls") or []}
        answered = [(outstanding[e, m["key"]], m["out"]) for e, m in c.reads
                    if m["p"] == "reply" and (e, m["key"]) in outstanding and outstanding[e, m["key"]]["req"] == m["req"]]
        self.transcript(c, x0, x1, answered)
        self.turn(c, x0, x1, answered)
        self.replies(c, x0, x1, answered)
        self.asks(c, x1)
        self.sent(c, x0, x1)

    # ---- A1 ---------------------------------------------------------------------------------------

    def transcript(self, c: Commit, x0: dict, x1: dict, answered: list) -> None:
        e0 = {e["seq"]: e for e in x0.get("events") or []}
        e1 = {e["seq"]: e for e in x1.get("events") or []}
        n0, n1 = x0.get("next_seq", 0), x1.get("next_seq", 0)
        if n1 < n0 or any(s >= n1 for s in e1) or sorted(s for s in e1 if s >= n0) != list(range(n0, n1)):
            self.fail("A1/order", c, f"events numbered {sorted(s for s in e1 if s >= n0)}, expected {n0}..{n1 - 1}")
        if e0 == e1 and x0.get("summary", "") == x1.get("summary", "") and x0.get("turn") == x1.get("turn"):
            self.met["stuttering"] += 1
        else:
            self.met["advancing"] += 1
        through = [k.get("through") for k, out in answered if k["purpose"] == "ctx.summarize" and summary_text(out)]
        for s, e in e0.items():
            if s not in e1:
                if not (through and s <= max(through)):
                    self.fail("A1/changed", c, f"event {s} removed by no summary answered in this commit")
                continue
            a, b = ({k: v for k, v in x.items() if k != "arch"} for x in (e, e1[s]))
            if a != b and not (e["kind"] == "result" and {**a, "content": None} == {**b, "content": None}
                               and (e["arch"], e1[s]["arch"]) == ("new", "sent")):
                self.fail("A1/changed", c, f"event {s} ({e['kind']}) changed")
        if x1.get("summary", "") != x0.get("summary", ""):
            self.met["summary"] += 1
            new = x1["summary"].split(" …(summary truncated)")[0]
            if not new or not any(k["purpose"] == "ctx.summarize" and (summary_text(out) or "").startswith(new) for k, out in answered):
                self.fail("A1/summary", c, "the summary is not an answer read in this commit to a summary request")
        calls = {k["id"]: k for e in [*e0.values(), *e1.values()] if e["kind"] == "assistant" for k in e["calls"]}
        for s in range(n0, n1):
            if s in e1:
                self.event(c, x0, e1[s], answered, calls)

    def event(self, c: Commit, x0: dict, e: dict, answered: list, calls: dict) -> None:
        kind = e["kind"]
        self.met[f"{kind} event"] += 1
        if kind == "user" and "resolves" in e:
            self.resolution(c, x0, e, answered)
        elif kind == "user":
            texts = [m["req"].get("text") for m in x0.get("inbox") or []]
            texts += [m["req"].get("text") for _, m in c.reads if m["p"] == "call" and m["req"].get("op") in TASKS]
            if e["text"] not in texts:
                self.fail("A1/user", c, f"event {e['seq']} is no message queued or read")
        elif kind == "assistant":
            said = [ok(out) for k, out in answered if k["purpose"] == "reasoning.infer" and isinstance(ok(out), dict)]
            named = [(k["name"], k["input"]) for k in e["calls"]]
            if not any((r.get("text") or "") == (e["text"] or "")
                       and [(k.get("name"), k.get("input")) for k in r.get("calls") or []] == named for r in said):
                self.fail("A1/assistant", c, f"event {e['seq']} is no Model answer read in this commit")
        elif kind == "result":
            if e["cid"] not in calls:
                self.fail("A1/result", c, f"event {e['seq']} is the result of {e['cid']}, no call of the transcript")
            if outcome(e["content"]) in ("ok", "uncertain"):
                made = {i: v["cid"] for i, v in (x0.get("invocations") or {}).items()}
                got = [out for k, out in answered if made.get(k.get("inv", k.get("sub"))) == e["cid"]]
                if not any(outcome(out) == outcome(e["content"]) for out in got):
                    self.fail("A1/result", c, f"event {e['seq']}: {outcome(e['content'])} for {e['cid']} with no such answer read in this commit")
        elif kind != "answer":
            self.fail("A1/changed", c, f"event {e['seq']} of an unknown kind {kind!r}")

    def resolution(self, c: Commit, x0: dict, e: dict, answered: list) -> None:
        assert c.final is not None  # ``step`` calls it only with a final state
        def of(x: dict, st: tuple) -> dict:
            return next((r for r in x.get("resolutions") or [] if r["call_id"] == e["resolves"] and r["st"] in st), {})
        job = of(x0, ("checking",)).get("job")
        allowed = any(k["purpose"] == "effect.check" and k.get("call_id") == e["resolves"] and (ok(out) or {}).get("allowed") is True
                      for k, out in answered)
        made = of(c.final, ("decided",)).get("resolution") or {}
        if not job or not allowed or not c.call_read(end(job["via"]), job["key"], lambda q: q == job["req"]) \
                or any(made.get(f) != job["req"].get(f) for f in ("disposition", "by", "evidence", "note")) \
                or str(made.get("by")) not in e["text"]:
            self.fail("A1/resolution", c, f"event {e['seq']} resolves {e['resolves']}, not as a request read asks and the Tool allows")

    def turn(self, c: Commit, x0: dict, x1: dict, answered: list) -> None:
        t0, t1 = x0.get("turn"), x1.get("turn")
        if t0 is not None and t1 is not None and t0["seq"] == t1["seq"]:
            if t0["end"] is not None and t1["end"] != t0["end"]:
                self.fail("A1/turn", c, "the turn's end changed")
            if t0["end"] is None and t1["end"] is not None:
                self.met["turn ended"] += 1
                if not t1["stopped"] and t1["end"] in (model_text(out) for k, out in answered if k["purpose"] == "reasoning.infer"):
                    self.met["turn ended by the Model"] += 1
                elif t1["stopped"] and not any(m["p"] == "call" and m["req"].get("op") in ("stop", "close") for _, m in c.reads):
                    self.fail("A1/turn", c, "the turn stopped with no stop or close read")
        elif t0 is not None and (t1 is None or t1["seq"] != t0["seq"]):
            new = [e for e in x1.get("events") or [] if e["seq"] >= x0.get("next_seq", 0) and e["kind"] == "answer"]
            if t0.get("refresh"):  # rediscovery between turns: no transcript
                return
            if len(new) != 1 or new[0]["text"] not in self.ends(x0, answered):
                self.fail("A1/answer", c, "the turn is gone and its end is not the transcript's answer")

    def ends(self, x0: dict, answered: list) -> Ends:
        """How the turn of the view may have ended by the end of the commit: as it had ended, or, if
        it was open, by the Model's answer read in this commit that calls nothing, or for a reason of
        the harness's own."""
        t = x0.get("turn")
        if t is None:
            return Ends([])
        if t["end"] is not None:
            return Ends([t["end"]])
        finals = [model_text(out) for k, out in answered if k["purpose"] == "reasoning.infer"
                  and isinstance(ok(out), dict) and not ok(out).get("calls")]
        return Ends([f for f in finals if f] or None)

    # ---- what a tool is sent ------------------------------------------------------------------------

    def sent(self, c: Commit, x0: dict, x1: dict) -> None:
        """An MCP tool gets the input the Model gave in the call this invocation is for, as it is."""
        made = {(end(k["via"]), k["key"]): k for k in x1.get("calls") or [] if k.get("purpose") == "tool.invoke"}
        given = {k["id"]: k["input"] for e in x1.get("events") or [] if e["kind"] == "assistant" for k in e.get("calls") or []}
        for e, m in c.writes:
            inv = (x0.get("invocations") or {}).get(made.get((e, m.get("key")), {}).get("inv"))
            if m["p"] != "call" or m["req"].get("op") != "invoke" or inv is None or inv["cid"] not in given:
                continue
            self.met["an MCP call sent"] += 1
            if m["req"].get("input") != given[inv["cid"]]:
                self.fail("sent", c, f"{m['req'].get('operation')} is sent another input than call {inv['cid']} has")

    # ---- what the user is asked -----------------------------------------------------------------------

    KINDS = {"tool.approve": ("approve", "plan"), "tool.authorize": ("authorize",)}

    def asks(self, c: Commit, x1: dict) -> None:
        """A question says what it is by its ``kind``, which the Agent's own code sets: the Model's
        question is ``question`` and carries no fields, and an approval names the tool it lets run."""
        made = {(end(k["via"]), k["key"]): k for k in x1.get("calls") or []}
        names = {k["id"]: k["name"] for e in x1.get("events") or [] if e["kind"] == "assistant" for k in e.get("calls") or []}
        for e, m in c.writes:
            if m["p"] != "call" or m["req"].get("op") != "ask":
                continue
            call, kind, about = made.get((e, m["key"]), {}), m["req"].get("kind", "question"), m["req"].get("about")
            self.met[f"asked: {kind}"] += 1
            if kind not in self.KINDS.get(call.get("purpose"), ("question",)) or (kind == "question") != (about is None):
                self.fail("asks", c, f"a question of kind {kind} asked for {call.get('purpose')}")
            cid = (x1.get("invocations") or {}).get(call.get("inv"), {}).get("cid")
            if kind == "approve" and cid in names and about.get("tool") != names[cid]:
                self.fail("asks", c, f"approval of {about.get('tool')} asked for a call of {names[cid]}")

    # ---- A2 ---------------------------------------------------------------------------------------

    def replies(self, c: Commit, x0: dict, x1: dict, answered: list) -> None:
        active = {(end(m["via"]), m["key"]): m["req"] for m in x0.get("inbox") or [] if m["st"] == "active"}
        for e, m in c.writes:
            if m["p"] != "reply" or m["req"].get("op") not in TASKS or outcome(m["out"]) != "ok":
                continue
            self.met["task answered"] += 1
            turn = x0.get("turn")
            said = [ev["text"] for ev in x1.get("events") or [] if ev["seq"] >= x0.get("next_seq", 0) and ev["kind"] == "answer"]
            text = output(ok(m["out"]), said)
            if active.get((e, m["key"])) != m["req"]:
                self.fail("A2", c, f"reply({m['key']}) through {e}, not to the message of the turn")
            elif x1.get("turn") == turn or said != [text] or text not in self.ends(x0, answered):
                self.fail("A2", c, f"reply({m['key']}) through {e} is not the output of the turn this commit ends")
