"""SEL9: what an Auth Service answers (``Auth.Sound``, ``AuthRelation``), from the Lean statements
(``SEL/Auth.lean``), on every ``std.auth`` executor.

**The instance read as Formal's.** The context of a request is the end it is read through: the
service binds each end to a principal and, for a derived one, to the resources it may be used for
(``bound``). ``acquireCredential(r)`` through an end bound to ``u`` is ``acquireCredentialFor(ctx, r)``
with ``delegates(ctx, u, access(r))`` when ``r`` is within the end's resources. So:

- ``credential``: a credential, or the pending flow that asks the user for one, only through an end
  bound in the view, for a resource within its resources, with ``Allow(u, credential:r)`` (or
  ``credential:r:σ`` for its scope σ); the answer names a reference, its resource, scope and expiry,
  and nothing else (H_cred's committed side);
- ``binding``: a binding is kept unchanged, or goes once its channel is closed; a new one is for the
  service's end of a dup made in that commit across the end a ``session`` (through an admin end, for
  the principal it names) or a ``derive`` (through a bound end: the same principal, no more
  resources) was read through;
- ``initial``: the bindings of the creation data name the service's own ends.

That the reference is for ``(u, r)`` is the credential store's (``credentialFor``, a hypothesis
about the outside, tested in ``test_credentials.py``)."""

from __future__ import annotations

import re
from collections.abc import Callable

from .commits import Commit, Contract, dual, end, ok, outcome
from .tools import introduced

REFERENCE = re.compile(r"cred-[0-9a-f]{24}")


def bindings(x: dict) -> dict[str | None, tuple]:
    """``end → (principal, resources or None for every one)``."""
    return {end(b[0]): (b[1], tuple(b[2]) if len(b) > 2 else None) for b in x.get("bound") or []}


class AuthContract(Contract):
    name = "auth"

    def __init__(self, allow: Callable[[str, str], bool]) -> None:
        super().__init__()
        self.allow = allow

    def step(self, c: Commit) -> None:
        for _, child in c.spawns:
            t, x = c.after.states.get(child, (None, {}))
            for e in bindings(x) if t == "std.auth" else ():
                assert e is not None  # an end the state holds; indexing fails on None
                ch = c.after.channels.get(e[:-1])
                if ch is None or ch[e[-1]]["owner"] != child:
                    self.fail("initial", c, f"{child} created with a binding of {e}, not an end of its own")
        if c.type != "std.auth" or c.final is None:
            return
        b0, b1 = bindings(c.view), bindings(c.final)
        for e, b in b0.items():
            if e not in b1:
                self.met["binding removed"] += 1
                assert e is not None  # an end the state holds; ``closed_by`` fails on None
                if not c.closed_by(e):
                    self.fail("binding", c, f"the binding of {e} removed, its channel not closed")
            elif b1[e] != b:
                self.fail("binding", c, f"the binding of {e} changed from {b} to {b1[e]}")
        results = introduced(c)
        admins = {end(a) for a in c.view.get("admins") or []}
        for e in b1:
            if e in b0:
                continue
            self.met["binding new"] += 1
            if not any((via, e) in c.dups and e is not None and end((ok(out) or {}).get("ep")) == dual(e)
                       and self.given(b1[e], q, b0.get(via), via in admins) for via, _, q, out in results):
                self.fail("binding", c, f"{e} bound to {b1[e]} by no session or derive that gives it")
        for via, k, q, out in results:
            if q["op"] != "acquireCredential" or outcome(out) != "ok":
                continue
            self.met["credential"] += 1
            who, resource, r = b0.get(via), q.get("resource"), ok(out)
            where = f"acquireCredential({resource!r}, {k}) through {via}"
            if who is None:
                self.fail("credential", c, f"{where}: the end is bound to nobody")
                continue
            if who[1] is not None and resource not in who[1]:
                self.fail("credential", c, f"{where}: the end is bound to {list(who[1])} only")
            scope = r.get("scope") if isinstance(r, dict) else None
            if not self.allow(who[0], f"credential:{resource}") and not (scope and self.allow(who[0], f"credential:{resource}:{scope}")):
                self.fail("credential", c, f"{where}: not allowed to {who[0]}")
            # a reference for the resource asked (auth.md §4: ``{cred, resource, scope, expires_at}``), or a pending flow;
            # a state of format 4, in a retained history, answered by its contract then: ``{cred}`` or ``{authorize}``
            if c.view.get("format") == 4:
                reference = set(r) == {"cred"} and isinstance(r["cred"], str) and REFERENCE.fullmatch(r["cred"])
                pending = set(r) == {"authorize"}
            else:
                reference = set(r) == {"cred", "resource", "scope", "expires_at"} and isinstance(r["cred"], str) \
                    and REFERENCE.fullmatch(r["cred"]) and r["resource"] == resource and isinstance(r["scope"], str)
                pending = set(r) == {"authorize", "pending"}
            if not reference and not (pending and isinstance(r["authorize"], str)):
                self.fail("credential", c, f"{where}: the answer is neither a reference nor a pending flow")

    @staticmethod
    def given(b: tuple, q: dict, parent: tuple | None, admin: bool) -> bool:
        if q["op"] == "session":
            return admin and b == (q.get("principal"), None)
        if q["op"] != "derive" or parent is None or b[0] != parent[0]:
            return False
        grants = q.get("grants")            # format 5: ``[{resource, scopes?}]``; format 4: ``resources``
        asked = [g.get("resource") for g in grants if isinstance(g, dict)] if isinstance(grants, list) else q.get("resources")
        for limit in (parent[1], asked):
            if limit is not None and (b[1] is None or not set(b[1]) <= set(limit)):
                return False
        return True
