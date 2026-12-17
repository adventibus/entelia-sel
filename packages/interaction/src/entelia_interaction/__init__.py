"""User Interaction (SEL10): questions to the session's user (SEL-03, interaction-lifecycle.md)."""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, OWN, Endpoint, handle, transition
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.base import Standard
from entelia_std.fragments import Answers, Invalid, Server, Stoppable
from entelia_std.tool import KEYED, ReturnedEnds, Tool, ToolState, answer, call_of, first


class InteractionState(ToolState):
    format: int = 2
    parent: Endpoint | None = None  # the end toward the User executor
    ids: list[Endpoint] = []  # the ι made and still open (an ι closed after its call settled goes)
    closing: str | None = None  # stopped by its User executor at the session's end: stopping, ended
    # R2: the replies to write on their ι, each to the response ``request``: the resolution
    # ``{iota, request, answer, by, st: queued}``, committed with it, so the notice is never lost, or
    # a refusal ``{iota, request, why, st}``. Ending waits for them (Stoppable's kept)
    notices: list = []


OPS = {"ask": "local"}


def unread(g: Any, e: Endpoint) -> bool:
    return bool(len(g.view.endpoints[e])) if e in g.view.endpoints else False


def asker_gone(g: Any, e: dict) -> bool:
    """The asker gave its end back (C6.5): nobody waits for the answer, or can read one."""
    return P.ep(e["via"]).dual in g.view.endpoints


def withdrawing(g: Any) -> dict | None:
    """R4, I-13: an ``intent`` whose asker withdrew it (``Withdraw``) or is gone, its ι still held here
    with nothing unread on it (a response already written is read first, and resolves it instead)."""
    return next((e for e in g.state.record if e["st"] == "intent" and (e.get("withdraw") or asker_gone(g, e))
                 and g.owns(P.ep(e["iota"])) and not unread(g, P.ep(e["iota"]))
                 and not any(n["iota"] == e["iota"] for n in g.state.notices)), None)


def closed_id(g: Any) -> Endpoint | None:
    """An ι closed (no longer held here) that no record entry names any more and no queued notice
    needs: removed from ``ids``. A call's identity lasts exactly as long as its record entry, which
    only T0 removes (its release, or the call's own channel closing); closing ι removes ι, never
    the entry."""
    if g.state.closing is not None:
        return None
    held = g.view.endpoints
    for e in g.state.ids:
        if e in held:
            continue
        ref = P.ref(e)
        if any(x.get("iota") == ref for x in g.state.record):
            continue
        if any(n["iota"] == ref for n in g.state.notices):
            continue
        return e
    return None


def asked_under(s: Any, iota: Endpoint) -> dict | None:
    """The call recorded under ι, if any."""
    return next((e for e in s.record if e.get("iota") == P.ref(iota)), None)


class UserInteraction(Standard):
    """A question to the session's user (SEL10). The intent commit allocates the request's identity
    ι: a channel made by ``dup`` across the end toward the User executor, which therefore receives
    the far end; the prompt is written on ι. A response read through ι, naming ι, by a user the
    recorded question admits (``mayRespond``) resolves the call once. Any other response changes
    nothing: one for a resolved call is told the resolution if its user is admitted; one by a user
    the question excludes is refused and told nothing more; one that names another channel, or
    comes on none of the service's ι, is counted as stray.

    **Construction** (construction-review.md F6; interaction-lifecycle.md revision 2): the Tool's
    keyed record and intake with no invocation edges (``Tool(None, …)``), and its own prompt graph:
    ``ask`` takes ``work accepted → ABSENT`` and ``record ABSENT → intent`` (ι made, the prompt
    written); ``take_response`` takes ``intent → done`` through ι, queueing the asker's answer and
    the ``Resolved`` notice for ι (R2), written by ``send_answers`` and ``send_notices``. A
    ``Withdraw`` from the asker, or its end come back, gives ι back to the User executor (R4) and
    settles the call as ``uncertain`` (T3: Formal's intent, never removed). ``ReturnedEnds`` closes
    an ended asker's channel, its told results with it. Nothing is invoked: H_NR is vacuous. A
    repeated ``ask`` is answered ``uncertain`` while open."""

    type = "std.ui"
    State = InteractionState
    uses_env = False
    keyed = KEYED
    # Stoppable: at the session's end its User executor stops it; an unanswered question is no
    # effect, so it does not hold the ending; a queued notice does (I-12)
    fragments = (Server(set(OPS)), OWN, Tool(None, OPS), ReturnedEnds(("ids", "notices")),
                 Stoppable("parent", ("notices",)), Invalid)

    def answer_bytes(self, req: dict) -> int:
        return bounds.prompt()

    @transition(moves={"work": [("accepted", ABSENT)], "record": [(ABSENT, "intent")]},
                when=lambda g: first(g, "accepted") is not None)
    def ask(self, tx: Any) -> None:
        job = first(tx, "accepted")
        tx.state.work.remove(job)
        job = {k: job[k] for k in ("via", "key", "req")}
        question = job["req"].get("question")
        only = {f: job["req"].get(f) for f in ("responders", "observers")}
        what = {"kind": job["req"].get("kind", "question"), "about": job["req"].get("about"),
                "conversation": job["req"].get("conversation")}
        if not isinstance(question, str) or not tx.owns(tx.state.parent) or not all(map(P.is_users, only.values())) \
                or not P.is_about(what["kind"], what["about"]) or not isinstance(what["conversation"], str | None):
            return Answers.reply(tx, job, P.refused("bad_request"))
        if bounds.size(job["req"]) > bounds.prompt():
            return Answers.reply(tx, job, P.refused("too_long"))
        iota = tx.dup(tx.state.parent)
        tx.send(iota, P.Prompt(question, **{f: None if us is None else sorted(set(us)) for f, us in only.items()}, **what))
        tx.state.record.append({**job, "st": "intent", "out": None, "x": None, "iota": P.ref(iota)})
        tx.state.ids.append(iota)

    @handle(P.Respond, moves={"record": [("intent", "done")]},
            when=lambda c, m: c.via in c.state.ids and P.names_channel(c.via, m) and P.is_key(m.request))
    def take_response(self, c: Any, m: P.Respond) -> None:
        """SEL10's admission (``ResponseAdmitted``): the call recorded under ι is pending and its
        question admits the responder. Then its ``intent`` becomes ``done``; its answer to the asker
        and the ``Resolved`` on ι are queued (a handler writes nothing). Otherwise only the reply to
        the response is queued: the recorded resolution, or a refusal."""
        e = asked_under(c.state, c.via)
        notice = {"iota": P.ref(c.via), "request": m.request, "st": "queued"}
        if e is None:  # its result was released: T0 let the call go
            c.state.notices.append({**notice, "why": "unknown_prompt"})
        elif not P.may_respond(e["req"], m.principal):
            c.state.notices.append({**notice, "why": "not_responder"})
        else:
            if e["st"] == "intent":
                e["st"], e["out"] = "done", P.ok({"answer": m.answer, "by": m.principal})
                Answers.queue(c, e["via"], e["key"], e["req"], e["out"])
            c.state.notices.append({**notice, **e["out"]["ok"]})

    @handle(P.Respond, when=lambda c, m: not (c.via in c.state.ids and P.names_channel(c.via, m) and P.is_key(m.request)))
    def stray_response(self, c: Any, m: P.Respond) -> None:
        """On no ι of this service, or naming another than the one it came on: refused."""
        c.state.strays += 1

    @transition(when=lambda g: bool(g.state.notices))
    def send_notices(self, tx: Any) -> None:
        """R2: each queued reply written on its ι, once. A resolution is written while its call is
        recorded (``Announced``): the Tool removes no entry a notice still names."""
        now = bounds.batch(tx.view, [bounds.size(n) for n in tx.state.notices])
        for n in tx.state.notices[:now]:
            iota = P.ep(n["iota"])
            named = {"iota": n["iota"]["chan"], "request": n["request"]}
            if tx.owns(iota):
                tx.send(iota, P.NotAdmitted(**named, why=n["why"]) if "why" in n
                        else P.Resolved(**named, answer=n["answer"], by=n["by"]))
        tx.state.notices = tx.state.notices[now:]

    @handle(P.Withdraw, when=lambda c, m: any(e["via"] == P.ref(c.via) and e["key"] == m.key for e in c.state.record))
    def take_withdraw(self, c: Any, m: P.Withdraw) -> None:
        """The asker no longer waits (its turn stopped, or it closes): marked; a settled call is
        left as it is."""
        for e in c.state.record:
            if e["via"] == P.ref(c.via) and e["key"] == m.key and e["st"] == "intent":
                e["withdraw"] = True

    @handle(P.Withdraw, when=lambda c, m: not any(e["via"] == P.ref(c.via) and e["key"] == m.key
                                                  for e in c.state.record))
    def stray_withdraw(self, c: Any, m: P.Withdraw) -> None:
        """For a call not recorded here (released, or never asked): nothing to do."""

    @transition(moves={"record": [("intent", "uncertain")]}, when=lambda g: withdrawing(g) is not None)
    def withdraw(self, tx: Any) -> None:
        """R4: ι goes back to the User executor through ι itself, which then holds both ends with
        nothing unread and withdraws the prompt; an asker still there is answered ``uncertain``
        (T3: the intent is in the view). The entry stays, and no longer holds its channel open."""
        e = withdrawing(tx)
        iota = P.ep(e["iota"])
        tx.xfer(iota, iota)
        e["st"] = "uncertain"
        if not asker_gone(tx, e):
            answer(tx, call_of(e), P.UNCERTAIN)

    @transition(when=lambda g: closed_id(g) is not None)
    def forget_id(self, tx: Any) -> None:
        tx.state.ids.remove(closed_id(tx))
