"""The configured provider (SEL6; Core C4.1 with the E3 environment clause): it makes executors for others.

**``prov(type, def)``**, through any end, is allowed (``Ok``) if ``type`` has a policy here, is known here (its
descriptor, or its code) and is not withdrawn, and ``def`` sets only fields the policy's ``overrides`` allow
and the type declares public, each valid under both schemas, with no end in it (``entelia_core.policy``). One
commit spawns the child in the policy's template with those fields, hands the requester a new end ``g`` toward
it, and records the answer. The template, never the caller, names the child's initial ends:

- ``{"$ref": "self"}``: the child's end of its channel to this provider;
- ``{"$ref": "grant:<name>"}``: the child's end of a new channel to the grant ``name``;
- ``{"$ref": "handover"}``: the dual of ``g``.

A child that takes an environment starts waiting for it on the handover end (E3), and accepts the registry its
requester delivers there (C6.1).

**Repeats.** Every ``prov`` served is recorded by ``(end, key)`` until the key is released: the same request
again gets the recorded answer, with no second child; another request under that key, ``conflict``.

**Withdrawal** (proposals/package-switch.md C3). The withdrawn types are a policy with a version, changed only
through the administrative end ``admin``, whose dual the Admin User keeps:

- ``withdraw {types, version}`` and ``allow {types, version}`` apply only as the next version. An older or equal
  one is acknowledged unchanged (a repeat); a later one is refused ``version_gap``: the caller reads ``policy``
  and sends what is missing;
- ``policy``: the version, the withdrawn types, and the versions the providers below have acknowledged.

It is committed state, never a file: a restore brings the end and the policy back together. A ``prov`` is
judged by it when it is read, and again when it is served.

**Providers below.** A ``prov`` of a ``std.provider`` makes one that inherits this policy, with an administrative
end whose dual this one keeps (``below``). Each later change is passed on in version order, and is acknowledged
here only once every provider below still held has acknowledged it: an acknowledgement covers the whole tree.

A provider made for one session (``parent``) ends when that session's User executor tells it to stop."""
from __future__ import annotations

import enum
from typing import Any

from entelia import packages
from entelia.initialization import InitError
from entelia.raw import Alloc, Endpoint
from entelia.standard import HandlerContext, StandardExecutor, State, TransitionContext, handle, state
from entelia_std import bounds
from entelia_std import protocol as P
from entelia_std.keyed import Answer, Job, Service, ServiceState

from entelia_core import policy

POLICY_OPS = frozenset({"withdraw", "allow", "policy"})


class Phase(enum.Enum):
    OPEN = "open"
    ENDED = "ended"


class Change(State):                        # of the withdrawal policy
    version: int
    op: str
    types: list[str]


class Passing(State):                       # a change applied here, not yet acknowledged by all below
    job: Job
    version: int


class ProviderState(ServiceState):
    omit_defaults = (*ServiceState.omit_defaults, "provs", "passing", "record", "changes", "below")
    format: int = 3
    phase: Phase = Phase.OPEN
    stopping: bool = False
    grants: dict[str, Endpoint] = {}
    policies: dict = {}                     # type -> {"init": template, "overrides": {field: schema}, "all"?: schema}
    parent: Endpoint | None = None          # the User executor of the one session it was made for
    admin: Endpoint | None = None           # the administrative end
    withdrawn: list[str] = []
    policy_version: int = 0
    changes: list[Change] = []              # every change applied here
    below: dict[Endpoint, int] = {}         # the providers made here -> the version each acknowledged
    provs: list[Job] = []                   # allowed, and not made yet
    passing: list[Passing] = []
    record: list[Answer] = []               # the provs served, until their key is released
    made: int = 0


def info_of(type_: str) -> dict | None:
    """What a creator needs of a type known here: ``{"params": {field: schema}, "public": {…}, "env": bool}``. From its
    descriptor, without its code when it has one."""
    try:
        d = packages.descriptor(type_)
        if d is None:
            program = packages.program(type_)
            if issubclass(program, Service):
                d = program.descriptor()
            elif issubclass(program, StandardExecutor):
                d = {"params": program.State.field_schemas()}
            else:
                return None  # a raw program without a descriptor: nothing says what a creator gives it
    except (InitError, packages.PackageError):
        return None
    assert d is not None  # Service.descriptor always gives one (typed dict | None in entelia_std)
    return {"params": d["params"], "public": d.get("public", {}), "env": "env" in d["params"]}


def next_channel(e: Endpoint, after: int) -> Endpoint:
    """The end like ``e`` of the channel made ``after`` steps after ``e``'s, in the same commit: a child's
    initial state names the channels made right after it (K3.2 names them by their place)."""
    assert isinstance(e.chan, Alloc)
    return Endpoint(Alloc(e.chan.x, e.chan.n, e.chan.i + after), e.sign)


class ConfiguredProvider(Service[ProviderState], StandardExecutor[ProviderState]):
    type = "std.provider"
    control_field = "phase"
    OPS = frozenset({"prov"} | POLICY_OPS)
    INIT = ("grants", "policies", "parent", "admin", "withdrawn", "policy_version")
    HISTORY = ("links", "record", "below")

    def waiting(self, s):
        return [*s.answers, *s.provs, *(p.job for p in s.passing)]

    def room(self, req):                    # an end, or a version and the withdrawn names
        return 8 * bounds.SMALL

    def needs(self, s):
        return super().needs(s) | {j.via for j in self.waiting(s) if isinstance(j, Job)} | {*s.grants.values(), s.parent, s.admin}

    # ---- what arrives -------------------------------------------------------------------------
    def asked(self, ctx: HandlerContext[ProviderState], job):
        s = ctx.state
        if job.req["op"] == "prov":
            before = next((a for a in s.record if (a.job.via, a.job.key) == (job.via, job.key)), None)
            why = self.refusal(s, job.req)
            if before is not None:          # no second child
                self.answer_later(ctx, job, before.out if before.job == job else P.refused("conflict"))
            elif why is not None:
                self.answer_later(ctx, job, P.refused(why))
            else:
                s.provs.append(job)
        elif s.admin is None or ctx.via != s.admin:
            self.answer_later(ctx, job, P.refused("not_admin"))
        elif job.req["op"] == "policy":
            self.answer_later(ctx, job, P.ok({"version": s.policy_version, "withdrawn": s.withdrawn, "subs": list(s.below.values())}))
        else:
            self.change_policy(ctx, job)

    def refusal(self, s, req) -> str | None:
        """``Ok``: ``None`` allows."""
        type_ = req.get("type")
        allowed = s.policies.get(type_) if isinstance(type_, str) else None
        info = info_of(type_) if allowed is not None else None
        if info is None:
            return "not_allowed"
        return "withdrawn" if type_ in s.withdrawn else policy.refusal(req.get("def"), allowed, info["public"])

    def change_policy(self, ctx: HandlerContext[ProviderState], job):
        s, types, version = ctx.state, job.req.get("types"), job.req.get("version")
        if not isinstance(types, list) or not all(isinstance(t, str) for t in types) or type(version) is not int or version < 1:
            return self.answer_later(ctx, job, P.refused("bad_request"))
        if version > s.policy_version + 1:
            return self.answer_later(ctx, job, P.refused("version_gap"))
        if version == s.policy_version + 1:
            now = set(s.withdrawn)
            s.withdrawn = sorted(now | set(types) if job.req["op"] == "withdraw" else now - set(types))
            s.policy_version = version
            s.changes.append(Change(version, job.req["op"], sorted(set(types))))
        s.passing.append(Passing(job, version))

    def answered(self, ctx: HandlerContext[ProviderState], key, call, out):
        s = ctx.state                       # only a change passed on is ever asked
        said = out["ok"].get("version") if P.outcome(out) == "ok" and isinstance(out["ok"], dict) else None
        if call.to in s.below and type(said) is int:
            s.below[call.to] = max(s.below[call.to], min(said, s.policy_version))

    @handle(P.Release)
    def on_release(self, ctx: HandlerContext[ProviderState], m):
        via = ctx.via
        ctx.state.record = [a for a in ctx.state.record if not (a.job.via == via and P.is_release(m)
                                                                and type(a.job.key) is int and a.job.key < m.below)]

    @handle(P.Stop)
    def on_stop(self, ctx: HandlerContext[ProviderState], m):
        if ctx.state.parent is None or ctx.via != ctx.state.parent:
            return ctx.defer()
        ctx.state.stopping = True

    # ---- what it does -------------------------------------------------------------------------
    @state(Phase.OPEN)
    def serve(self, ctx: TransitionContext[ProviderState]):
        s = ctx.state
        self.send_answers(ctx)
        while s.provs:                      # one child a commit
            job = s.provs.pop(0)
            if ctx.owns(job.via):
                out = self.provide(ctx, job)
                s.record.append(Answer(job, out))
                self.reply(ctx, job, out)
            ctx.commit()
        self.pass_on(ctx)
        self.release_keys(ctx)
        self.close_returned(ctx)
        if s.stopping and not s.passing and self.quiet(ctx):
            self.give_back(ctx)
            ctx.enter(Phase.ENDED)

    @state(Phase.ENDED)
    def ended(self, ctx: TransitionContext[ProviderState]):
        if not ctx.view.endpoints:
            ctx.terminate()

    def provide(self, ctx: TransitionContext[ProviderState], job) -> dict:
        """The child, the ends it is given and the requester's end toward it (``InitLinked``), or why not."""
        s, type_ = ctx.state, job.req["type"]
        why = self.refusal(s, job.req)      # again: withdrawn since it was read, say
        if why is not None:
            return P.refused(why)
        template = s.policies[type_].get("init") or {}
        named = policy.tokens(template)
        grants = sorted(t.removeprefix("grant:") for t in named if t.startswith("grant:"))
        if not named <= {"self", "handover", *(f"grant:{n}" for n in grants)} or not all(ctx.owns(s.grants.get(n)) for n in grants):
            return P.refused("not_granted")     # the provider's own configuration

        manages = type_ == self.type
        info = info_of(type_)
        assert info is not None  # the refusal above found it
        waits = info["env"]

        def initial(ends: dict[str, Any], handover: Any, admin: Any) -> dict:
            fields = {**policy.fill({**template, **job.req["def"]}, {**ends, "handover": handover}),
                      **({"env": P.pending_env(handover)} if waits else {})}
            return {**fields, "withdrawn": s.withdrawn, "policy_version": s.policy_version, "admin": admin} if manages else fields

        try:
            packages.initial_payload(type_, initial({t: policy.PROBE for t in named}, policy.PROBE, policy.PROBE))
        except (InitError, packages.PackageError):
            return P.refused("bad_init")
        given = {n: ctx.duplicate(s.grants[n]) for n in grants}
        refs = {f"grant:{n}": P.ref(e) for n, e in given.items()}
        child = ctx.spawn(type_, lambda me: initial({**refs, "self": P.ref(me)}, P.ref(next_channel(me, 1)), P.ref(next_channel(me, 2))))
        toward = ctx.duplicate(child)       # the handover channel: the next one after the child's
        assert toward == next_channel(child, 1)
        if manages:                         # and then the administrative one
            below = ctx.duplicate(child)
            assert below == next_channel(child, 2)
            s.below[below] = s.policy_version
        for e in given.values():
            ctx.transfer(e, via=child)
        ctx.transfer(toward, via=job.via)
        s.made += 1
        return P.ok({"ep": P.ref(toward)})

    def pass_on(self, ctx: TransitionContext[ProviderState]):
        """The next change to each provider below that is behind; the answer to a change all of them have."""
        s = ctx.state
        asked = {c.to for c in s.calls.values()}
        s.below = {e: v for e, v in s.below.items() if ctx.owns(e) or e in asked}   # one that ended is not waited for
        for e, version in s.below.items():
            if version < s.policy_version and e not in asked and self.there(ctx, e):
                c = next(c for c in s.changes if c.version == version + 1)
                self.call(ctx, e, {"op": c.op, "types": c.types, "version": c.version}, "policy")
        for p in [p for p in s.passing if all(v >= p.version for v in s.below.values())]:
            s.passing.remove(p)
            self.reply(ctx, p.job, P.ok({"version": s.policy_version, "withdrawn": s.withdrawn}))

    def closed(self, s, ends):
        super().closed(s, ends)
        s.record = [a for a in s.record if a.job.via not in ends]
        s.below = {e: v for e, v in s.below.items() if e not in ends}
