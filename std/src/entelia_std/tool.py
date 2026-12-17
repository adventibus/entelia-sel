"""The Tool record (SEL4, T0–T3) and its invocation rules (docs/spec/programs.md §6).

A ``ToolService`` keeps one record entry per call ``(c̄, κ)``: ``intent(q)``, then ``done(q, out)``.
A Tool has **one** effect class, ``EFFECT`` (SEL4 ``Tool.effectClass``): a service whose
operations differ takes the most demanding, and every invocation runs under it. ``configured``:
the class is the executor's ``effect`` field, an initialization parameter that no rule changes (a
Tool fronting several external services, e.g. MCP servers, whose classes differ: each executor
fronts one, with its class). ``OPS`` names each
operation either ``invoke`` (an invocation of its external function ``F_T``) or ``local`` (a change
of the service's own state that invokes nothing: narrowing, binding, asking a person; the subclass
serves those).

- ``read`` / ``idempotent``: invoked in the commit that reads the call, recorded ``done`` with the
  reply in that commit (a recomputed commit may invoke again: harmless for these classes);
- ``deduplicated``: invoked in the reading commit with the call's ``call_id`` as its idempotency key
  (``effects.current_call_id()``); that the external service honours it, and for how long
  (``dedup_ttl_ms``), is its hypothesis ``H_F_T``, not checked here;
- every class but ``read``: before it is invoked, the call is reserved in the pool's effect ledger
  (``effects``; docs/spec/proposals/external-effects.md), which no restore takes back. A call
  reserved before is invoked again only as its class allows (C-f);
- an operation named in ``READS`` changes nothing outside, though the Tool's class is another one (a
  Workspace's ``read``). It is invoked and recorded as its class says, and **not** in the ledger:
  there is no effect a restore could leave behind. The class stays one per Tool: SEL4, "A service whose
  operations differ in class takes the most demanding one … per-request classes are not required". An
  invocation without an external effect meets the hypothesis of every class; the ledger is no part
  of SEL4. Not for a ``nonrepeatable`` Tool, whose every result needs an intent (T2);
- ``nonrepeatable``: the intent is recorded by a transition (never at intake, which shares the
  transition's commit), with the identity ``x`` of the right it is committed under. H_NR, on this
  Worker:
  1. the invocation happens only in a later commit's computation under the same ``x`` — the
     activation whose commit introduced the intent (rights are never shared by two activations);
  2. at most once: ``runtime.once`` marks the invocation started before it runs, and a
     recomputation finds the mark, with the result, or with the failure;
  3. never once the activation has ended (``runtime.activation_live``): the computation stops;
  4. an intent found under another right is answered ``uncertain`` and stays so (T3), and so is
     an invocation that failed, or whose own answer is ``uncertain``: the effect may or may not have
     happened, and is never repeated.

  A ``local`` operation of such a Tool is introduced the same way (T2: one class per Tool), with no
  invocation: ``intend_local``, then ``complete_local`` in a later commit, by the program's rules.

A repeated call with the same key gets the recorded answer (or ``uncertain`` while an intent of an
earlier right is open); a different request under a used key is refused ``conflict``.

**Construction** (construction-review.md §4.1, R4). ``Tool(effect, ops)`` is the fragment every
Tool lists; there is no Tool superclass. It has one observation intake and two keyed machines:

- ``work[(end, key)]``, the calls read: ``ABSENT → ready`` (an ``invoke`` operation) or
  ``ABSENT → accepted`` (a ``local`` one, or an ``invoke`` one the program prepares first:
  ``prepare``); a second call with the same end and key stays unread while the first is in
  ``work``; ``repeat`` answers a call already recorded (``→ ABSENT``);
- ``record[(end, key)].st`` (T0–T3), with the edges of the effect class: ``read``,
  ``idempotent``, ``deduplicated``: ``invoke`` takes ``work ready → ABSENT`` and ``record ABSENT
  → done`` in one commit; ``nonrepeatable``: ``intend`` takes ``ready → ABSENT`` and ``ABSENT →
  intent``, and ``invoke_intent`` ``intent → done | uncertain`` in a later commit (H_NR).
  ``effect=None``: no invocation edges; the program declares its own (the Interaction service).

The program's own rules serve its ``accepted`` calls (``local`` operations: scopes, bindings,
prompts) and declare their edges. ``ToolService`` is a shorthand, not a shared graph: a subclass
setting ``EFFECT``, ``OPS`` (and ``PREPARE``) gets ``fragments = (Server(OPS), OWN, Tool(EFFECT,
OPS, PREPARE), Invalid)`` and the two keyed machines, declared for it; third-party Tools use it.
"""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, OWN, Endpoint, Fragment, Keyed, handle, transition

from . import bounds, effects, runtime
from . import protocol as P
from .base import Standard, StdState, job_id
from .fragments import Forgets, Invalid, Server, returned_channel


class ToolState(StdState):
    omit_defaults = (*StdState.omit_defaults, "record", "low", "ledger_id", "ledger_seq")  # the Tool's, never parameters
    record: list[dict] = []  # {via, key, req, st: intent|done|uncertain, out, x, n, call_id, …}
    low: list[list] = []  # [end, b]: keys below b released by the caller through end (SEL4 T0′); gone with its channel (T0″)
    ledger_id: str = ""  # the effect ledger this executor is bound to, from its first external effect on (X2)
    ledger_seq: int = 0  # the highest reservation it has committed: a ledger that ends below it is a stale copy

    def served(self) -> list[dict]:
        """Also those whose intent is recorded: a non-repeatable operation's, a question's."""
        return [*self.work, *(e for e in self.record if e["st"] == "intent")]


def entry(job: dict, st: str, out: Any, x: int | None = None) -> dict:
    return {"via": job["via"], "key": job["key"], "req": job["req"], "st": st, "out": out, "x": x}


CONFIGURED = "configured"  # the class is the executor's own ``effect`` field, fixed at initialization
CLASSES = ("read", "idempotent", "deduplicated", "nonrepeatable")  # least to most demanding
KEYED = (Keyed("work", status="status", key=job_id), Keyed("record", status="st", key=job_id))


def low_of(s: Any, via: Any) -> int:
    """The release bound of the caller's end ``via``: 0 until it releases."""
    return next((b for v, b in s.low if v == via), 0)


def released(s: Any, via: Any, key: Any) -> bool:
    return isinstance(key, int) and not isinstance(key, bool) and key < low_of(s, via)


def recorded(s: Any, job: dict) -> dict | None:
    """The record entry of ``job``'s call ``(via, key)``, if any."""
    return next((e for e in s.record if e["via"] == job["via"] and e["key"] == job["key"]), None)


def untold(s: Any, e: dict) -> bool:
    """A message telling ``e``'s result is still queued: its reply, or a notice on its ``iota``
    (User Interaction). It is written only while the result is recorded (``Announced``), so ``e``
    stays until then. T0 says what may be removed, not when."""
    return any(a["via"] == e["via"] and a["key"] == e["key"] for a in s.answers) \
        or e.get("iota") is not None and any(n["iota"] == e["iota"] for n in getattr(s, "notices", ()))


def removable(s: Any, e: dict) -> bool:
    """T0′: ``done``, its key released, and told."""
    return e["st"] == "done" and released(s, e["via"], e["key"]) and not untold(s, e)


def call_of(e: dict) -> dict:
    return {"via": e["via"], "key": e["key"], "req": e["req"]}


def first(g: Any, status: str, ops: Any = None, again: bool = False) -> dict | None:
    """The oldest call in ``work`` with ``status`` (of one of ``ops``), recorded before or not."""
    return next((j for j in g.state.work if j["status"] == status and (ops is None or j["req"]["op"] in ops)
                 and (recorded(g.state, j) is not None) == again), None)


def recorded_call(g: Any) -> dict | None:
    """A call in ``work`` that the record has already."""
    return first(g, "ready", again=True) or first(g, "accepted", again=True) or first(g, "effect", again=True)


def done(tx: Any, job: dict, out: dict, **more: Any) -> None:
    """Records ``job`` done with ``out`` (and ``more`` fields) and answers it, in one commit."""
    tx.state.record.append({**entry(job, "done", out), **more})
    answer(tx, job, out)


def answer(tx: Any, job: dict, out: dict) -> None:
    via = P.ep(job["via"])
    if tx.owns(via):
        tx.send(via, P.Reply(job["key"], job["req"], out))


def issue_end(tx: Any, job: dict, table: list, value: list) -> None:
    """A new end made by the service across the reading end (``dup``: the requester gets the far
    end), recorded in ``table`` as ``[end, *value]`` before any message can arrive on it, and the
    keyed reply naming it, in one commit."""
    f = tx.dup(P.ep(job["via"]))
    table.append([P.ref(f), *value])
    done(tx, job, P.ok({"ep": P.ref(f.dual)}))


EFFECT_OPS = P.EFFECT_OPS


def bind(s: Any, ledger_id: str, seq: int = 0) -> None:
    s.ledger_id, s.ledger_seq = ledger_id, max(s.ledger_seq, seq)


def intend_local(tx: Any, job: dict) -> None:
    """The intent of a ``local`` operation of a non-repeatable Tool (T2: such a Tool's result is
    introduced only from an intent of the commit's view). Nothing is invoked, so it holds no right:
    the program's own rule completes it in a later commit (``complete_local``)."""
    tx.state.work.remove(job)
    tx.state.record.append(entry(job, "intent", None))


def local_intent(g: Any, op: str) -> dict | None:
    """The oldest open intent of the ``local`` operation ``op``."""
    return next((e for e in g.state.record if e["st"] == "intent" and e["req"]["op"] == op), None)


def complete_local(tx: Any, e: dict, out: dict) -> None:
    e["st"], e["out"] = "done", out
    answer(tx, call_of(e), out)


def ReturnedEnds(kept: tuple[str, ...] = ()) -> type:  # noqa: N802 — made per program
    """``Returned`` for a Tool (SEL4 T0″): a returned channel is closed and, in that commit, the
    record gives up what only that channel could ask for: its ``done`` entries and its release
    bound. No message can arrive through a closed end and its name is never reused, so nothing
    can repeat those calls. It waits until those results are told (``untold``), as a release does. An
    ``uncertain`` entry stays (T0: a closed end ends no responsibility for an invocation whose effect is
    unknown), and a channel with an open intent is not closed."""
    fields = ("record", *kept)

    def closable(g: Any) -> Endpoint | None:
        e = returned_channel(g, fields)
        if e is None or any(r["st"] == "done" and P.ep(r["via"]) in (e, e.dual) and untold(g.state, r) for r in g.state.record):
            return None  # what is queued is written by the next transition (``Answers``, the notices)
        return e

    class ReturnedEnds(Fragment):
        writes = ("record", "low")

        @transition(moves={"record": [("done", ABSENT)]}, when=lambda g: closable(g) is not None)
        def close_returned(self, tx: Any) -> None:
            e = closable(tx)
            s, pair = tx.state, (P.ref(e), P.ref(e.dual))
            tx.close(e)
            s.record = [r for r in s.record if not (r["st"] == "done" and r["via"] in pair)]
            s.low = [b for b in s.low if b[0] not in pair]

    return ReturnedEnds



def Tool(effect: str | None, ops: dict[str, str], prepare: tuple[str, ...] = (), reads: tuple[str, ...] = ()) -> type:  # noqa: N802
    """The Tool fragment for a program of effect class ``effect`` whose operations are ``ops``
    (op → ``invoke`` | ``local``). The program implements ``invoke(state, call)`` → ``out`` for
    its ``invoke`` operations."""
    if effect not in (*CLASSES, CONFIGURED, None) or not set(ops.values()) <= {"invoke", "local"}:
        raise TypeError(f"Tool: EFFECT one of {CLASSES}, {CONFIGURED!r} (or None); OPS values invoke or local")
    if reads and (effect in ("nonrepeatable", CONFIGURED, None) or not all(ops.get(op) == "invoke" for op in reads)):
        raise TypeError("Tool: READS names ``invoke`` operations of a Tool that is never nonrepeatable")
    known = dict(ops)

    def class_of(g: Any) -> str | None:
        """The executor's class: the program's, or, ``configured``, its ``effect`` field."""
        return g.state.effect if effect == CONFIGURED else effect

    def open_intent(g: Any) -> dict | None:
        """The oldest intent of an invocation (a ``local`` operation's is its program's)."""
        return next((e for e in g.state.record if e["st"] == "intent" and known.get(e["req"]["op"]) == "invoke"), None)

    def servable(g: Any) -> dict:
        """The oldest call to invoke. Only while the ledger cannot be used do the ``READS``, which do not
        need it, pass the calls that wait for it."""
        oldest, free = first(g, "ready"), first(g, "ready", reads)
        if free is not None and free is not oldest:
            try:
                effects.ledger().usable(g.state.ledger_id, g.state.ledger_seq)
            except effects.Unusable:
                return free
        return oldest

    invoking = effect is not None and effect != "nonrepeatable"  # invoke_now may apply
    nonrepeatable = effect in ("nonrepeatable", CONFIGURED)  # intend may apply
    intents = effect in ("deduplicated", "nonrepeatable", CONFIGURED)  # a record entry may be an intent
    reserves = effect not in ("read", None)  # its effects may be in the ledger

    class Tool(Fragment):
        writes = ("work", "record", "low", "answers", "ledger_id", "ledger_seq")

        @handle(P.Call, when=lambda c, m: P.is_call(m) and released(c.state, P.ref(c.via), m.key))
        def released_call(self, c: Any, m: P.Call) -> None:
            """T0′: a key the caller released is never executed nor recorded."""
            c.state.answers.append({"via": P.ref(c.via), "key": m.key, "req": m.req, "out": P.refused("released")})

        @handle(P.Release, moves={"record": [("done", ABSENT)]},
                when=lambda c, m: P.is_release(m) and not any(
                    j["via"] == P.ref(c.via) and released(c.state, j["via"], j["key"]) or
                    j["via"] == P.ref(c.via) and isinstance(j["key"], int) and j["key"] < m.below
                    for j in c.state.work))
        def take_release(self, c: Any, m: P.Release) -> None:
            """T0′: ``low`` rises to ``max(low, b)`` for this end only, and the ``done`` entries
            below it go, each once nothing that tells it is queued (``drop_released``). An ``intent`` or ``uncertain`` entry stays (T0: a release ends no
            responsibility for an unsettled invocation); a call with its key is answered
            ``released`` and starts nothing. Read only once no call of this end below ``b`` is
            still being served."""
            s, via = c.state, P.ref(c.via)
            b = max(low_of(s, via), m.below)
            s.low = [[v, x] for v, x in s.low if v != via] + [[via, b]]
            s.record = [e for e in s.record if not (e["via"] == via and removable(s, e))]

        @transition(moves={"record": [("done", ABSENT)]}, when=lambda g: any(removable(g.state, e) for e in g.state.record))
        def drop_released(self, tx: Any) -> None:
            """The results released before they could go: told only after the release was read, or
            recorded after it."""
            tx.state.record = [e for e in tx.state.record if not removable(tx.state, e)]

        @handle(P.Call, moves={"work": [(ABSENT, "ready"), (ABSENT, "accepted")]},
                when=lambda c, m: P.is_call(m) and m.req["op"] in known and not released(c.state, P.ref(c.via), m.key)
                and all(job_id(j) != job_id({"via": P.ref(c.via), "key": m.key}) for j in c.state.work))
        def take_call(self, c: Any, m: P.Call) -> None:
            op = m.req["op"]
            status = "ready" if known[op] == "invoke" and op not in prepare else "accepted"
            c.state.work.append({"via": P.ref(c.via), "key": m.key, "req": m.req, "status": status})

        @transition(moves={"work": [(st, ABSENT) for st in ("ready", "accepted", *(("effect",) if reserves else ()))]},
                    when=lambda g: recorded_call(g) is not None)
        def repeat(self, tx: Any) -> None:
            """A call recorded before: its answer (``uncertain`` while open), ``conflict`` for
            another request under the same key. A number written otherwise is another request here: a
            caller sends what it recorded (programs.md §5.1). Neither is invoked."""
            job = recorded_call(tx)
            tx.state.work.remove(job)
            e = recorded(tx.state, job)
            if e["req"] != job["req"]:
                answer(tx, job, P.refused("conflict"))
            else:
                answer(tx, job, e["out"] if e["st"] == "done" else P.uncertain(e.get("call_id")))

        if reserves:
            @handle(P.Call, moves={"work": [(ABSENT, "effect")]},
                    when=lambda c, m: P.is_call(m) and m.req["op"] in EFFECT_OPS
                    and not released(c.state, P.ref(c.via), m.key)
                    and all(job_id(j) != job_id({"via": P.ref(c.via), "key": m.key}) for j in c.state.work))
            def take_effect_call(self, c: Any, m: P.Call) -> None:
                c.state.work.append({"via": P.ref(c.via), "key": m.key, "req": m.req, "status": "effect"})

        # About an effect, not one: the ledger is asked or told, and nothing outside is changed. While
        # the ledger cannot be used the call is not answered, so the caller's outbox is not
        # acknowledged (C-c). T2 holds for these too: a non-repeatable Tool's results come only from an
        # intent of the commit's view, so its calls go through one, with no right (``intend_local``).
        if reserves and invoking:
            @transition(moves={"work": [("effect", ABSENT)], "record": [(ABSENT, "done")]},
                        when=lambda g: class_of(g) != "nonrepeatable" and first(g, "effect") is not None)
            def serve_effect_call(self, tx: Any) -> None:
                job = first(tx, "effect")
                with effects.reported():
                    out = effects.serve(self, tx.state, call_of(job))
                tx.state.work.remove(job)
                done(tx, call_of(job), out)

        if nonrepeatable:
            @transition(moves={"work": [("effect", ABSENT)], "record": [(ABSENT, "intent")]},
                        when=lambda g: class_of(g) == "nonrepeatable" and first(g, "effect") is not None)
            def intend_effect_call(self, tx: Any) -> None:
                intend_local(tx, first(tx, "effect"))

            @transition(moves={"record": [("intent", "done")]},
                        when=lambda g: any(local_intent(g, op) is not None for op in EFFECT_OPS))
            def complete_effect_call(self, tx: Any) -> None:
                e = next(e for op in EFFECT_OPS if (e := local_intent(tx, op)) is not None)
                with effects.reported():
                    out = effects.serve(self, tx.state, call_of(e))
                complete_local(tx, e, out)

        if invoking:
            @transition(moves={"work": [("ready", ABSENT)],
                               "record": [(ABSENT, "done"), *([(ABSENT, "intent")] if intents else [])]},
                        when=lambda g: class_of(g) != "nonrepeatable" and first(g, "ready") is not None)
            def invoke_now(self, tx: Any) -> None:
                """Invoked in the commit that reads it (a recomputation may invoke again: harmless
                for this class), recorded done and answered. A ``deduplicated`` call reserved before
                and past its ``dedup_ttl_ms`` is not sent again: it becomes an intent of no right,
                which the next commit answers ``uncertain`` (T3)."""
                job = servable(tx)
                pure = class_of(tx) == "read" or job["req"]["op"] in reads
                getattr(self, "reachable", lambda s, j: None)(tx.state, job)
                tx.state.work.remove(job)
                key, call, commit = [type(self).__name__, job["via"], job["key"]], None, list(runtime.current_commit())
                try:
                    if pure:
                        out = self.invoke(tx.state, job)
                    else:
                        with effects.reported():
                            call = effects.Call(self, tx.state, job, class_of(tx), commit)
                            bind(tx.state, call.ledger_id)
                            bind(tx.state, call.ledger_id, call.reserve())
                        out = call.run(lambda: self.invoke(tx.state, job), commit)
                except effects.NeverAgain:
                    tx.state.record.append({**entry(call_of(job), "intent", None), "call_id": call.call_id})
                    return
                except runtime.NotHere:
                    raise  # no answer: another Worker serves it
                except Exception as e:  # noqa: BLE001 — told apart below
                    if runtime.transient(e):
                        runtime.wait_transient(key, e)
                        raise  # no answer: tried again after the backoff, never counted
                    if runtime.failed_again(key, e):
                        raise  # a defect, perhaps: tried again a bounded number of times
                    out = P.refused("program_error")
                    if call is not None:
                        call.told("done", commit)
                runtime.succeeded(key)
                out = bounds.fit(out, self.answer_bytes(job["req"]), ran=not pure)
                done(tx, call_of(job), out, **({"call_id": call.call_id} if call is not None else {}))

        if nonrepeatable:
            @transition(moves={"work": [("ready", ABSENT)], "record": [(ABSENT, "intent")]},
                        when=lambda g: class_of(g) == "nonrepeatable" and first(g, "ready") is not None)
            def intend(self, tx: Any) -> None:
                """The intent, with the right it is committed under (never at intake). Recorded only
                while the activation could still invoke it (``runtime.activation_live``): otherwise
                the computation stops before the intent, and the call waits for the next right
                instead of becoming ``uncertain`` with nothing started."""
                runtime.activation_live()
                job = first(tx, "ready")
                getattr(self, "reachable", lambda s, j: None)(tx.state, job)  # unresolvable: no intent, no answer
                x, n = runtime.current_commit()
                with effects.reported():  # not usable, or fenced: no intent, no answer
                    call = effects.Call(self, tx.state, job, "nonrepeatable", [x, n])
                    call.unfenced()
                    bind(tx.state, call.ledger_id)
                tx.state.work.remove(job)
                extra = {k: v for k, v in job.items() if k not in ("via", "key", "req", "status")}
                tx.state.record.append({**entry(job, "intent", None, x), "n": n, "call_id": call.call_id, **extra})

        if intents:
            @transition(moves={"record": [("intent", "done"), ("intent", "uncertain")]},
                        when=lambda g: open_intent(g) is not None)
            def invoke_intent(self, tx: Any) -> None:
                """The oldest open intent: reserved in the ledger, then invoked, under the right that
                recorded it; else ``uncertain``. A ledger that cannot be used leaves it open."""
                e = open_intent(tx)
                job, key = call_of(e), [e["via"], e["key"]]
                right, n = now = list(runtime.current_commit())
                mine = right is not None and e["x"] == right  # H_NR 4: else not the introducing activation
                with effects.reported():
                    call = effects.Call(self, tx.state, e, class_of(tx), [e["x"], e.get("n")],
                                        runtime.committed_generation(right, e.get("n")) if mine else None)
                    e["call_id"] = call.call_id
                    bind(tx.state, call.ledger_id)
                    started = mine and runtime.started(right, key)
                    if mine and not started:
                        runtime.activation_live()  # H_NR 3: no invocation once the activation has ended
                        try:
                            bind(tx.state, call.ledger_id, call.reserve())
                            started = True
                        except effects.NeverAgain:  # reserved in a history a restore removed (D2)
                            pass
                    if not started:
                        call.unsettled(now)
                if started:
                    try:
                        out = runtime.once(right, key, lambda: call.run(lambda: self.invoke(tx.state, dict(e)), now))
                    except runtime.InvocationFailed:  # it started: its effect is unknown, never repeated
                        out = None
                    if out is not None and P.outcome(out) != "uncertain":
                        call.told("done", now)
                        out = bounds.fit(out, self.answer_bytes(e["req"]), ran=True)
                        e["st"], e["out"] = "done", out
                        return answer(tx, job, out)
                    call.told("uncertain", now)
                e["st"] = "uncertain"
                answer(tx, job, P.uncertain(call.call_id))

    Tool.reserves = reserves
    Tool.effect, Tool.ops = effect, known
    return Tool


class ToolService(Standard):
    """A Tool declared by ``EFFECT`` (its class), ``OPS`` (op → ``invoke`` | ``local``) and
    ``PREPARE`` (``invoke`` operations its own rules prepare before the invocation edges); it
    implements ``invoke(state, call)`` → ``out`` and serves its ``accepted`` calls with its own
    rules."""

    State = ToolState
    EFFECT: str = "nonrepeatable"  # a Tool that does not say is taken as the most demanding
    OPS: dict[str, str] = {}
    PREPARE: tuple[str, ...] = ()
    READS: tuple[str, ...] = ()  # ``invoke`` operations that change nothing outside: not in the ledger
    KEPT: tuple[str, ...] = ()  # further lists whose entries may name a closed caller's end (kept as they are)
    BINDINGS: tuple[str, ...] = ()  # lists of [end, …] bindings, forgotten once their channel is closed
    uses_env = False

    # What the Tool declares about its external effects (external-effects.md X1, C-a, C-g): a value, or
    # a method of the state. None: the backend guarantees nothing, and nothing is then assumed.
    client_wait_ms: Any = None  # how long this Worker waits for an answer: never evidence of anything
    effect_deadline_ms: Any = None  # after it the BACKEND guarantees that the operation cannot complete any more
    dedup_ttl_ms: Any = None  # how long the BACKEND recognizes an idempotency key (``deduplicated``)
    retain_results: Any = True  # False: the ledger keeps digests of results, never bodies
    # ``reconcile(state, call_id, row)`` → happened | not_happened | unknown: an authoritative check by
    # the service itself, where it has one
    reconcile: Any = None
    # ``gone(state, row)`` → whether everything the invocation ran on this host is proven ended
    # (by identity), for effects of local processes; None: it cannot be told
    gone: Any = None

    def target(self, s: Any, job: dict) -> Any:
        """The identity of what the call acts on (X1): never a secret."""
        return {"tool": self.type}

    def identified(self, req: dict) -> dict:
        """The request as the call's identity has it (X1). A credential reference is left out: the same
        call sent again with a renewed one is the same call; whose it is, ``target`` says."""
        return req

    def shown(self, req: dict) -> Any:
        """What the ledger keeps of a request for the operator to read (its digest is always kept)."""
        return self.identified(req)

    def __init_subclass__(cls, **kw: Any) -> None:
        if "fragments" not in cls.__dict__:
            tool = Tool(cls.EFFECT, cls.OPS, cls.PREPARE, cls.READS)
            cls.fragments = (Server({*cls.OPS, *(EFFECT_OPS if tool.reserves else ())}), OWN, tool,
                             ReturnedEnds(cls.KEPT),
                             *((Forgets(cls.BINDINGS),) if cls.BINDINGS else ()), Invalid)
        if "keyed" not in cls.__dict__:
            cls.keyed = KEYED
        super().__init_subclass__(**kw)

    recorded = staticmethod(recorded)
    done = staticmethod(done)
    answer = staticmethod(answer)
    issue_end = staticmethod(issue_end)

    def invoke(self, s: Any, job: dict) -> dict:
        raise NotImplementedError

    def reachable(self, s: Any, job: dict) -> None:
        """Raises if this Worker cannot reach the backend ``job`` needs (an unresolvable target),
        **before** anything is recorded: the computation stops, the call is neither answered nor
        recorded, and the activation is released (no fallback). Called before an intent and before
        an immediate invocation."""
