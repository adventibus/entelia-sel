"""External effects across restore (docs/spec/proposals/external-effects.md §4, SEL4 H_NR and H_F_T):
a pool's effect ledger held against the committed history, the services' own logs and the
Engine's commit outcomes. Written from the specification, not from the ledger's code: it reads the
file's two tables itself and canonicalizes JSON by itself.

Each violation is tagged ``[effects/<rule>]``:

- ``unreserved``: a call invoked without a reservation. From the history: a Tool's answer to an
  external operation (an entry that becomes ``done``, or ``uncertain``) whose ``(tool, end, κ)`` has
  no row of that very request; a ``done`` one needs an attempt. From the services' logs: an
  execution whose ``call_id`` has no row, or no attempt;
- ``identity``: a row's ``call_id`` is not the hash of its identity and the entry's request, or two
  rows have one identity, or a row is of the entry's call with its numbers written otherwise (equal
  numbers are one value: programs.md §19);
- ``repeated``: a ``nonrepeatable`` call with a second attempt, or executed twice by its service; a
  ``deduplicated`` one attempted past its ``dedup_ttl_ms``; more executions than attempts; attempts
  after an ``uncertain`` was told;
- ``unauthorized-resolution``: a resolution in the ledger that no Agent of the history committed, or
  one an Agent committed with no request of a session's User executor behind it by the same user,
  with the same disposition, allowed to resolve; or a disposition on no accepted basis (C-a, tool.md §5). A
  resolution the Tool recorded itself on its backend's answer (``reconcile``) is decided by nobody, and is not judged so;
- ``unfounded-abandoned``: a call reported abandoned (or its intent rolled back) whose commits the
  Engine does not say were rolled back.

**Boundary.** A history after a restore is the retained one: a resolution decided in the part
removed has no Agent state left. ``restored`` says so, and such a resolution is then not judged. A ledger
that was pruned has no row for what was removed: ``unreserved`` is then checked on the services'
logs alone. A ledger recovered over a ``gap`` has none for what was made after its backup: the calls
``lost`` names, and no others, are then not judged."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from .checks import resolution

# the operations that invoke something outside, by Tool type, with the request fields that are not
# part of the call's identity (a credential reference may be renewed between two deliveries)
EXTERNAL = {
    "std.workspace": ({"write", "delete", "mkdir", "move", "edit", "write_part", "write_end", "write_cancel", "cancel_upload"},
                      ()),  # reads change nothing; ``attach`` and the other local operations call no backend
    "std.sandbox": ({"run", "start", "poll", "cancel", "dispose"}, ()),
    "std.mcp": ({"list", "invoke"}, ("cred",)),
    "std.auth": ({"acquireCredential", "resolveAuthorization", "refreshCredential", "revoke"}, ()),
}
# what may ground each disposition (tool.md §5): a passed deadline or a gone process is a fence, never a basis
BASES = {"not_happened": {"reconciled", "never_started", "no_effect", "inspected"}, "happened": {"reconciled", "statement"},
         "superseded": {"superseded"}}


def canonical(v: Any) -> str:
    """RFC 8785 for the values committed here: no floating-point number is among them."""
    if isinstance(v, dict):
        keys = sorted(v, key=lambda k: k.encode("utf-16-be", "surrogatepass"))
        return "{" + ",".join(f"{canonical(k)}:{canonical(v[k])}" for k in keys) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(map(canonical, v)) + "]"
    if isinstance(v, float) and not v.is_integer():
        raise ValueError("a fraction: canonical form not implemented in the checker")
    return json.dumps(int(v) if isinstance(v, float) else v, ensure_ascii=False)


def by_value(v: Any) -> Any:
    """``v`` with equal numbers in one form (programs.md §19): an integer the codec holds, or
    ``{"$number": "<digits>e<power>"}``, its digits without zeros at either end."""
    if isinstance(v, list):
        return [by_value(x) for x in v]
    if not isinstance(v, dict):
        return v
    if list(v) != ["$number"]:
        return {k: by_value(x) for k, x in v.items()}
    digits, _, power = v["$number"].lower().partition("e")
    whole, _, fraction = digits.partition(".")
    n, e = int(whole + fraction), int(power or 0) - len(fraction)
    while n and n % 10 == 0:
        n, e = n // 10, e + 1
    if n == 0:
        return 0
    if 0 <= e <= 20 and -(2**64) <= n * 10**e < 2**64:
        return n * 10**e
    return {"$number": f"{n}e{e}"}


def digest(v: Any) -> str:
    return hashlib.sha256(canonical(by_value(v)).encode("utf-8", "surrogatepass")).hexdigest()


def as_written(v: Any) -> str:
    return hashlib.sha256(canonical(v).encode("utf-8", "surrogatepass")).hexdigest()


def dump(path: Any) -> dict:
    """The ledger file's rows with their attempts, and whether it was ever pruned."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = {}
        for call_id, class_, state, doc in db.execute("SELECT call_id, class, state, doc FROM reservations"):
            rows[call_id] = {**json.loads(doc), "call_id": call_id, "class": class_, "state": state, "attempts": []}
        for call_id, at in db.execute("SELECT call_id, at FROM attempts ORDER BY call_id, n"):
            rows[call_id]["attempts"].append({"at": at})
        pruned = db.execute("SELECT count(*) FROM log WHERE kind = 'pruned'").fetchone()[0] > 0
        gaps = json.loads(db.execute("SELECT doc FROM meta").fetchone()[0])["gaps"]
    finally:
        db.close()
    return {"rows": rows, "pruned": pruned, "gaps": gaps}


def _where(tool: str, end: Any, key: Any) -> str:
    return canonical([tool, end, key])


def ledger(d: dict, h: Sequence[Any], allow: Callable[[str, str], bool], executed: Iterable[str] = (),
           outcome: Callable[[int, int], str] | None = None, restored: bool = False,
           abandoned: Iterable[str] = (), lost: Iterable[dict] = ()) -> list[str]:
    """Every rule. ``d``: ``dump``; ``h``: the history (``checks.history``); ``executed``: the
    ``call_id`` of every execution the external services logged; ``outcome(x, n)``: the Engine's
    status of a commit; ``abandoned``: the calls the operator's report called abandoned; ``lost``: the
    rows of the calls known to have been made in the time of a recorded gap."""
    bad: list[str] = []

    def fail(tag: str, text: str) -> None:
        bad.append(f"[effects/{tag}] {text}")

    rows = d["rows"]
    lost = {r["call_id"]: _where(r["identity"]["tool"], r["identity"]["end"], r["identity"]["key"])
            for r in lost} if d.get("gaps") else {}
    at: dict[str, dict] = {}
    for cid, r in rows.items():
        i = r["identity"]
        same = _where(i["tool"], i["end"], i["key"])
        for other in (o for o in [at.get(same)] if o is not None):
            if (other["identity"], other["req"]["digest"]) == (i, r["req"]["digest"]):
                fail("identity", f"{cid} and {other['call_id']} are one call")
        at.setdefault(same, r)
    by_request = {(_where(r["identity"]["tool"], r["identity"]["end"], r["identity"]["key"]), r["req"]["digest"]): r
                  for r in rows.values()}

    # ---- unreserved, identity --------------------------------------------------------------------
    executed = Counter(executed)
    for cid in executed:
        if cid not in lost and (cid not in rows or not rows[cid]["attempts"]):
            fail("unreserved", f"a service executed {cid}, which was never reserved")
    seen: set = set()
    for j in range(len(h)):
        for cre, (t, s) in h[j].states.items():
            if t not in EXTERNAL or s.get("effect") == "read":
                continue
            ops, left_out = EXTERNAL[t]
            if t == "std.sandbox" and (s.get("format") or 0) >= 8:
                ops = ops - {"poll"}        # from format 8 a poll reads the committed record (sandbox.md II §9 change 5)
            for e in s.get("record", []):
                if e["req"].get("op") not in ops or e["st"] == "intent":
                    continue
                req = {k: v for k, v in e["req"].items() if k not in left_out}
                mark = (cre, canonical([e["via"], e["key"]]), e["st"])
                if mark in seen:
                    continue
                seen.add(mark)
                r = by_request.get((_where(cre, e["via"], e["key"]), digest(req)))
                if r is None and any((_where(cre, e["via"], e["key"]), as_written(x)) in by_request for x in (e["req"], req)):
                    fail("identity", f"J≤{j} {cre}: {e['key']} is reserved by how its numbers are written, not by value")
                    continue
                was = (cre, canonical([e["via"], e["key"]]), "uncertain") in seen
                said = resolution(e.get("out")) if e["st"] == "done" and was else None
                if said is not None and r is not None and (r.get("resolution") or {}).get("disposition") == said:
                    continue  # settled as the ledger says, whether it had started or not
                if said is not None and r is not None:
                    fail("unauthorized-resolution", f"J≤{j} {cre}: {e['key']} settled as {said}, which the ledger does not say")
                if r is None or e["st"] == "done" and not r["attempts"]:
                    if not d["pruned"] and _where(cre, e["via"], e["key"]) not in lost.values():
                        fail("unreserved", f"J≤{j} {cre}: {e['req']['op']} {e['key']} {e['st']}, never reserved")
                elif digest({**r["identity"], "req": req}) != r["call_id"] or e.get("call_id") not in (None, r["call_id"]):
                    fail("identity", f"J≤{j} {cre}: {e['key']} is not the call {r['call_id']}")

    # ---- repeated -----------------------------------------------------------------------------------
    for cid, r in rows.items():
        n = len(r["attempts"])
        if r["class"] == "nonrepeatable" and (n > 1 or executed[cid] > 1):
            fail("repeated", f"nonrepeatable {cid}: {n} attempts, {executed[cid]} executions")
        if executed[cid] > max(n, 1):
            fail("repeated", f"{cid}: {executed[cid]} executions of {n} attempts")
        ttl = (r.get("limits") or {}).get("dedup_ttl_ms")
        if r["class"] == "deduplicated" and any(ttl is None or a["at"] - r["attempts"][0]["at"] > ttl for a in r["attempts"][1:]):
            fail("repeated", f"deduplicated {cid} sent again past what its service recognizes")

    # ---- unauthorized-resolution ------------------------------------------------------------------------
    decided: dict[str, dict] = {}
    brief: set[str] = set()  # those first seen in the history after the Agent dropped their texts
    asked: set = set()
    for j in range(len(h)):
        for s in (*h[j].of("std.agent").values(), *h[j].of("std.session").values()):
            for x in s.get("resolutions", []):
                if x.get("resolution") and x["call_id"] not in decided:
                    decided[x["call_id"]] = x["resolution"]
                    if x["st"] in ("acked", "refused"):  # its texts are dropped once the ledger was told
                        brief.add(x["call_id"])
        for s in h[j].of("std.session").values():
            for r in (s.get("requests") or {}).values():
                if r.get("op") == "resolve" and isinstance(r.get("resolve"), dict):
                    may = allow(r["by"], "session:resolve") and (r["by"] == s["principal"] or any(
                        u == r["by"] and "resolve" in scope for u, scope in s.get("delegations", [])))
                    if may:
                        asked.add((r["resolve"].get("call_id"), r["resolve"].get("disposition"), r["by"]))
    told = {cid: r["resolution"] for cid, r in rows.items() if r.get("resolution")}
    for cid, x in {**decided, **told}.items():
        if cid not in decided and x.get("basis") == "reconciled" and x.get("resolution_id") == "reconcile:" + cid \
                and x.get("by") == rows[cid]["identity"]["tool"]:
            continue                        # recorded by the Tool itself on its backend's answer (``reconcile``): nobody decided it
        given = {k: v for k, v in x.items() if k not in ("evidence", "note")} if cid in brief else x
        if cid in told and decided.get(cid) != given:
            if cid in decided or not restored:
                fail("unauthorized-resolution", f"{cid}: the ledger's resolution is not one an Agent committed")
            continue
        if (cid, x.get("disposition"), x.get("by")) not in asked and not restored:
            fail("unauthorized-resolution", f"{cid}: no request of {x.get('by')}, allowed to, resolves it {x.get('disposition')}")
        if x.get("basis") not in BASES.get(x.get("disposition"), ()):
            fail("unauthorized-resolution", f"{cid}: {x.get('disposition')} on the basis {x.get('basis')!r}")

    # ---- unfounded-abandoned ----------------------------------------------------------------------------------
    claimed = {cid for cid, r in rows.items() if (r.get("provenance") or {}).get("intent") == "rolled_back"} | set(abandoned)
    if outcome is not None:
        for cid in claimed:
            r = rows.get(cid)
            if r is None or not any(outcome(x, n) == "rolled_back" for x, n in r["intents"] if x is not None and n is not None):
                fail("unfounded-abandoned", f"{cid} called abandoned; the Engine does not say its intent was rolled back")
    return bad
