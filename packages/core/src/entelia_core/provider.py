"""The configured provider (SEL6; Core C4.1 with the E3 environment clause;
docs/plans/sel-target.md §6.1, §8.2).

``prov(type, def)`` through any end, admitted by ``Ok``: ``type`` has a policy here and is
known here (its descriptor, or its code), and ``def`` sets only fields the policy's ``overrides`` allow **and** the program declares
public (its descriptor's ``public``, from ``PARAMS``), each valid under both schemas, with no end token and nothing shaped like an end
(``entelia_core.policy``). One commit spawns the child in the policy's template with
those fields, and hands the requester a new end ``g`` toward it. The template names the child's
initial ends ``N = (ē, f⃗, h)`` by object tokens, never the caller:

- ``{"$ref": "self"}``: ``ē``, the child's end of the spawn channel;
- ``{"$ref": "grant:<name>"}``: ``f``, the child's end of a new channel to the provider's grant
  ``name`` (``dup`` across the grant, transferred to the child in the same commit);
- ``{"$ref": "handover"}``: ``h``, the child's end of the handover channel (the dual of ``g``).

A child that uses an environment starts ``Pending(h)`` (E3) and accepts the registry its requester
delivers through ``g`` (C6.1). ``InitLinked``: ``Transaction.spawn(links=1)`` makes the handover
channel right after the spawn and gives the child's state its ends by the names the commit
allocates.

**Keyed record** (§8.2 (4)): every answered ``prov`` is recorded by ``(end, key)``. A repeated call
with the same request gets the recorded answer — no second spawn, and the end it names is not
transferred again: the requester that read the first answer owns it. The same key with another
request is refused ``conflict``.

**Construction** (construction-review.md R3): a ``prov`` that ``Ok`` admits is a keyed request,
``work[(end, key)]``: ``ABSENT → accepted`` at intake (refused at once otherwise, with no record;
a second call with the same end and key stays unread while the first is in progress), then
``accepted → ABSENT`` by ``repeat`` (a recorded call) or ``provision`` (one commit: the spawn,
the grants, ``g`` to the requester, the record and the answer).

**Withdrawal is committed state** (proposals/package-switch.md C3, Option A; production.md §8.6).
A provider made by a definition holds an **administrative end** ``admin`` from its creation, whose
dual the Admin User keeps (``entelia_core.definitions``). Through that end only it takes:

- ``withdraw {types, version}`` and ``allow {types, version}``: the withdrawn types, a policy with
  a version. A change is applied only as the next version (``version = policy_version + 1``); an
  older or equal version is acknowledged unchanged (a repeat), a later one is refused
  ``version_gap`` (the caller reads ``policy`` and sends what is missing). The answer is the
  acknowledgement, ``ok {version, withdrawn}``, given once every sub-provider (below) has
  acknowledged the same version.
- ``policy``: the version, the withdrawn types and the sub-providers' acknowledged versions.

Through any other end these are refused ``not_admin``; ``prov`` is taken through every end. A
``prov`` of a withdrawn type is refused ``withdrawn`` at intake, from this committed state (never a
file), and again when it is served. A restore brings the end and the policy back together.

**Sub-providers.** A ``prov`` of a ``std.provider`` makes a provider that inherits this one's
policy (its withdrawn types and version) and an administrative end whose dual this one keeps
(``subs``). Each later change is relayed to it in version order, and this provider acknowledges a
change only once each sub-provider it still holds has acknowledged it: an acknowledgement covers
the whole tree below.
"""

from __future__ import annotations

from typing import Any

from entelia import ABSENT, OWN, Endpoint, Keyed, handle, transition
from entelia import packages
from entelia.initialization import InitError
from entelia_std.base import init_info
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.base import Standard, StdState, job_id, keep, recorded
from entelia_std.fragments import Answers, Caller, Invalid, Returned, Server, Stoppable

from entelia_core import policy

def info_of(type_: str) -> dict | None:
    """``init_info`` of a type known here, or ``None``."""
    try:
        return init_info(type_)
    except (InitError, packages.PackageError):
        return None


PROBE = {"chan": {"init": 0}, "sign": "+"}  # any reference: only the shape of the state is checked


class ProviderState(StdState):
    format: int = 2
    admin: Endpoint | None = None  # the administrative end (C3): withdraw, allow and policy only through it
    withdrawn: list[str] = []  # types refused at intake (committed: never read from a file)
    policy_version: int = 0  # the version of ``withdrawn``
    policy_log: list[list] = []  # [version, op, types]: each change applied here, relayed to the sub-providers
    subs: list[list] = []  # [end, acknowledged version]: the administrative ends of sub-providers made here
    grants: dict[str, Endpoint] = {}
    policies: dict = {}  # type → {"init": template, "overrides": {field: schema}}: Ok and the policy
    parent: Endpoint | None = None  # made for one session (kind ``session``): its end toward that User executor
    record: list[list] = []  # [end, key, request, answer] (§8.2 (4))
    made: int = 0
    closing: str | None = None  # a session's own provider, stopped at the session's end: stopping, ended
    omit_defaults = (*StdState.omit_defaults, "policy_log", "subs")  # never a creator's


POLICY_OPS = ("withdraw", "allow", "policy")


def oldest(g: Any, again: bool) -> dict | None:
    """The oldest accepted ``prov``, recorded before (``again``) or not."""
    return next((j for j in g.state.work if j["status"] == "accepted"
                 and (recorded(g.state.record, j) is not None) == again), None)


def behind(s: ProviderState, version: int) -> bool:
    """Some sub-provider still held has not acknowledged ``version``."""
    return any(sub[1] < version for sub in s.subs)


def policy_view(s: ProviderState) -> dict:
    return {"version": s.policy_version, "withdrawn": list(s.withdrawn), "subs": [sub[1] for sub in s.subs]}


def policy_change(s: ProviderState, req: dict, admin: bool) -> tuple[dict | None, bool]:
    """A policy operation decided at intake: ``(answer, applied)``. The answer is ``None`` for a
    change applied while a sub-provider is behind: it is given once they acknowledged."""
    if not admin:
        return P.refused("not_admin"), False
    if req["op"] == "policy":
        return P.ok(policy_view(s)), False
    types, version = req.get("types"), req.get("version")
    if not isinstance(types, list) or not all(isinstance(t, str) for t in types) \
            or not isinstance(version, int) or isinstance(version, bool) or version < 1:
        return P.refused("bad_request"), False
    if version <= s.policy_version:  # a repeat, or already passed: acknowledged as it stands
        return (None if behind(s, version) else P.ok({"version": s.policy_version, "withdrawn": list(s.withdrawn)})), False
    if version != s.policy_version + 1:
        return P.refused("version_gap"), False
    now = set(s.withdrawn)
    s.withdrawn = sorted(now | set(types) if req["op"] == "withdraw" else now - set(types))
    s.policy_version = version
    s.policy_log = [*s.policy_log, [version, req["op"], sorted(set(types))]]
    return (None if behind(s, version) else P.ok({"version": version, "withdrawn": list(s.withdrawn)})), True


def relay_due(g: Any) -> int | None:
    """The first sub-provider held, behind, with no relayed change outstanding."""
    s = g.state
    for i, (end, acked) in enumerate(s.subs):
        if acked < s.policy_version and g.owns(P.ep(end)) \
                and not any(c["purpose"] == "relay" and c["via"] == end for c in s.calls):
            return i
    return None


def acked_job(g: Any) -> dict | None:
    """The oldest policy change waiting for its sub-providers, now acknowledged by all of them."""
    return next((j for j in g.state.work if j["status"] == "relaying" and not behind(g.state, j["version"])), None)


class ConfiguredProvider(Standard):
    type = "std.provider"
    State = ProviderState
    uses_env = False
    keyed = (Keyed("work", status="status", key=job_id),)
    # Stoppable: a session's own provider (``parent`` set) is stopped by its User executor at the
    # session's end; a shared one has no parent and is never stopped this way
    fragments = (Server({"prov", *POLICY_OPS}), OWN, Caller, Returned(("record", "subs")), Stoppable("parent"), Invalid)

    def answer_bytes(self, req: dict) -> int:
        """An end; or the policy: its version and the names withdrawn."""
        return 8 * bounds.SMALL

    @staticmethod
    def refusal(c: Any, req: dict) -> str | None:
        """``Ok`` at intake: ``None`` admits."""
        pol = c.state.policies.get(req.get("type")) if isinstance(req.get("type"), str) else None
        info = info_of(req["type"]) if pol is not None else None
        if info is None:
            return "not_allowed"  # Ok: a policy for a type known here
        if req["type"] in c.state.withdrawn:  # C3: the committed policy, never a file
            return "withdrawn"
        return policy.refusal(req.get("def"), pol, info["public"])

    # ---- the withdrawal policy (C3) ---------------------------------------------------------------

    @handle(P.Call, moves={"work": [(ABSENT, "relaying")]},
            when=lambda c, m: P.is_call(m) and m.req["op"] in POLICY_OPS
            and all(job_id(j) != job_id({"via": P.ref(c.via), "key": m.key}) for j in c.state.work))
    def take_policy(self, c: Any, m: P.Call) -> None:
        """``withdraw``, ``allow`` and ``policy``, through the administrative end only. A change
        is answered once every sub-provider acknowledged it (``relaying`` until then)."""
        out, _ = policy_change(c.state, m.req, c.state.admin is not None and c.via == c.state.admin)
        if out is not None:
            Answers.queue(c, P.ref(c.via), m.key, m.req, out)
        else:
            c.state.work.append({"via": P.ref(c.via), "key": m.key, "req": m.req, "status": "relaying",
                                 "version": min(m.req["version"], c.state.policy_version)})

    @transition(when=lambda g: relay_due(g) is not None)
    def relay(self, tx: Any) -> None:
        """The next change to a sub-provider behind, in version order (from the log)."""
        s = tx.state
        sub = s.subs[relay_due(tx)]
        entry = next((e for e in s.policy_log if e[0] == sub[1] + 1), None)
        if entry is None:  # no record of the next change (cannot happen: the log keeps every one)
            sub[1] = s.policy_version
            return
        Caller.send(tx, P.ep(sub[0]), {"op": entry[1], "types": entry[2], "version": entry[0]}, "relay", sub=sub[0])

    @handle(P.Reply, when=Caller.replies("relay"))
    def relayed(self, c: Any, m: P.Reply) -> None:
        call = Caller.take(c, m)
        sub = next((x for x in c.state.subs if x[0] == call["sub"]), None)
        if sub is not None and P.outcome(m.out) == "ok" and isinstance(m.out["ok"], dict):
            sub[1] = max(sub[1], min(int(m.out["ok"].get("version", 0)), c.state.policy_version))

    @transition(moves={"work": [("relaying", ABSENT)]}, when=lambda g: acked_job(g) is not None)
    def acknowledge(self, tx: Any) -> None:
        job = acked_job(tx)
        tx.state.work.remove(job)
        Answers.reply(tx, job, P.ok({"version": tx.state.policy_version, "withdrawn": list(tx.state.withdrawn)}))

    @transition(when=lambda g: any(not g.owns(P.ep(x[0])) and not any(c["via"] == x[0] for c in g.state.calls)
                                   for x in g.state.subs))
    def forget_subs(self, tx: Any) -> None:
        """A sub-provider that ended (its end came back and was closed) is no longer waited for."""
        s = tx.state
        s.subs = [x for x in s.subs if tx.owns(P.ep(x[0])) or any(c["via"] == x[0] for c in s.calls)]

    @handle(P.Call, moves={"work": [(ABSENT, "accepted")]},
            when=lambda c, m: P.is_call(m) and m.req["op"] == "prov"
            and all(job_id(j) != job_id({"via": P.ref(c.via), "key": m.key}) for j in c.state.work))
    def take_prov(self, c: Any, m: P.Call) -> None:
        why = self.refusal(c, m.req)
        if why is not None:
            Answers.queue(c, P.ref(c.via), m.key, m.req, P.refused(why))
        else:
            c.state.work.append({"via": P.ref(c.via), "key": m.key, "req": m.req, "status": "accepted"})

    @transition(moves={"work": [("accepted", ABSENT)]}, when=lambda g: oldest(g, True) is not None)
    def repeat(self, tx: Any) -> None:
        """The recorded answer for the same request, ``conflict`` for another; no second spawn."""
        job = oldest(tx, True)
        tx.state.work.remove(job)
        r = recorded(tx.state.record, job)
        Answers.reply(tx, job, r[3] if r[2] == job["req"] else P.refused("conflict"))

    @transition(moves={"work": [("accepted", ABSENT)]}, when=lambda g: oldest(g, False) is not None)
    def provision(self, tx: Any) -> None:
        job = oldest(tx, False)
        tx.state.work.remove(job)
        self.serve(tx, job)

    def serve(self, tx: Any, job: dict) -> None:
        s = tx.state
        req = job["req"]
        type_ = req["type"]
        pol, info = s.policies[type_], info_of(type_)
        if info is None:  # a type not known here
            return self.settle(tx, job, P.refused("bad_init"))
        if type_ in s.withdrawn:  # withdrawn since its intake (C3): nothing is made
            return self.settle(tx, job, P.refused("withdrawn"))
        template = pol.get("init") or {}
        wanted = policy.tokens(template)
        grants = sorted(t[len("grant:"):] for t in wanted if t.startswith("grant:"))
        if not wanted <= {"self", "handover", *(f"grant:{n}" for n in grants)} or \
                not all(n in s.grants and tx.owns(s.grants[n]) for n in grants):
            return self.settle(tx, job, P.refused("not_granted"))  # the provider's own configuration
        fields = {**template, **req["def"]}
        sub = type_ == ConfiguredProvider.type  # a sub-provider: it inherits the policy (C3)
        if sub:
            fields = {**fields, "withdrawn": list(s.withdrawn), "policy_version": s.policy_version}
        try:  # the child's initial state, from its descriptor or its code (worker-package.md §5)
            packages.initial_payload(type_, policy.fill({**fields, **({"admin": PROBE} if sub else {})},
                                                        {t: PROBE for t in wanted}))
        except (InitError, packages.PackageError):
            return self.settle(tx, job, P.refused("bad_init"))
        via = P.ep(job["via"])
        if not tx.owns(via):
            return
        given = {f"grant:{n}": P.ref(tx.dup(s.grants[n])) for n in grants}

        def child_state(ends: Any) -> Any:
            h = P.ref(ends.links[0])
            init = policy.fill(fields, {**given, "self": P.ref(ends.spawn), "handover": h})
            if info["env"]:  # it takes an environment: Pending(h) (E3)
                init = {**init, "env": P.pending_env(h)}
            if sub:  # its administrative end; this provider keeps the dual
                init = {**init, "admin": P.ref(ends.links[1])}
            return init

        q, (g, *admin) = tx.spawn(type_, child_state, links=2 if sub else 1)
        for f in given.values():
            tx.xfer(P.ep(f), q)
        if admin:
            s.subs = [*s.subs, [P.ref(admin[0]), s.policy_version]]
        tx.xfer(g, via)
        s.made += 1
        self.settle(tx, job, P.ok({"ep": P.ref(g)}))

    def settle(self, tx: Any, job: dict, out: dict) -> None:
        keep(tx.state.record, job, out)
        Answers.reply(tx, job, out)
