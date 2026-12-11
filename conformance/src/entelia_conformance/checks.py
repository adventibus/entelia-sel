"""Contract checkers over a committed history (docs/spec/programs.md §15). Each takes the states
after every journal prefix ``J≤0 … J≤L`` (``history``) and returns the violations found. They check
what the SEL contracts say about committed data and ownership, on the retained history; they do not
replace the Engine oracle, which checks the history against the DEM.

- ``tool_records`` (SEL4 T1–T3): per Tool executor, an entry per ``(c̄, κ)``; entries are never
  removed; ``done`` and ``uncertain`` never change; an intent keeps its request; a non-repeatable
  operation enters the record as an intent, never directly as done (H_NR's precondition);
- ``ingress`` (SEL7.3 I0–I4): per User executor, a request's key is never removed, its digest and
  requester never change, its status only advances (accepted → dispatched → done), a done answer
  never changes; a new entry is recorded for its requester only with ``Allow`` and as the principal
  or under a delegation recorded before it covering its operation; a delegation is added only with
  the principal's ``delegate`` entry of that commit and never removed; a dispatch is one call
  carrying the accepted request, to an Agent of the session's registry; principal and alias never
  change. Not checked (not in committed data by design): that the assertion verified;
- ``table_granted`` (SEL7 TableGranted): a session registry holds exactly the names its principal
  is allowed, each an end leading to a service of that name (``ui``: the session's own);
- ``member_records`` (SEL5.4, SEL-12): every member a registry records has it as its parent;
- ``acyclic`` (SEL-A, optional): the parent relation has no cycle;
- ``confinement`` (SEL21, SEL-21 on this configuration): no channel joins members of sessions of two
  different principals; every Workspace scope and every Auth binding reachable from a session is
  its principal's.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from entelia_std.protocol import state_of

TOOLS = {"std.model", "std.workspace", "std.sandbox", "std.mcp", "std.auth", "std.ui"}
NONREPEATABLE = {("std.sandbox", "run")}
ORDER = {"accepted": 0, "dispatched": 1, "done": 2}


class Snapshot:
    def __init__(self, raw: dict) -> None:
        self.states: dict[str, tuple[str, Any]] = {}
        for cre, e in raw["executors"].items():
            s = state_of(e["data"])
            if s is not None:
                self.states[cre] = s
        self.channels = raw["channels"]

    def of(self, t: str) -> dict[str, Any]:
        return {c: s for c, (ty, s) in self.states.items() if ty == t}

    def owner(self, ref: dict) -> str | None:
        c = self.channels.get(key(ref["chan"]))
        return c[ref["sign"]]["owner"] if c else None

    def peer(self, ref: dict) -> str | None:
        """The owner of the dual of the end ``ref`` names."""
        c = self.channels.get(key(ref["chan"]))
        return c["-" if ref["sign"] == "+" else "+"]["owner"] if c else None


def key(chan: dict) -> str:
    if "init" in chan:
        return f"init:{chan['init']}"
    x, n, i = chan["alloc"]
    return f"alloc:{x}:{n}:{i}"


def history(get: Callable[[int], dict], length: int) -> list[Snapshot]:
    """The states after each prefix; ``get(i)`` is ``GET /v1/admin/snapshot?prefix=i``."""
    return [Snapshot(get(i)) for i in range(length + 1)]


def _k(e: dict) -> str:
    return json.dumps([e["via"], e["key"]], sort_keys=True)


def tool_records(h: list[Snapshot]) -> list[str]:
    bad = []
    for i in range(1, len(h)):
        for cre, (t, after) in h[i].states.items():
            if t not in TOOLS:
                continue
            now = {}
            for e in after["record"]:
                if _k(e) in now:
                    bad.append(f"J≤{i} {cre}: two entries for {_k(e)}")
                now[_k(e)] = e
            before = h[i - 1].states.get(cre)
            old = {_k(e): e for e in before[1]["record"]} if before else {}
            for k, e in old.items():
                n = now.get(k)
                if n is None:
                    bad.append(f"J≤{i} {cre}: entry {k} removed")
                elif e["st"] in ("done", "uncertain") and n != e:
                    bad.append(f"J≤{i} {cre}: a {e['st']} entry {k} changed")
                elif e["req"] != n["req"]:
                    bad.append(f"J≤{i} {cre}: the request of {k} changed")
            for k, n in now.items():
                if k not in old and (t, n["req"].get("op")) in NONREPEATABLE and n["st"] != "intent":
                    bad.append(f"J≤{i} {cre}: non-repeatable {k} entered as {n['st']}, not as an intent")
    return bad


def ingress(h: list[Snapshot], allow: Callable[[str, str], bool]) -> list[str]:
    """I0–I4 on the committed record of every User executor ``U``. Admission itself (the
    assertion's verification, ``Auth(k)``) is not in committed data by design — the assertion is
    never committed — so it is shown by the negative e2e tests; what is checked here is every
    recorded decision against the policy and the recorded delegations, and every dispatch against
    its acceptance and its target."""
    bad = []
    for i in range(1, len(h)):
        s = h[i]
        for cre, after in s.of("std.session").items():
            before = h[i - 1].states.get(cre)
            if before is None:
                continue
            b = before[1]
            if (b["principal"], b["alias"]) != (after["principal"], after["alias"]):
                bad.append(f"J≤{i} {cre}: principal or alias changed")  # I4
            new_del = [d for d in after["delegations"] if d not in b["delegations"]]
            if b["delegations"] != after["delegations"][:len(b["delegations"])]:
                bad.append(f"J≤{i} {cre}: a delegation removed or changed")
            for k, r in b["requests"].items():
                n = after["requests"].get(k)
                if n is None:
                    bad.append(f"J≤{i} {cre}: request {k} removed")  # I0
                    continue
                if n["digest"] != r["digest"] or n.get("by") != r.get("by"):
                    bad.append(f"J≤{i} {cre}: request {k} changed")
                if ORDER[n["status"]] < ORDER[r["status"]]:
                    bad.append(f"J≤{i} {cre}: request {k} went back from {r['status']} to {n['status']}")
                if r["status"] == "done" and n["out"] != r["out"]:
                    bad.append(f"J≤{i} {cre}: the answer of {k} changed")
                if r["status"] == "accepted" and n["status"] == "dispatched":  # I1
                    bad += _dispatch(s, i, cre, after, k, n)
            for k, n in after["requests"].items():
                if k in b["requests"]:
                    continue
                if n["status"] == "dispatched":  # I1: acceptance and dispatch in one commit
                    bad += _dispatch(s, i, cre, after, k, n)
                u, op = n.get("by"), n.get("op")  # BoundAuthorized's recorded decision
                if not allow(u, f"session:{op}"):
                    bad.append(f"J≤{i} {cre}: request {k} of {u} recorded without Allow")
                if u != after["principal"] and not any(d == u and op in sc for d, sc in b["delegations"]):
                    bad.append(f"J≤{i} {cre}: request {k} of {u}, neither the principal nor delegated for {op}")
            for d in new_del:  # I4: only by the principal's delegate request admitted in this commit
                if not any(k not in b["requests"] and n.get("op") == "delegate" and n.get("by") == after["principal"]
                           for k, n in after["requests"].items()):
                    bad.append(f"J≤{i} {cre}: delegation {d} added without the principal's request")
    return bad


def _dispatch(s: Snapshot, i: int, cre: str, x: dict, k: str, r: dict) -> list[str]:
    """I1 and effect correspondence: the dispatch is the call for ``k`` carrying the accepted
    request, to an Agent whose environment is an end to this session's registry ``R``."""
    calls = [c for c in x["calls"] if c.get("request") == k]
    if len(calls) != 1 or calls[0]["req"] != {"op": "task", "text": r["text"]}:
        return [f"J≤{i} {cre}: dispatch of {k} is not one call carrying the accepted request"]
    agent = s.peer(calls[0]["via"])
    env = s.states.get(agent, ("", {}))[1].get("env") if agent in s.states else None
    reg = s.peer(x["r"]) if x["r"] else None
    if s.states.get(agent, ("",))[0] != "std.agent" or not isinstance(env, dict) \
            or s.peer(env.get("endpoint", {"chan": {}, "sign": "+"})) != reg:
        return [f"J≤{i} {cre}: dispatch of {k} not to an Agent of this session's registry"]
    return []


def sessions(s: Snapshot) -> dict[str, str]:
    """Executor → principal, for the members of every session: ``U``, its registry, its User
    Interaction service, its Sandbox (the registry's ``sandbox`` entry leads to it) and the Agents
    whose environment is an end to that registry."""
    member: dict[str, str] = {}
    for u, x in s.of("std.session").items():
        member[u] = x["principal"]
        for ref in (x["r"], x["ui"]):
            peer = s.peer(ref) if ref else None
            if peer is not None:
                member[peer] = x["principal"]
        r = s.peer(x["r"]) if x["r"] else None
        for name, end, _ in (s.states[r][1].get("D", []) if r in s.states else []):
            sandbox = s.peer(end) if name == "sandbox" else None
            if sandbox is not None and s.states.get(sandbox, ("",))[0] == "std.sandbox":
                member[sandbox] = x["principal"]
    for a, x in s.of("std.agent").items():
        env = x["env"].get("endpoint") if isinstance(x["env"], dict) else None
        peer = s.peer(env) if env else None
        if peer in member and s.states.get(peer, ("",))[0] == "std.registry":
            member[a] = member[peer]
    return member


SERVICE_TYPES = {"model": "std.model", "workspace": "std.workspace", "sandbox": "std.sandbox",
                 "mcp": "std.mcp", "auth": "std.auth", "ui": "std.ui"}


def table_granted(h: list[Snapshot], allow: Callable[[str, str], bool]) -> list[str]:
    """TableGranted (SEL7): a session registry's names are exactly those its principal is allowed
    (sound and complete), and each entry is an end the registry owns whose other end is held by a
    service of that name's type; ``ui`` is the session's own User Interaction service. That the
    Workspace and Auth ends are the principal's is ``confinement``'s."""
    bad = []
    for i, s in enumerate(h):
        for u, x in s.of("std.session").items():
            r = s.peer(x["r"]) if x["r"] else None
            if r is None or r not in s.states:
                continue
            table = s.states[r][1]["D"]
            names = [name for name, _, _ in table]
            want = [n for n in SERVICE_TYPES if allow(x["principal"], "use:" + n)]
            for name in names:
                if name not in want:
                    bad.append(f"J≤{i} {r}: name {name!r} not allowed to {x['principal']}")
            for name in want:
                if name not in names:
                    bad.append(f"J≤{i} {r}: allowed name {name!r} missing for {x['principal']}")
            for name, end, _ in table:
                if s.owner(end) != r:
                    continue  # given up in this commit
                holder = s.peer(end)
                if s.states.get(holder, ("",))[0] != SERVICE_TYPES.get(name) \
                        or (name == "ui" and holder != (s.peer(x["ui"]) if x["ui"] else None)):
                    bad.append(f"J≤{i} {r}: entry {name!r} does not lead to the session's {name} service")
    return bad


def confinement(h: list[Snapshot]) -> list[str]:
    bad = []
    for i, s in enumerate(h):
        member = sessions(s)
        for name, c in s.channels.items():
            a, b = member.get(c["+"]["owner"]), member.get(c["-"]["owner"])
            if a is not None and b is not None and a != b:
                bad.append(f"J≤{i} channel {name} joins sessions of {a} and {b}")
        for _, x in s.of("std.workspace").items():
            for ref, prefix, _ in x["scopes"]:
                p = member.get(s.peer(ref))
                if p is not None and not (prefix == f"/users/{p}" or prefix.startswith(f"/users/{p}/")):
                    bad.append(f"J≤{i} scope {prefix} reachable from {p}'s session")
        for _, x in s.of("std.auth").items():
            for ref, principal in x["bound"]:
                p = member.get(s.peer(ref))
                if p is not None and p != principal:
                    bad.append(f"J≤{i} an Auth end bound to {principal} held in {p}'s session")
    return bad


def member_records(h: list[Snapshot]) -> list[str]:
    """SEL-12 on this configuration (standard members keep their environment end): every recorded
    member end ``ē`` of a registry ``r`` is owned by ``r``, and the owner of its dual ``d`` has
    ``Endpoint(d)`` as its RegistryRef: ``parent(a) = r``."""
    bad = []
    for i, s in enumerate(h):
        for r, x in s.of("std.registry").items():
            for e in x["members"]:
                if s.owner(e) != r:
                    continue  # given up in this commit; dropped by the registry's next commit
                d = {"chan": e["chan"], "sign": "-" if e["sign"] == "+" else "+"}
                a = s.peer(e)
                env = s.states.get(a, ("", {}))[1].get("env") if a in s.states else None
                if env != {"endpoint": d}:
                    bad.append(f"J≤{i} {r}: member {key(e['chan'])} is not a member: {a} has {env}")
    return bad


def acyclic(h: list[Snapshot]) -> list[str]:
    """SEL-A (optional, SEL5.6) on the retained history: the parent relation — an executor whose
    RegistryRef is ``Endpoint(d)`` has the owner of ``d̄`` as parent — has no cycle at any state."""
    bad = []
    for i, s in enumerate(h):
        parent = {}
        for c, (_, x) in s.states.items():
            env = x.get("env") if isinstance(x, dict) else None
            d = env.get("endpoint") if isinstance(env, dict) else None
            p = s.peer(d) if isinstance(d, dict) and "chan" in d else None
            if p is not None and p != c:
                parent[c] = p
        for start in parent:
            seen, c = set(), start
            while c in parent and c not in seen:
                seen.add(c)
                c = parent[c]
            if c == start:
                bad.append(f"J≤{i} a parent cycle through {start}")
                break
    return bad


def all_checks(h: list[Snapshot], allow: Callable[[str, str], bool]) -> list[str]:
    return tool_records(h) + ingress(h, allow) + table_granted(h, allow) + confinement(h) + member_records(h) + acyclic(h)
