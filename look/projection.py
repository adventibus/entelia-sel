"""The new states as SEL's contract checkers read them: which committed fact is which of Formal's. The
checkers themselves (``entelia_conformance``, written from the Lean statements) are unchanged."""
import json

from entelia import codec
from entelia.wire import Payload
from entelia_conformance import checks
from entelia_conformance.contracts import checked
from entelia_std import protocol as P

PURPOSE = {"model": "reasoning.infer", "tool": "tool.invoke", "approval": "tool.approve", "child": "dlg", "told": "dlg.ack", "check": "effect.check", "record": "effect.record", "resolver": "effect.resolver", "rest": "dlg.rest",
           "setup": "boot", "forward": "forward"}


def old_job(j):
    return {"via": P.ref(j.via), "key": j.key, "req": j.req}


def job_id(j):
    return json.dumps([P.ref(j.via), j.key], sort_keys=True)


def calls(s, **tags):
    return [{"via": P.ref(c.to), "key": k, "req": c.req, "purpose": PURPOSE[c.purpose], **tags.get(c.purpose, lambda k, c: {})(k, c)}
            for k, c in s.calls.items()]


def registry(s):
    refs = lambda xs: [P.ref(e) for e in xs]  # noqa: E731
    return {"D": [[n, P.ref(e.end), "dup"] for n, e in s.table.items()], "desc": {n: e.desc for n, e in s.table.items() if e.desc is not None},
            "admins": refs(s.admins), "members": refs(s.members), "mig": refs(s.migration), "env": {"endpoint": P.ref(s.env)} if s.env else None,
            "offers": [[o.mu, P.ref(o.member), P.ref(o.to), job_id(o.job)] for o in s.offers],
            "consents": [[c.mu, P.ref(c.member), P.ref(c.to), "sent" if c.sent else "due"] for c in s.consents],
            "work": [old_job(j) for j in [*s.now, *s.later, *s.forwards.values()]],
            "answers": [{**old_job(a.job), "out": a.out} for a in s.answers],
            "calls": calls(s, forward=lambda k, c: {"job": job_id(s.forwards[k])})}


def tool(s, effect):
    return {"effect": effect, "record": [{**old_job(k.job), "st": k.st.value, "out": k.out} for k in s.record],
            "low": [[P.ref(e), b] for e, b in s.low.items()], "calls": calls(s), "work": [old_job(j) for j in s.work]}


def agent(s):
    turn = s.turn and {"seq": s.turn.seq, "end": s.turn.end, "stopped": s.turn.stopped, "msg": job_id(s.turn.job)}
    inv = lambda k, c: {"inv": c.about}  # noqa: E731
    cid = lambda k, c: {"call_id": c.about}  # noqa: E731
    return {"events": [{"arch": "none", **e} for e in s.events], "next_seq": s.next_event, "turn": turn, "inbox": [{**old_job(j), "st": "queued"} for j in s.inbox] + ([{**old_job(s.turn.job), "st": "active"}] if s.turn else []),
            "invocations": {i: {"cid": w.cid} for i, w in s.work.items()}, "env": {"endpoint": P.ref(s.env)} if s.env else None,
            "calls": calls(s, tool=inv, approval=inv, child=inv, check=cid, record=cid),
            "resolutions": [{"call_id": u.call_id, "st": "decided" if u.decision else "checking", "service": u.service,
                             **({"resolution": u.decision} if u.decision else {}), **({"job": old_job(u.asked)} if u.asked else {})}
                            for u in s.uncertain if u.decision or u.asked], "closing": s.phase.value if s.phase.value in ("closing", "ended") else None}


def project(programs):
    """``programs``: type -> class of the new ones. Others are read as they are."""
    def state_of(data):
        found = codec.decode_typed(Payload.from_json(data))
        if found is None or found[0] not in programs:
            return P.state_of(data)
        cls = programs[found[0]]
        if not hasattr(cls, "OPS"):         # the user a test plays: no program of SEL's
            return P.state_of(data)
        s = cls.State.from_value(found[1])
        shown = registry(s) if hasattr(s, "table") else agent(s) if hasattr(s, "children") else tool(s, cls.effect)
        if hasattr(s, "table"):
            shown["unserved"] = len(s.now) + len(s.upstream)
        return found[0], shown
    return state_of


def violations(history, records, programs, met=None):
    """Every contract on the retained history, and what no committed state may show."""
    old, checks.state_of = checks.state_of, project(programs)
    try:
        h = [x if isinstance(x, checks.Snapshot) else checks.Snapshot(x) for x in history]
        bad, seen = checked(h, records, lambda p, a: False)
        bad += checks.member_records(h) + checks.acyclic(h)
    finally:
        checks.state_of = old
    if met is not None:
        met.update(seen)
    for i, s in enumerate(h):
        for n, (t, x) in s.states.items():
            if isinstance(x, dict) and x.get("unserved"):
                bad.append(f"[registry/now] J≤{i} {n}: read, and not acted on in that commit")
    return bad
