"""Contract checkers over a committed history (docs/spec/programs.md §15). Each takes the states
after every journal prefix ``J≤0 … J≤L`` (``history``) and returns the violations found. They check
what the SEL contracts say about committed data and ownership, on the retained history; they do not
replace the Engine oracle, which checks the history against the DEM.

- ``tool_records`` (SEL4 T1–T3): per Tool executor, an entry per ``(c̄, κ)``; entries are never
  removed; ``done`` and ``uncertain`` never change; an intent keeps its request; a non-repeatable
  operation enters the record as an intent, never directly as done (H_NR's precondition);
- ``ingress`` (SEL7.3 I0–I4): per User executor, a request's key is never removed, its digest and
  requester never change, its status only advances (accepted → deriving → ready → dispatched → done), a done answer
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
import sqlite3
import zlib
from collections import OrderedDict
from collections.abc import Sequence
from typing import Any, Callable

from entelia_std.protocol import state_of

TOOLS = {"std.model", "std.workspace", "std.sandbox", "std.mcp", "std.auth", "std.ui"}
NONREPEATABLE = {("std.sandbox", "run")}
ORDER = {"accepted": 0, "deriving": 1, "ready": 2, "reading": 2, "dispatched": 3, "done": 4}  # reading: ready, its settings being read


class Snapshot:
    def __init__(self, raw: dict) -> None:
        self.states: dict[str, tuple[str, Any]] = {}
        self.data: dict[str, list] = {cre: e["data"] for cre, e in raw["executors"].items()}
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


class Spilled(Sequence):
    """A sequence kept on disk, read back one item at a time: each item is stored as compressed
    JSON in a private temporary SQLite file and rebuilt by ``make`` on reading, with the last few
    kept. The checks walk a history in order, an item and the one before it, so a long history is
    checked in memory bounded by a few items, not by its length."""

    def __init__(self, make: Callable[[Any], Any] = lambda raw: raw, keep: int = 8) -> None:
        self._make, self._keep, self._n = make, keep, 0
        self._db = sqlite3.connect("")  # "": a temporary file, removed when closed
        self._db.execute("CREATE TABLE item (i INTEGER PRIMARY KEY, raw BLOB NOT NULL)")
        self._kept: OrderedDict[int, Any] = OrderedDict()

    def append(self, raw: Any) -> None:
        self._db.execute("INSERT INTO item VALUES (?, ?)", (self._n, zlib.compress(json.dumps(raw).encode(), 1)))
        self._n += 1

    def __len__(self) -> int:
        return self._n

    def __getitem__(self, i: Any) -> Any:
        if isinstance(i, slice):
            return [self[k] for k in range(*i.indices(self._n))]
        i = i + self._n if i < 0 else i
        if not 0 <= i < self._n:
            raise IndexError(i)
        if i in self._kept:
            self._kept.move_to_end(i)
            return self._kept[i]
        (raw,) = self._db.execute("SELECT raw FROM item WHERE i = ?", (i,)).fetchone()
        item = self._kept[i] = self._make(json.loads(zlib.decompress(raw)))
        if len(self._kept) > self._keep:
            self._kept.popitem(last=False)
        return item


def history(get: Callable[[int], dict], length: int) -> Sequence[Snapshot]:
    """The states after each prefix; ``get(i)`` is ``GET /v1/admin/snapshot?prefix=i``."""
    out = Spilled(Snapshot)
    for i in range(length + 1):
        out.append(get(i))
    return out


def _k(e: dict) -> str:
    return json.dumps([e["via"], e["key"]], sort_keys=True)


def releases(s: Snapshot, ref: dict, below: int) -> int:
    """How many ``release(below)`` messages are buffered on the channel of the end ``ref``."""
    from entelia.wire import Payload
    from entelia_std import protocol as P
    c = s.channels.get(key(ref["chan"]))
    if c is None:
        return 0
    n = 0
    for side in ("+", "-"):
        for m, count in Payload.from_json(c[side]["h"]).items():
            r = P.Release.from_bytes(m)
            if type(r) is P.Release and r.below == below:
                n += count
    return n


def _below(e: dict, low: dict) -> bool:
    k = e["key"]
    return isinstance(k, int) and not isinstance(k, bool) and k < low.get(json.dumps(e["via"], sort_keys=True), 0)


def tool_records(h: list[Snapshot]) -> list[str]:
    """SEL4 T0′ (tool-record-release.md) and T0: ``low`` per caller end never decreases and rises
    only by reading a ``release`` of exactly the new bound through that end; a ``done`` entry goes
    only below its end's ``low``; an ``intent`` or ``uncertain`` entry never goes (T0: a release ends
    no responsibility for an unsettled invocation); no entry is created below ``low``; a ``done`` or
    ``uncertain`` entry never changes, nor any entry's request; a non-repeatable entry starts as an
    intent. Each violation is tagged ``[tool/<rule>]``."""
    bad = []

    def fail(tag: str, text: str) -> None:
        bad.append(f"[tool/{tag}] {text}")

    for i in range(1, len(h)):
        for cre, (t, after) in h[i].states.items():
            if t not in TOOLS:
                continue
            now = {}
            for e in after["record"]:
                if _k(e) in now:
                    fail("duplicate", f"J≤{i} {cre}: two entries for {_k(e)}")
                now[_k(e)] = e
            before = h[i - 1].states.get(cre)
            old = {_k(e): e for e in before[1]["record"]} if before else {}
            low = {json.dumps(v, sort_keys=True): b for v, b in after.get("low", [])}
            low0 = {json.dumps(v, sort_keys=True): b for v, b in (before[1].get("low", []) if before else [])}
            for v, b in low.items():
                b0 = low0.get(v, 0)
                if b < b0:
                    fail("low-decreased", f"J≤{i} {cre}: low of {v} decreased {b0} → {b}")
                elif b > b0:
                    ref = json.loads(v)
                    if not (releases(h[i - 1], ref, b) > releases(h[i], ref, b)):
                        fail("low-unread", f"J≤{i} {cre}: low of {v} raised to {b} without reading release({b})")
            if any(v not in low for v in low0):
                fail("low-removed", f"J≤{i} {cre}: a low removed")
            if before and before[1].get("effect") != after.get("effect"):
                fail("effect-changed", f"J≤{i} {cre}: its effect class changed")  # SEL4: one class, fixed
            for k, e in old.items():
                n = now.get(k)
                if n is None:
                    if not _below(e, low):
                        fail("entry-removed", f"J≤{i} {cre}: entry {k} removed")
                    elif e["st"] != "done":
                        fail("unsettled-removed", f"J≤{i} {cre}: an {e['st']} entry {k} removed by a release (T0)")
                elif e["st"] in ("done", "uncertain") and n != e:
                    fail("entry-changed", f"J≤{i} {cre}: a {e['st']} entry {k} changed")
                elif e["req"] != n["req"]:
                    fail("request-changed", f"J≤{i} {cre}: the request of {k} changed")
            for k, n in now.items():
                if k not in old and _below(n, low):
                    fail("created-below", f"J≤{i} {cre}: entry {k} created below its end's low")
                nr = (t, n["req"].get("op")) in NONREPEATABLE or after.get("effect") == "nonrepeatable"
                if k not in old and nr and n["st"] != "intent":
                    fail("nonrepeatable-start", f"J≤{i} {cre}: non-repeatable {k} entered as {n['st']}, not as an intent")
    return bad


def ingress(h: list[Snapshot], allow: Callable[[str, str], bool]) -> list[str]:
    """I0–I4 (with I0′: settled entries released below a rising watermark) on the committed record
    of every User executor ``U``. Admission itself (the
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
                bad.append(f"[ingress/existing] J≤{i} {cre}: principal or alias changed")  # I4
            new_del = [d for d in after["delegations"] if d not in b["delegations"]]
            if b["delegations"] != after["delegations"][:len(b["delegations"])]:
                bad.append(f"[ingress/existing] J≤{i} {cre}: a delegation removed or changed")
            low0, low = b.get("watermark", 0), after.get("watermark", 0)
            if low < low0:
                bad.append(f"[ingress/existing] J≤{i} {cre}: the watermark fell from {low0} to {low}")  # I0′
            for k, r in b["requests"].items():
                n = after["requests"].get(k)
                if n is None:  # I0′: only a settled entry below a watermark raised in this commit
                    if not (low > low0 and r["status"] == "done" and isinstance(r.get("seq"), int) and r["seq"] < low):
                        bad.append(f"[ingress/entry-removed] J≤{i} {cre}: request {k} removed")  # I0
                    continue
                if n["digest"] != r["digest"] or n.get("by") != r.get("by"):
                    bad.append(f"[ingress/existing] J≤{i} {cre}: request {k} changed")
                if ORDER[n["status"]] < ORDER[r["status"]]:
                    bad.append(f"[ingress/existing] J≤{i} {cre}: request {k} went back from {r['status']} to {n['status']}")
                if r["status"] == "done" and n["out"] != r["out"]:
                    bad.append(f"[ingress/results] J≤{i} {cre}: the answer of {k} changed")
                if r["status"] != "dispatched" and n["status"] == "dispatched":  # I1
                    bad += _tagged("existing", _dispatch(s, i, cre, after, k, n))
            for k, n in after["requests"].items():
                if k in b["requests"]:
                    continue
                if isinstance(n.get("seq"), int) and n["seq"] < low:  # I0′: a released one is never taken again
                    bad.append(f"[ingress/placement] J≤{i} {cre}: request {k} recorded below the watermark")
                if n["status"] == "dispatched":  # I1: acceptance and dispatch in one commit
                    bad += _tagged("existing", _dispatch(s, i, cre, after, k, n))
                u, op = n.get("by"), n.get("op")  # BoundAuthorized's recorded decision
                if not allow(u, f"session:{op}"):
                    bad.append(f"[ingress/existing] J≤{i} {cre}: request {k} of {u} recorded without Allow")
                if u != after["principal"] and not any(d == u and op in sc for d, sc in b["delegations"]):
                    bad.append(f"[ingress/existing] J≤{i} {cre}: request {k} of {u}, neither the principal nor delegated for {op}")
            for c, conv in after.get("conversations", {}).items():  # opened only by its admitted ``open``
                if c in b.get("conversations", {}):
                    continue
                r = after["requests"].get(c)
                if r is None or r["op"] != "open" or r["status"] != "done" or r["out"] != {"ok": {"conversation": c}}:
                    bad.append(f"[ingress/existing] J≤{i} {cre}: conversation {c} opened without its open request")
                else:
                    bad += _tagged("existing", _agent(s, i, cre, after, c, conv["end"]))
            for d in new_del:  # I4: only by the principal's delegate request admitted in this commit
                if not any(k not in b["requests"] and n.get("op") == "delegate" and n.get("by") == after["principal"]
                           for k, n in after["requests"].items()):
                    bad.append(f"[ingress/existing] J≤{i} {cre}: delegation {d} added without the principal's request")
    return bad


def _tagged(tag: str, problems: list[str]) -> list[str]:
    """Prefixes each problem with the ``ingress`` rule it violates (request-identity.md §7)."""
    return [f"[ingress/{tag}] {p}" for p in problems]


def _dispatch(s: Snapshot, i: int, cre: str, x: dict, k: str, r: dict) -> list[str]:
    """I1 and effect correspondence: the dispatch is the call for ``k`` carrying the accepted
    request, to an Agent whose environment is an end to this session's registry ``R``."""
    calls = [c for c in x["calls"] if c.get("request") == k]
    if r["op"] == "file":  # the User API's files: one call, exactly the admitted one, through the
        # session's own scoped Workspace end (so the Workspace's scope bounds it)
        ends = [e for n, e in sorted(x["scoped"].items()) if (x["descs"].get(n) or {}).get("kind") == "workspace"]
        if len(calls) != 1 or calls[0]["req"] != r.get("file") or calls[0]["via"] not in ends[:1]:
            return [f"J≤{i} {cre}: dispatch of {k} is not one call carrying the accepted file request to the session's workspace"]
        return []
    wanted = {"op": r["op"], **({"text": r["text"]} if "text" in r else {})}
    if len(calls) != 1 or calls[0]["req"] != wanted:
        return [f"J≤{i} {cre}: dispatch of {k} is not one call carrying the accepted request"]
    if r["op"] != "task":  # a relayed request: to its own conversation's Agent
        conv = x.get("conversations", {}).get(r.get("conversation"))
        if conv is None or calls[0]["via"] != conv["end"]:
            return [f"J≤{i} {cre}: {r['op']} {k} not sent to its conversation's Agent"]
        return []
    return _agent(s, i, cre, x, k, calls[0]["via"])


def _agent(s: Snapshot, i: int, cre: str, x: dict, k: str, via: dict) -> list[str]:
    """The executor at the other end of ``via`` is of the target type, in this session's registry,
    with the declared initialization."""
    agent = s.peer(via)
    env = s.states.get(agent, ("", {}))[1].get("env") if agent in s.states else None
    reg = s.peer(x["r"]) if x["r"] else None
    if s.states.get(agent, ("",))[0] != x["target"]["type"] or not isinstance(env, dict) \
            or s.peer(env.get("endpoint", {"chan": {}, "sign": "+"})) != reg:
        return [f"J≤{i} {cre}: dispatch of {k} not to a {x['target']['type']} of this session's registry"]
    if s.states[agent][1].get("stream") not in (None, "", f"stream:{x.get('session')}"):
        return [f"J≤{i} {cre}: dispatch of {k} with another session's stream reference"]
    return _declared_init(s, i, agent, x["target"], (x["requests"].get(k) or {}).get("settings") or {})


def _declared_init(s: Snapshot, i: int, agent: str, target: dict, settings: dict | None = None) -> list[str]:
    """The target checked by its own initialization contract (its package's descriptor), not by its
    internal state: the dispatched executor's declared parameters are those the session gave."""
    from entelia import packages
    try:
        desc = packages.descriptor(target["type"])
    except Exception:  # noqa: BLE001 — the type is not installed here: nothing to check against
        return []
    if desc is None:
        return [f"J≤{i} {agent}: dispatched to {target['type']}, which declares no initialization"]
    x = s.states[agent][1]
    params = set(desc.get("params", {}))
    bad = [f"J≤{i} {agent}: initialization parameter {n!r} is not {target['type']}'s"
           for n in [*(target.get("init") or {}), "env", "tools"] if n not in params]
    settings = settings or {}
    for n, v in settings.items():  # the user's settings: only fields the target lets a user set
        if n not in (target.get("overrides") or {}) or n not in params or x.get(n) != v:
            bad.append(f"J≤{i} {agent}: setting {n!r} is not one the target allows, or not given as recorded")
    for n, v in (target.get("init") or {}).items():
        if n in settings:
            continue
        if n == "home" and isinstance(v, str) and isinstance(x.get(n), str) \
                and x[n].startswith(v.rstrip("/") + "/conversations/"):
            continue  # the session gives each conversation its own directory under the target's home
        if n in params and x.get(n) != v:
            bad.append(f"J≤{i} {agent}: initialization parameter {n!r} is {x.get(n)!r}, not the target's {v!r}")
    for n, e in (x.get("tools") or {}).items():
        if s.owner(e) != agent:
            bad.append(f"J≤{i} {agent}: tool {n!r} is not its own end")
    return bad


def service_kinds(s: Snapshot) -> dict[str, dict]:
    """Every Session Provider's service configurations, by name (the definition's, committed)."""
    return {svc["name"]: svc for x in s.of("std.sessions").values() for svc in x["services"]}


def session_members(s: Snapshot, u: str) -> set[str]:
    """The members of the session whose ``U`` is ``u``: ``U``, its registry, the executors made
    for the session (its ``session`` and ``provisioned`` entries lead to them) and the executors
    whose environment is an end to that registry."""
    x = s.states[u][1]
    members = {u}
    r = s.peer(x["r"]) if x.get("r") else None
    if r is None:
        return members
    members.add(r)
    kinds = service_kinds(s)
    for name, end, _ in (s.states[r][1].get("D", []) if r in s.states else []):
        if kinds.get(name, {}).get("kind") in ("session", "provisioned") and s.peer(end) is not None:
            members.add(s.peer(end))
    for a, (_, y) in s.states.items():
        env = y.get("env") if isinstance(y, dict) else None
        d = env.get("endpoint") if isinstance(env, dict) else None
        if isinstance(d, dict) and "chan" in d and s.peer(d) == r:
            members.add(a)
    return members


def sessions(s: Snapshot) -> dict[str, str]:
    """Executor → principal, for the members of every session (``session_members``)."""
    return {a: x["principal"] for u, x in s.of("std.session").items() for a in session_members(s, u)}


def table_granted(h: list[Snapshot], allow: Callable[[str, str], bool]) -> list[str]:
    """SEL7.2 at each session's creation (the commit that makes ``R`` and ``U``; the table may change
    later by its admin's calls): TableGranted — ``R``'s names are exactly the principal's allowed
    ``shared``, ``provisioned`` and ``session`` services, each entry an end ``R`` owns leading to that
    service (a ``shared`` one to the service the Provider's grant leads to, a ``session`` one to a new
    executor of its type); ``Δ_T = Δ_SP`` restricted to them; AdminInitial — ``R``'s admin ends are
    exactly its end of the channel whose other end ``U`` holds; and ``U`` holds the allowed ``scoped``
    services' ends. That the scoped ends are the principal's is ``confinement``'s."""
    bad, seen = [], set()
    for i, s in enumerate(h):
        providers = list(s.of("std.sessions").values())
        for u, x in s.of("std.session").items():
            if u in seen or not providers:
                continue
            r = s.peer(x["r"]) if x["r"] else None
            if r is None or r not in s.states:
                continue
            seen.add(u)
            sp = next((p for p in providers if p["sessions"].get(x["session"], {}).get("principal") == x["principal"]), None)
            if sp is None:
                bad.append(f"J≤{i} {u}: no Session Provider records session {x['session']!r}")
                continue
            # A(u, c, Λ): the decision the Provider recorded at intake (strict: the table is that
            # decision, whatever the policy says now); each recorded name allowed by the policy
            decision = sp["sessions"][x["session"]].get("allowed")
            if decision is None:
                bad.append(f"J≤{i} {u}: the Provider recorded no decision for session {x['session']!r}")
                continue
            if any(not allow(x["principal"], "use:" + n) for n in decision):
                bad.append(f"J≤{i} {u}: the recorded decision {decision} is not the policy's")
            svcs = [v for v in sp["services"] if v["name"] in decision]
            rx = s.states[r][1]
            # U is a member of R (SEL5.4): its environment is its own end whose dual R owns
            env = x.get("env") or {}
            d = env.get("endpoint") if isinstance(env, dict) else None
            if d is None or s.owner(d) != u or s.peer(d) != r:
                bad.append(f"J≤{i} {u}: not a member of its registry {r} (environment {env})")
            table = {name: end for name, end, _ in rx["D"]}
            want = {v["name"]: v for v in svcs if v["kind"] != "scoped"}
            if set(table) != set(want):
                bad.append(f"J≤{i} {r}: names {sorted(table)} are not the allowed {sorted(want)}")
            for name, v in want.items():
                end = table.get(name)
                if end is None:
                    continue
                holder = s.peer(end)
                if s.owner(end) != r:
                    bad.append(f"J≤{i} {r}: entry {name!r} not owned by the registry")
                elif v["kind"] == "shared" and holder != s.peer(sp["grants"][v["grant"]]):
                    bad.append(f"J≤{i} {r}: entry {name!r} does not lead to the granted service")
                elif v["kind"] == "session" and s.states.get(holder, ("",))[0] != v["type"]:
                    bad.append(f"J≤{i} {r}: entry {name!r} does not lead to a {v['type']}")
                elif v["kind"] == "provisioned" and not _joined(s, holder, s.peer(sp["grants"][v["grant"]])):
                    # provenance: the provider the grant leads to made it (it keeps the spawn end)
                    bad.append(f"J≤{i} {r}: entry {name!r} does not lead to a child of the granted provider")
            for name, cl in (x.get("closers") or {}).items():  # U's own end for a configured end call
                v = want.get(name)
                if v is None or v["kind"] != "provisioned" or cl["call"] != v.get("end") \
                        or (cl["st"] == "held" and (s.owner(cl["end"]) != u or s.peer(cl["end"]) != s.peer(table.get(name)))):
                    bad.append(f"J≤{i} {u}: closer {name!r} is not its own end to the provisioned service with its configured call")
            if {n for n, v in want.items() if v.get("end") is not None} != set(x.get("closers") or {}):
                bad.append(f"J≤{i} {u}: closers are not exactly the provisioned services with an end call")
            if rx.get("desc", {}) != {n: sp["descriptions"][n] for n in table if n in sp["descriptions"]}:
                bad.append(f"J≤{i} {r}: descriptions are not the Provider's for its names")
            if len(rx["admins"]) != 1 or s.owner(rx["admins"][0]) != r or s.peer(rx["admins"][0]) != u:
                bad.append(f"J≤{i} {r}: admin ends are not exactly its end toward U (AdminInitial)")
            if set(x["scoped"]) != {v["name"] for v in svcs if v["kind"] == "scoped"} \
                    or any(s.owner(e) != u for e in x["scoped"].values()):
                bad.append(f"J≤{i} {u}: scoped ends are not the allowed scoped services'")
            for v in svcs:  # provenance: a scoped end leads to the service its grant names
                e = x["scoped"].get(v["name"]) if v["kind"] == "scoped" else None
                if e is not None and s.peer(e) != s.peer(sp["grants"][v["grant"]]):
                    bad.append(f"J≤{i} {u}: scoped end {v['name']!r} does not lead to the granted service")
            spc = next(c for c, p in s.of("std.sessions").items() if p is sp)
            members = session_members(s, u)
            if any({c["+"]["owner"], c["-"]["owner"]} & {spc} and {c["+"]["owner"], c["-"]["owner"]} & members
                   for c in s.channels.values()):
                bad.append(f"J≤{i} {spc}: the Session Provider keeps an end toward session {x['session']!r} ({u})")
    for i, s in enumerate(h):  # a failed construction records the ends it leaves with the Provider
        for cre, p in s.of("std.sessions").items():
            for sid, v in p["sessions"].items():
                if v.get("status") == "failed" and "left" not in v:
                    bad.append(f"J≤{i} {cre}: failed session {sid!r} without the record of its ends")
    return bad


def registered_members(h: list[Snapshot]) -> list[str]:
    """SEL5.4 for ``U``: once ``U``'s member notice is sent and ``R`` has read it (nothing left
    unread through ``U``'s end), ``R``'s member record ``M`` holds ``R``'s end of that channel."""
    bad = []
    for i, s in enumerate(h):
        for u, x in s.of("std.session").items():
            d = (x.get("env") or {}).get("endpoint")
            r = s.peer(d) if d else None
            if r not in s.states or x.get("member") != "sent" or _unread(s, d):
                continue
            dual = {"chan": d["chan"], "sign": "-" if d["sign"] == "+" else "+"}
            if dual not in s.states[r][1].get("members", []):
                bad.append(f"J≤{i} {r}: U {u}'s member notice read, not recorded")
    return bad


def _unread(s: Snapshot, d: dict) -> int:
    """Messages written through ``d`` and not yet read."""
    c = s.channels.get(key(d["chan"]))
    return len(c[d["sign"]].get("h", [])) if c else 0


def _joined(s: Snapshot, a: str | None, b: str | None) -> bool:
    """Whether some channel has one end owned by ``a`` and the other by ``b``."""
    return a is not None and b is not None and any(
        {c["+"]["owner"], c["-"]["owner"]} == {a, b} for c in s.channels.values())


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
            for ref, principal, *_ in x["bound"]:  # [end, principal(, resources)]
                p = member.get(s.peer(ref))
                if p is not None and p != principal:
                    bad.append(f"J≤{i} an Auth end bound to {principal} held in {p}'s session")
    return bad


def member_records(h: list[Snapshot]) -> list[str]:
    """SEL-12 on this configuration (standard members keep their environment end while they run):
    every recorded member end ``ē`` of a registry ``r`` is owned by ``r``, and the owner of its dual
    ``d`` has ``Endpoint(d)`` as its RegistryRef: ``parent(a) = r``. A member that ended returned
    ``d`` to ``r`` (an Agent's Ending, C6.5): ``EnvKept`` no longer holds, so SEL-12 claims nothing,
    and the record goes when ``r`` reads the member's ``leave`` (m2)."""
    bad = []
    for i, s in enumerate(h):
        for r, x in s.of("std.registry").items():
            for e in x["members"]:
                if s.owner(e) != r:
                    continue  # given up in this commit; dropped by the registry's next commit
                d = {"chan": e["chan"], "sign": "-" if e["sign"] == "+" else "+"}
                if s.owner(d) == r:  # the member ended and returned its environment end (xfer d d):
                    continue  # outside SEL-12's EnvKept; its leave notice removes the record (m2)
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


_programs: dict[str, Any] = {}


def _program(type_: str) -> Any:
    """An instance of the installed program of ``type_``, or ``None`` (code not installed here)."""
    if type_ not in _programs:
        from entelia import packages
        try:
            _programs[type_] = packages.program(type_)()
        except Exception:  # noqa: BLE001
            _programs[type_] = None
    return _programs[type_]


def declared_contracts(h: list[Snapshot]) -> list[str]:
    """Contract-driven: each program's own declarations, read from its code, on every committed
    state — every declared invariant holds, and every keyed entry's status changes only along a
    path of edges the program's rules declare (a commit may apply several rules). Nothing here is
    specific to a program: a third-party package is checked by what it declares."""
    from entelia.program import NOT_DECODED
    from entelia.rules import ABSENT
    from entelia.wire import Payload
    bad, typed = [], {}
    for i, s in enumerate(h):
        now = {}
        for cre, (t, _) in s.states.items():
            prog = _program(t)
            if prog is None or not hasattr(prog, "_invariants"):
                continue
            raw = json.dumps(s.data[cre], sort_keys=True)
            old = typed.get(cre)
            x = old[2] if old and old[1] == raw else prog.state_of(Payload.from_json(s.data[cre]))
            now[cre] = (t, raw, x)
            if old and old[1] == raw:
                continue
            if x is NOT_DECODED:
                bad.append(f"J≤{i} {cre}: committed data its program {t} does not decode")
                continue
            for name in prog._invariants:
                try:
                    holds = prog.invariant_holds(name, x)
                except Exception as e:  # noqa: BLE001 — a committed state the invariant cannot read
                    holds, name = False, f"{name} ({type(e).__name__}: {e})"
                if not holds:
                    bad.append(f"J≤{i} {cre}: invariant {t}.{name} does not hold")
            if old is None or old[0] != t:
                continue
            for k in prog.keyed:
                before, after = k.statuses(old[2]), k.statuses(x)
                edges = {(a, b) for r in prog._rules for a, b in r.edges(k.field)}
                for key_ in set(before) | set(after):
                    a, b = before.get(key_, ABSENT), after.get(key_, ABSENT)
                    if a != b and not _reachable(edges, a, b, ABSENT):
                        bad.append(f"J≤{i} {cre}: {t}.{k.field}[{key_!r}] {a!r} -> {b!r}, along no declared edges")
        typed = now
    return bad


def _reachable(edges: set, a: Any, b: Any, absent: Any) -> bool:
    """A path of declared edges from ``a`` to ``b`` that passes through ``absent`` only at its ends:
    an entry removed and added again under the same key in one commit is not one entry's move
    (keys are never reused)."""
    seen, todo = {a}, [a]
    while todo:
        c = todo.pop()
        for x, y in edges:
            if x == c and y not in seen:
                if y == b:
                    return True
                if y != absent:
                    seen.add(y)
                    todo.append(y)
    return False


def journal(get: Callable[[int, int], dict], length: int) -> Sequence[dict]:
    """The retained journal's records ``1..length``; ``get(from, limit)`` is
    ``GET /v1/admin/journal`` (a page may be shorter than its limit)."""
    out = Spilled()
    while len(out) < length:
        page = get(len(out) + 1, min(1000, length - len(out)))["records"]
        assert page and page[0]["index"] == len(out) + 1, "the journal pages follow on"
        for r in page:
            out.append(r)
    return out


def capability_flow(h: Sequence[Snapshot], records: Sequence[dict], start: Callable[[Snapshot], tuple[set, set] | None]) -> list[str]:
    """SEL-21's premises over the steps of the retained journal, from the first state ``t0`` where
    ``start`` gives ``(K, H)`` (channel keys, executors): every end of every ``K``-channel owned in
    ``H`` at ``t0``; then, step by step, ``K`` and ``H`` evolve as SEL19 defines them (dup across a
    ``K``-end joins ``K``; a spawn by an ``H``-executor joins ``H``, its channel ``K`` — this
    configuration declares every such spawn protected; a closed channel leaves ``K``), and no step
    transfers an end of a ``K``-channel to an executor outside ``H``. The theorem's conclusion is
    checked after every commit as well, as a check of this checker. The journal is the retained
    one, so every restore went to a state at or after ``t0`` if ``t0`` is in it."""
    return capability_flows(h, records, {"": start})[""]


def capability_flows(h: Sequence[Snapshot], records: Sequence[dict],
                     starts: dict[str, Callable[[Snapshot], tuple[set, set] | None]]) -> dict[str, list[str]]:
    """``capability_flow`` for each of ``starts``, all in one pass over the history."""
    bad: dict[str, list[str]] = {n: [] for n in starts}
    flows: dict[str, tuple[set, set]] = {}  # name → (K, H), from its t0 on
    for i, s in enumerate(h):
        steps = records[i - 1]["steps"] if i > 0 and flows else []
        for name, (K, H) in flows.items():
            for st in steps:
                op = st["op"]
                if op == "spawn" and st["actor"] in H:
                    H.add(st["child"])
                    K.add(key(st["chan"]))
                elif op == "dup" and key(st["via"]["chan"]) in K:
                    K.add(key(st["chan"]))
                elif op == "xfer" and key(st["ep"]["chan"]) in K and st["target"] not in H:
                    bad[name].append(f"J≤{i}: an end of K-channel {key(st['ep']['chan'])} transferred to {st['target']}, outside H")
                elif op == "close":
                    K.discard(key(st["chan"]))
            for c in K:
                ch = s.channels.get(c)
                if ch and (ch["+"]["owner"] not in H or ch["-"]["owner"] not in H):
                    bad[name].append(f"J≤{i} conclusion: K-channel {c} has an end outside H")
        for name, start in starts.items():
            if name in flows:
                continue
            got = start(s)
            if got is None:
                continue
            K, H = flows[name] = (set(got[0]), set(got[1]))
            for c in K:
                ch = s.channels.get(c)
                if ch and (ch["+"]["owner"] not in H or ch["-"]["owner"] not in H):
                    bad[name].append(f"J≤{i} premise: K-channel {c} has an end outside H")
    return bad


def session_flows(h: list[Snapshot], records: list[dict]) -> list[str]:
    """``capability_flow`` for every session on its own, from the commit that creates its ``U``:
    ``H`` its members (``session_members``), ``K`` the channels both of whose ends they own. Two
    sessions of one principal are two segments, each with its own ``K`` and ``H``."""
    us = {u: x["principal"] for s in h for u, x in s.of("std.session").items()}

    def start(u: str) -> Callable[[Snapshot], tuple[set, set] | None]:
        def at(s: Snapshot) -> tuple[set, set] | None:
            if s.states.get(u, ("",))[0] != "std.session":
                return None
            H = session_members(s, u)
            K = {n for n, c in s.channels.items() if c["+"]["owner"] in H and c["-"]["owner"] in H}
            return K, H
        return at
    found = capability_flows(h, records, {u: start(u) for u in sorted(us)})
    return [f"session {u} of {us[u]}: {b}" for u in sorted(us) for b in found[u]]


def all_checks(h: list[Snapshot], allow: Callable[[str, str], bool], records: list[dict] | None = None) -> list[str]:
    out = tool_records(h) + ingress(h, allow) + table_granted(h, allow) + confinement(h) + member_records(h) \
        + acyclic(h) + declared_contracts(h) + registered_members(h)
    if records is not None:
        out += session_flows(h, records)
    return out
