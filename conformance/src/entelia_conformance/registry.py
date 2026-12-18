"""SEL5 and SEL8: the standard registry's contract (``StandardRegistry.Contract``, ``MembersListed``,
``Describing.ListingContract``), from the Lean statements (``SEL/Registry.lean``,
``SEL/Discovery.lean``), on every ``std.registry`` executor.

**The instance read as Formal's.** ``F(κ') = (c̄, κ)``: the outstanding calls of purpose ``forward``,
each naming the request it is for. ``offered`` is ``offers``, ``consented`` is ``consents``,
``MigAllow(Λ, q)`` is ``q ∈ mig``. A member is recorded as a registry's when the other end of its channel
belongs to a registry.

Rules, by contract: ``admin``, ``obligation`` (SEL5.2); ``resolve``, ``forward``, ``forward-record``,
``forward-key`` (SEL5.3); ``member``, ``members`` (SEL5.4, SEL5.2); ``offer``, ``consent``, ``detach``,
``moved`` (SEL5.5); ``notice`` (SEL5.4, the member's side, on every executor); ``list`` (SEL8 D1);
``chain`` (SEL-11: a resolve's forwards end: each budget is one less than the one it is for)."""

from __future__ import annotations

import json
from typing import Any

from .commits import Commit, Contract, dual, end, ok, outcome


def table(x: dict) -> dict[str, str | None]:
    return {n: end(e) for n, e, *_ in x.get("D") or []}


def ends(xs: Any) -> set[str | None]:
    return {end(e) for e in xs or []}


def forwards(x: dict) -> dict[Any, tuple]:
    out = {}
    for c in x.get("calls") or []:
        if c.get("purpose") == "forward":
            via, k = json.loads(c["job"])
            out[c["key"]] = (end(via), k)
    return out


def by_id(xs: Any) -> dict[str, tuple]:
    """Offers and consents: ``μ → (the member end, the migration end)``."""
    return {json.dumps(m, sort_keys=True): (end(e), end(q)) for m, e, q, _ in xs or []}


def mu(m: dict) -> str:
    return json.dumps(m["mu"], sort_keys=True)


def environment(x: Any) -> str | None:
    """``RegistryRef``: the environment endpoint, if it is ``Endpoint(d)``."""
    env = x.get("env") if isinstance(x, dict) else None
    return end(env.get("endpoint")) if isinstance(env, dict) else None


class RegistryContract(Contract):
    name = "registry"

    def __init__(self) -> None:
        super().__init__()
        self.forwarded: set[tuple] = set()  # (registry, κ')
        self.reads: dict[tuple, int] = {}  # (reader, what, through, μ or None, e) → the first commit

    def step(self, c: Commit) -> None:
        for e, m in c.writes:
            if m["p"] == "member":
                self.met["member notice written"] += 1
                if environment(c.view) != e or not c.owns(e, after=False):
                    self.fail("notice", c, f"a member notice through {e}, not the view's environment end")
        if c.type != "std.registry":
            return
        for e, m in c.reads:
            if m["p"] in ("offer", "consent"):
                self.reads.setdefault((c.actor, m["p"], e, mu(m), end(m["ep"])), c.i)
            elif m["p"] == "call" and m["req"].get("op") == "migrateOut" and e in ends(c.view.get("admins")):
                self.reads.setdefault((c.actor, "migrateOut", None, None, end(m["req"].get("ep"))), c.i)
        self.answers(c)
        self.forward(c)
        self.migration(c)
        if c.final is not None:
            if c.final.get("unserved"):     # SEL5.2, SEL5.3: what a read gives is served in its commit
                self.fail("in-commit", c, f"read, and not acted on in that commit: {c.final['unserved']}")
            self.admin(c)
            self.obligation(c)
            self.members(c)

    def seen(self, c: Commit, what: str, e: str | None, m: str | None, of: str | None) -> bool:
        return self.reads.get((c.actor, what, e, m, of), c.i + 1) <= c.i

    # ---- SEL5.2 -----------------------------------------------------------------------------------

    def admin(self, c: Commit) -> None:
        assert c.final is not None  # ``step`` calls it only with a final state
        a0 = ends(c.view.get("admins"))
        for e in ends(c.final.get("admins")) - a0:
            self.met["admin end added"] += 1
            if not any(f == e and r in a0 and any(p == r and m["p"] == "call" and m["req"].get("op") == "grantAdmin"
                                                  for p, m in c.reads) for r, f in c.dups):
                self.fail("admin", c, f"admin end {e} not from a grantAdmin read in this commit through an admin end")

    def obligation(self, c: Commit) -> None:
        """The effect obligation for the table and the administrators: a change is the effect of a request accepted in
        this commit (answered ok through an administrator's end, where it was read in this commit or an earlier one), or
        maintenance: the end is not owned any more."""
        assert c.final is not None  # ``step`` calls it only with a final state
        a0, a1 = ends(c.view.get("admins")), ends(c.final.get("admins"))
        asked = [m["req"] for e, m in c.writes if m["p"] == "reply" and outcome(m["out"]) == "ok" and e in a0 | a1
                 and c.call_read(e, m["key"], lambda q: q == m["req"])]
        made = {e for e, _ in c.spawns}
        owned = {e for e in {*a0, *table(c.view).values()} if c.owns(e)}
        d0, d1 = table(c.view), table(c.final)
        for n in {*d0, *d1}:
            if d0.get(n) == d1.get(n):
                continue
            self.met["table changed"] += 1
            if n in d1 and not any(q.get("name") == n and (q["op"] == "register" and end(q.get("ep")) == d1[n]
                                                           or q["op"] == "create" and d1[n] in made) for q in asked):
                self.fail("obligation", c, f"{n!r} leads to {d1[n]} with no register or create of it accepted in this commit")
            elif n not in d1 and d0[n] in owned and not any(
                    q["op"] == "unregister" and q.get("name") == n or q["op"] == "create" and n in (q.get("move") or []) for q in asked):
                self.fail("obligation", c, f"{n!r} removed with no unregister accepted in this commit, and its end still owned")
        for e in a0 - a1:
            self.met["admin end removed"] += 1
            if e in owned:
                self.fail("obligation", c, f"the administrator's end {e} removed, and still owned")

    # ---- SEL5.3 resolution, SEL5.2 members, SEL8 listing: what is answered --------------------------

    def answers(self, c: Commit) -> None:
        d0, d1 = table(c.view), table(c.final or {})
        f0, f1 = forwards(c.view), forwards(c.final or {})
        up = environment(c.view)
        for e, m in c.writes:
            if m["p"] != "reply":
                continue
            q, out, k = m["req"], m["out"], m["key"]
            op, kind = q.get("op"), outcome(out)
            if op in ("resolve", "lookup"):
                n = q.get("name")
                if kind == "ok":
                    g = end(ok(out).get("ep"))
                    if not any(t == g and over == e for t, over, _ in c.transfers):
                        self.fail("resolve", c, f"{op}({n}) answered {g}, not transferred over {e} in this commit")
                    if any(f == g and a in (d0.get(n), d1.get(n)) for a, f in c.dups):
                        self.met["resolved locally"] += 1
                        continue
                    passed = [m2 for p, m2 in c.reads if p == up and m2["p"] == "reply" and f0.get(m2["key"]) == (e, k)
                              and m2["key"] not in f1 and end((ok(m2["out"]) or {}).get("ep")) is not None]
                    if any(g in {g0 := end(ok(m2["out"])["ep"]), *(f for a, f in c.dups if a == g0)} for m2 in passed):
                        self.met["resolved upstream"] += 1
                    else:
                        self.fail("resolve", c, f"{op}({n}) answered {g}: no dup across the entry of {n!r}, and no upstream "
                                                "answer read in this commit for its forward")
                elif out == {"refused": "not_found"}:
                    self.met["not found"] += 1
                    if n in d0:
                        self.fail("resolve", c, f"{op}({n}) answered not_found, {n!r} in the view's table")
            elif op == "list" and kind == "ok":
                self.listing(c, q, ok(out))
            elif op == "members" and kind == "ok":
                self.met["members listed"] += 1
                if e not in ends(c.view.get("admins")):
                    self.fail("members", c, f"members answered through {e}, not an admin end of the view")
                listed = [end(x) for x in ok(out)["members"]]
                if set(listed) != ends(c.view.get("members")):
                    self.fail("members", c, f"members answered {sorted(listed, key=str)}, the view has {sorted(ends(c.view.get('members')), key=str)}")

    def listing(self, c: Commit, q: dict, r: dict) -> None:
        """D1: sound and complete for the table and the descriptions at the end of the commit."""
        self.met["listing"] += 1
        x = c.final or {}
        desc, want = x.get("desc") or {}, q.get("filter") or {}

        def selects(n: str) -> bool:
            d = desc.get(n)
            return all(isinstance(d, dict) and k in d and d[k] == v for k, v in want.items())
        right = {n: desc.get(n) for n in table(x) if selects(n)}
        got = r.get("entries") or []
        if want:
            self.met["listing with a filter"] += 1
        for n, d in got:
            if n not in right or right[n] != d:
                self.fail("list", c, f"listed {n!r}, not an entry with that description matching the filter")
        for n in set(right) - {n for n, _ in got}:
            self.fail("list", c, f"the entry {n!r} matches the filter and is not listed")

    # ---- SEL5.3 (a)–(e): forwards --------------------------------------------------------------------

    def forward(self, c: Commit) -> None:
        up, d0 = environment(c.view), table(c.view)
        f0, f1 = forwards(c.view), forwards(c.final or {})
        source: list[tuple] = []  # the read occurrences already used: forwarding does not branch
        available = [(e, m) for e, m in c.reads if m["p"] == "call" and m["req"].get("op") == "resolve"]
        written = set()
        for e, m in c.writes:
            if m["p"] != "call" or m["req"].get("op") != "resolve":
                continue
            k1, q = m["key"], m["req"]
            self.met["forward"] += 1
            where = f"forward({k1}) of {q['name']!r} through {e}"
            if e != up:
                self.fail("forward", c, f"{where}, not the environment end {up}")
            if k1 in f0 or k1 in written:
                self.fail("forward", c, f"{where}: its key is outstanding already")
            written.add(k1)
            if (c.actor, k1) in self.forwarded:
                self.fail("forward-key", c, f"{where}: its key was used by an earlier forward")
            if q["name"] in d0:
                self.fail("forward", c, f"{where}: the name is in the view's table")
            for_ = f1.get(k1)
            src = next((s for s in available if for_ == (s[0], s[1]["key"]) and s[1]["req"].get("name") == q["name"]), None)
            if for_ is None:
                self.fail("forward", c, f"{where} not recorded")
            elif src is None:
                self.fail("forward", c, f"{where} for the request {for_}, which this commit does not read (or forwards twice)")
            else:
                available.remove(src)
                source.append(src)
                if src[1]["req"]["budget"] != q["budget"] + 1:
                    self.fail("chain", c, f"{where} with budget {q['budget']}, for a resolve of budget {src[1]['req']['budget']}")
        self.forwarded |= {(c.actor, k) for k in written}
        if c.final is None:
            return
        if len(source) > 1:
            self.met["commit with several forwards"] += 1
        for k1, v in f1.items():
            if f0.get(k1) != v and k1 not in written:
                self.fail("forward-record", c, f"F({k1}) = {v} recorded with no forward written")
        for k1, (e, k) in f0.items():
            if f1.get(k1) == (e, k):
                continue
            if k1 in f1:
                self.fail("forward-record", c, f"F({k1}) replaced")
            elif any(p == e and m["p"] == "reply" and m["key"] == k for p, m in c.writes):
                self.met["forward answered"] += 1
            elif not c.owns(e):
                self.met["forward dropped, requester gone"] += 1
            else:
                self.fail("forward-record", c, f"F({k1}) removed with no reply({k}) through {e}")

    # ---- SEL5.4 -----------------------------------------------------------------------------------

    def members(self, c: Commit) -> None:
        assert c.final is not None  # ``step`` calls it only with a final state
        m0, m1 = ends(c.view.get("members")), ends(c.final.get("members"))
        consents = by_id(c.view.get("consents"))
        for e in m1 - m0:
            if any(p == e and m["p"] == "member" for p, m in c.reads):
                self.met["member added by its notice"] += 1
            elif c.owns(e) and any(m["p"] == "moved" and end(m["ep"]) == e and consents.get(mu(m)) == (e, p) for p, m in c.reads):
                self.met["member attached"] += 1
            else:
                self.fail("member", c, f"member {e} recorded with no notice read through it and no attach")
        for e in m0 - m1:
            self.met["member removed"] += 1
            if c.owns(e) and not any(p == e and m["p"] == "leave" for p, m in c.reads) \
                    and not any(t == e for t, _, _ in c.transfers):
                self.fail("member", c, f"member {e} removed: still owned, no leave read, not transferred")

    # ---- SEL5.5 -----------------------------------------------------------------------------------

    def migration(self, c: Commit) -> None:
        x0, x1 = c.view, c.final
        mig, m0 = ends(x0.get("mig")), ends(x0.get("members"))
        offered = by_id(x0.get("offers"))
        for q, m in c.writes:
            if m["p"] not in ("offer", "consent", "moved"):
                continue
            e, u = end(m["ep"]), mu(m)
            if m["p"] == "offer":
                self.met["offer"] += 1
                assert e is not None  # an offer names its end; indexing would fail on None
                far = c.before.channels.get(e[:-1], {}).get(dual(e)[-1], {}).get("owner")
                why = ("not a migration end" if q not in mig else "not a member end" if e not in m0
                       else "a registry's end" if c.before.states.get(far, ("",))[0] == "std.registry"
                       else "its id offered before" if u in offered
                       else "its id not a channel of this commit" if _channel(m["mu"]) not in c.allocated()
                       else "no migrateOut read through an admin end" if not self.seen(c, "migrateOut", None, None, e)
                       else "not recorded" if x1 is not None and by_id(x1.get("offers")).get(u) != (e, q) else None)
                if why:
                    self.fail("offer", c, f"offer of {e} through {q}: {why}")
            elif m["p"] == "consent":
                self.met["consent"] += 1
                why = ("not a migration end" if q not in mig
                       else "no such offer read there" if not self.seen(c, "offer", q, u, e)
                       else "not recorded" if x1 is not None and by_id(x1.get("consents")).get(u) != (e, q) else None)
                if why:
                    self.fail("consent", c, f"consent for {e} through {q}: {why}")
            else:
                self.met["moved"] += 1
                why = ("not transferred in this commit" if not any(t == e and over == q for t, over, _ in c.transfers)
                       else "not offered in the view" if offered.get(u) != (e, q)
                       else "no such consent read there" if not self.seen(c, "consent", q, u, e) else None)
                if why:
                    self.fail("moved", c, f"moved {e} through {q}: {why}")
        for e, q, _ in c.transfers:
            if e not in m0:
                continue
            self.met["member end transferred"] += 1
            who = next((u for u, v in offered.items() if v == (e, q)), None)
            if who is None or not self.seen(c, "consent", q, who, e) \
                    or not any(p == q and m["p"] == "moved" and mu(m) == who and end(m["ep"]) == e for p, m in c.writes):
                self.fail("detach", c, f"the member end {e} transferred over {q} with no offer, consent and moved of one migration")
            if x1 is None:
                continue
            left = [w for w, has in (
                ("an alias", e in table(x1).values()), ("a member record", e in ends(x1.get("members"))),
                ("an admin end", e in ends(x1.get("admins"))), ("a forward", any(v[0] == e for v in forwards(x1).values())),
                ("accepted work", any(end(w["via"]) == e for w in (x1.get("work") or []) + (x1.get("answers") or []))),
                ("a description", any(n in (x1.get("desc") or {}) for n, g in table(x0).items() if g == e))) if has]
            if left:
                self.fail("detach", c, f"the member end {e} transferred and the registry keeps {', '.join(left)} of it")


def _channel(m: Any) -> str | None:
    e = end({"chan": m, "sign": "+"})
    return e[:-1] if e else None
