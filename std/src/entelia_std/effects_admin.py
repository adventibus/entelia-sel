"""The operator's side of the effect ledger (docs/operations/restore.md;
docs/spec/proposals/external-effects.md X3, X5–X7, C-b, C-d, C-e).

    entelia-effects <command> --ledger <file> [--engine <url> --admin-token <file> --worker-token <file>] …

- ``init``            a new, empty ledger. Refused once a Tool is bound to one, or has an intent made under one
- ``check``           whether Workers can use it, and why not
- ``effects``         what the ledger's calls did, by provenance; ``--all``, ``--bodies``
- ``fence`` / ``unfence`` / ``drain``   no new effect starts / starts again / none is running
- ``backup``          a copy and its recovery range, only while fenced, after the store's backup
- ``reconcile``       after a restore: each effect's provenance, recorded for the users to be told
- ``recover``         put a ledger back, or make one again, over a gap that is recorded
- ``evidence``        what is known of one call, for whoever resolves it
- ``drop-backup`` / ``prune``   a backup no longer kept / calls that can never be executed again

Nothing here undoes or repeats an effect, or decides a resolution."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from . import decimals, effects, lock, process
from .effects import Ledger, _Txn, chain_head, connect, head_path, now_ms, read_head, row_digest, write_head
from .jcs import jcs, sha256
from .protocol import state_of

AUDIT_DAYS = 90


class Refused(SystemExit):
    """The command did nothing, and says why."""


# ---- the Engine, read by the operator --------------------------------------------------------------------


class Engine:
    def __init__(self, url: str, admin_token: str, worker_token: str | None = None) -> None:
        from entelia.client import AdminClient, EngineClient
        self.admin = AdminClient(url, admin_token)
        self.worker = EngineClient(url, worker_token) if worker_token else None
        self._outcomes: dict[tuple, dict] = {}

    def point(self) -> dict:
        """``{generation, journal_length, horizon}`` now."""
        from entelia.errors import BeyondRetention
        try:
            got, horizon = self.admin.journal(1, 1), 0
        except BeyondRetention as e:
            horizon = e.details["horizon"]
            got = self.admin.journal(horizon + 1, 1)
        return {"generation": got["generation"], "journal_length": got["journal_length"], "horizon": horizon}

    def snapshot(self, prefix: int) -> dict:
        return self.admin.snapshot(prefix)

    def outcome(self, x: int | None, n: int | None) -> dict:
        """``{status, record}`` of the commit ``(x, n)``, remembered for this command."""
        if x is None or n is None:
            return {"status": "unknown", "record": None}
        if (x, n) not in self._outcomes:
            if self.worker is None:
                raise Refused("a commit's outcome is asked with the worker token: give --worker-token")
            o = self.worker.outcome(x, n)
            self._outcomes[x, n] = {"status": o.status, "record": o.record, "generation": o.generation}
        return self._outcomes[x, n]


def tools_of(snapshot: dict) -> dict[str, dict]:
    """Every executor with a Tool record in a snapshot: its state, by executor, each entry with its call's fields
    (``via``, ``key``, ``req``) and the commit of its intent (``x``, ``n``), and the released keys as ``(end, below)``. Others keep something else under that name (a registry: no ``st``). Refused if the system's states are
    of a format this code does not read: nothing is decided from them."""
    out = {}
    for name, e in snapshot["executors"].items():
        s = state_of(e["data"])
        if s is None or not isinstance(s[1], dict):
            continue
        why = lock.unreadable(*s)
        if why:
            raise Refused(lock.told(why))
        record = s[1].get("record") or []
        if s[1].get("ledger_id") or record and all(isinstance(r, dict) and {"job", "st"} <= set(r) for r in record):
            out[name] = {**s[1], "record": [{**r["job"], **r, **dict(zip("xn", r.get("made") or ()))} for r in record],
                         "low": [(json.loads(end), below) for end, below in (s[1].get("low") or {}).items()]}
    return out


def unsettled(tools: dict[str, dict]) -> list[tuple[str, dict]]:
    """Intents of external effects not yet settled, told ``uncertain`` or not: those with a ``call_id``. The
    intent of a ``local`` operation (a question to a person, a binding) has none: it invokes nothing."""
    return [(name, e) for name, s in tools.items() for e in s.get("record", [])
            if e["st"] in ("intent", "uncertain") and e.get("call_id")]


def namespace_of(snapshot: dict) -> str:
    """The namespace the system's Configurator has committed, or ""."""
    for e in snapshot["executors"].values():
        s = state_of(e["data"])
        if s is not None and s[0] == "std.configurator" and s[1].get("namespace"):
            return s[1]["namespace"]
    return ""


def now_of(engine: Engine) -> dict:
    """The current snapshot, with ``generation`` and ``journal_length``."""
    return engine.snapshot(engine.point()["journal_length"])


# ---- making one --------------------------------------------------------------------------------------------


def _empty(path: Path, ledger_id: str, ns: str) -> None:
    db = sqlite3.connect(path, isolation_level=None)
    db.executescript(effects.SCHEMA)
    meta = {"format": effects.FORMAT, "ledger_id": ledger_id, "ns": ns, "created_at": now_ms(), "fence": None, "ranges": [], "gaps": [], "decisions": []}
    db.execute("BEGIN")
    db.execute("INSERT INTO meta VALUES (1, ?)", (jcs(meta),))
    _Txn(db, (0, "")).append("created", "", sha256(meta))
    db.execute("COMMIT")
    db.close()
    os.chmod(path, 0o600)


def create(path: Path, ns: str) -> dict:
    """A new, empty ledger file with its head file. Replaces nothing."""
    if path.exists() or head_path(path).exists():
        raise Refused(f"{path} or its head file exists: nothing is replaced")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.new")
    part.unlink(missing_ok=True)
    ledger_id = "led-" + os.urandom(16).hex()
    _empty(part, ledger_id, ns)
    db = connect(part)
    head = chain_head(db)
    db.close()
    write_head(path, head, None)
    os.link(part, path)  # never over another
    part.unlink()
    return {"ledger_id": ledger_id, "namespace": ns}


def init(path: Path, ns: str | None, snapshot: dict) -> dict:
    """``create`` for the system ``ns`` (by default the namespace its Configurator committed), unless
    something could be missing from an empty ledger."""
    committed, tools = namespace_of(snapshot), tools_of(snapshot)
    if ns and committed and ns != committed:
        raise Refused(f"this system's namespace is {committed}")
    ns = ns or committed
    if not ns:
        raise Refused("the system has no namespace yet: give --namespace")
    lost = unsettled(tools)
    if lost:
        raise Refused(f"{len(lost)} effects are not settled: what became of them is in the ledger that is "
                      "missing. Use recover")
    bound = sorted({s["ledger_id"] for s in tools.values() if s.get("ledger_id")})
    if bound:
        raise Refused(f"Tools are bound to the ledger {bound[0]}, and would refuse a new one. Use recover")
    return create(path, ns)


def opened(path: Path) -> Ledger:
    """The ledger as its own system's (the operator names the file, not the namespace)."""
    try:
        db = connect(path)
        try:
            ns = json.loads(db.execute("SELECT doc FROM meta").fetchone()[0])["ns"]
        finally:
            db.close()
    except (sqlite3.Error, TypeError, KeyError, ValueError) as e:
        raise effects.Unusable("ledger_unavailable", f"{path}: {e}") from None
    return Ledger(path, ns)


# ---- what its calls did (X3, C-d) --------------------------------------------------------------------------


def _together(statuses: list[str], none: str) -> str:
    """What several commits say together. One that was never applied says nothing beside others."""
    told = [s for s in statuses if s != "not_applied"]
    if "applied" in told:
        return "applied"
    if told:
        return "rolled_back" if all(s == "rolled_back" for s in told) else "unknown"
    return none


def provenance(row: dict, engine: Engine) -> dict:
    """The intent, the effect and the result, each on its own evidence: the Engine's outcome of the
    commits the ledger recorded, and the ledger's attempts. A record missing from a Tool's state is
    never read as anything."""
    last = row["attempts"][-1] if row["attempts"] else None
    if row.get("gap"):
        effect = "unknown"
    elif last is None:
        effect = "none"
    elif last["outcome"] not in (None, "lost"):
        effect = last["outcome"]
    else:
        effect = "running" if last["outcome"] is None and process.gone(last["owner"]) is False else "unknown"
    return {"intent": _together([engine.outcome(*c)["status"] for c in row["intents"]], "unknown"),
            "effect": effect,
            "result": _together([engine.outcome(x, n)["status"] for _, x, n in row["results"]], "none")}


def channel(snapshot: dict, end: dict) -> dict | None:
    """The snapshot's entry of the channel an end (``Endpoint.to_json``) names."""
    (kind, parts), = end["chan"].items()
    return snapshot["channels"].get(":".join([kind, *map(str, parts if isinstance(parts, list) else [parts])]))


def acting_for(snapshot: dict) -> dict[str, str]:
    """The executors that act for a session, by executor: its User Session, each target it spawned for a
    conversation (the other side of the conversation's spawn channel), and each subagent made through the session's
    agents provider, by the end chain: the other side of the end an acting Agent keeps for each of its helpers
    (agent.md §5.7, ``helpers[id].end``, the provider's handover end), and so on down to helpers of helpers."""
    out: dict[str, str] = {}
    states = {name: state_of(e["data"]) for name, e in snapshot["executors"].items()}

    def other_side(end: Any) -> str | None:
        ch = channel(snapshot, end) if isinstance(end, dict) and isinstance(end.get("chan"), dict) else None
        return ch["-" if end["sign"] == "+" else "+"]["owner"] if ch is not None else None

    for name, s in states.items():
        if s is None or s[0] != "std.session" or not isinstance(s[1], dict) or not isinstance(s[1].get("session"), str):
            continue
        out[name] = s[1]["session"]
        for c in (s[1].get("conversations") or {}).values():
            if isinstance(c, dict) and (t := other_side(c.get("end"))) is not None:
                out[t] = s[1]["session"]
    todo = list(out)
    while todo:                                 # the helpers' chain: each Agent acting for a session, its helpers
        name = todo.pop()
        s = states.get(name)
        helpers = s[1].get("helpers") if s is not None and isinstance(s[1], dict) else None
        for h in helpers.values() if isinstance(helpers, dict) else ():
            child = other_side(h.get("end")) if isinstance(h, dict) else None
            if child is not None and child not in out:
                out[child] = out[name]
                todo.append(child)
    return out


def session_of(snapshot: dict, acting: dict[str, str], row: dict) -> str | None:
    """The session a call belongs to, by the end it came through (user-api.md §4, agent.md I.6.3): the session of
    whoever holds that end's other side in the present history; None if nobody acting for a session holds it."""
    end = row["identity"]["end"]
    ch = channel(snapshot, end) if isinstance(end, dict) and isinstance(end.get("chan"), dict) else None
    return acting.get(ch["-" if end["sign"] == "+" else "+"]["owner"]) if ch is not None else None


def unresolved(row: dict) -> bool:
    return bool(row["results"]) and row["results"][-1][0] == "uncertain" and row["resolution"] is None


def notable(row: dict, p: dict) -> bool:
    """Abandoned, unknown, its result rolled back, or still uncertain."""
    return p["intent"] != "applied" or p["result"] == "rolled_back" or p["effect"] in ("running", "unknown") or unresolved(row)


def view(row: dict, p: dict | None, bodies: bool = False) -> dict:
    i = row["identity"]
    return {"call_id": row["call_id"], "tool": i["tool"], "op": i["op"], "target": i["target"], "key": i["key"],
            "class": row["class"], "session": (row["provenance"] or {}).get("session", row["origin"]), "request": row["req"].get("shown", {"digest": row["req"]["digest"]}),
            "generation": row["generation"], **(p or {}), "uncertain": unresolved(row), "resolution": row["resolution"],
            "reserved_at": row["reserved_at"], "limits": row["limits"],
            "attempts": [{k: a[k] for k in ("n", "at", "ended", "outcome", "owner")} for a in row["attempts"]],
            "returned": row["result"], **({"body": json.loads(row["body"])} if bodies and row["body"] else {})}


def report(held: Ledger, engine: Engine, all_: bool = False, bodies: bool = False) -> dict:
    rows = [(r, provenance(r, engine)) for r in held.rows()]
    meta, known = held.meta(), {r["call_id"] for r, _ in rows}
    # after a recovery: calls the Tools' states name that no ledger has any more (C-b)
    lost = [{"call_id": e["call_id"], "tool": name, "op": e["req"]["op"], "end": e["via"], "key": e["key"],
             "effect": "unknown"}
            for name, s in (tools_of(now_of(engine)).items() if meta["gaps"] else ())
            for e in s.get("record", []) if e.get("call_id") and e["call_id"] not in known]
    return {"ledger_id": meta["ledger_id"], "generation": engine.point()["generation"], "fence": meta["fence"],
            "gaps": meta["gaps"], "unknown_in_gaps": lost, "effects": [view(r, p, bodies) for r, p in rows if all_ or notable(r, p)]}


def reconcile(held: Ledger, engine: Engine) -> dict:
    """X5 step 5: each call's provenance in the present history, recorded with the generation, and the session it
    is reported to (user-api.md ``effects_abandoned``)."""
    point = engine.point()
    snap = engine.snapshot(point["journal_length"])
    generation, acting = point["generation"], acting_for(snap)
    out = {"generation": generation, "abandoned": [], "unknown": [], "result_rolled_back": [], "uncertain": []}
    for row in held.rows():
        p = {**provenance(row, engine), "session": session_of(snap, acting, row)}
        if p["intent"] != "applied":
            out["abandoned" if p["intent"] == "rolled_back" else "unknown"].append(row["call_id"])
        elif p["result"] == "rolled_back":
            out["result_rolled_back"].append(row["call_id"])
        if unresolved(row):
            out["uncertain"].append(row["call_id"])
        with held._write() as t:
            now = t.row(row["call_id"])
            if now is not None and now["provenance"] != {"generation": generation, **p}:
                now["provenance"] = {"generation": generation, **p}
                if now["generation"] is None:
                    now["generation"] = next((g for c in now["intents"] if (g := engine.outcome(*c).get("generation"))), None)
                t.put("provenance", now)
    return out


# ---- the fence, the drain, the backup set (X5, C-b) ----------------------------------------------------------


def fence(held: Ledger, by: str, reason: str) -> dict:
    with held._write() as t:
        if t.meta["fence"] is None:
            t.meta["fence"] = {"by": by, "reason": reason, "at": now_ms()}
            t.put_meta()
        return t.meta["fence"]


def unfence(held: Ledger, by: str) -> None:
    with held._write() as t:
        if t.meta["fence"] is not None:
            t.meta["decisions"].append({"what": "unfenced", "by": by, "at": now_ms(), "fence": t.meta["fence"]})
            t.meta["fence"] = None
            t.put_meta()


def running(held: Ledger) -> list[dict]:
    """The calls whose invocation has not ended and whose Worker is not proven gone."""
    return [r for r in held.rows() if any(a["outcome"] is None and process.gone(a["owner"]) is not True for a in r["attempts"])]


def drain(held: Ledger, wait_s: float) -> dict:
    """Waits until nothing runs. What is left ``reserved`` then has no end the ledger knows: it is
    listed, and counts as uncertain."""
    if held.meta()["fence"] is None:
        raise Refused("not fenced: new effects would go on starting. Fence first")
    until = time.monotonic() + wait_s
    while (left := running(held)) and time.monotonic() < until:
        time.sleep(0.2)
    return {"drained": not left, "running": [r["call_id"] for r in left],
            "without_an_end": [r["call_id"] for r in held.rows() if r["state"] == "reserved"]}


def range_path(copy: Path) -> Path:
    return Path(f"{copy}.range.json")


def backup(held: Ledger, engine: Engine, dest: Path, by: str) -> dict:
    """A copy of the ledger and its **recovery range**, taken after the store's backup and while
    fenced: it then covers every reservation that backup's history can name. The copy has no head
    file, so it is never usable by being put in place: ``recover`` puts it back."""
    if dest.exists() or range_path(dest).exists():
        raise Refused(f"{dest} exists")
    point = engine.point()
    with held._write() as t:
        if t.meta["fence"] is None:
            raise Refused("not fenced: a reservation could fall between the store's backup and this one")
        entry = {"id": "range-" + os.urandom(8).hex(), "at": now_ms(), "by": by, **point}
        t.meta["ranges"].append(entry)
        t.put_meta()
        head = t.head
    with held._lock:
        source = held._connection()
        source.execute("BEGIN IMMEDIATE")
        try:
            if chain_head(source) != head:
                raise Refused("the ledger changed meanwhile: take it again")
            copy = sqlite3.connect(dest)
            with sqlite3.connect(f"file:{held.path}?mode=ro", uri=True) as reader:
                reader.backup(copy)
            copy.close()
        finally:
            source.execute("ROLLBACK")
    os.chmod(dest, 0o600)
    range_ = {**entry, "ledger_id": held.meta()["ledger_id"], "ns": held.ns, "seq": head[0], "head": head[1]}
    effects.sync_file(range_path(dest), json.dumps(range_))
    return range_


# ---- recovery (C-b, X7) ----------------------------------------------------------------------------------------


def recover(path: Path, source: Path | None, engine: Engine, by: str, reason: str, accept_gap: bool) -> dict:
    """Puts a ledger in place whose completeness cannot be proven: ``source`` (a copy, or the file that
    is there), or, with none, an empty one under the identity the Tools are bound to. A decision of
    the operator, recorded with its author:

    - what may have been reserved, invoked and lost is a ``gap`` of the chain, and the report says so;
    - every intent open now may be one of those: its call is blocked, and will be ``uncertain``;
    - the ledger is left fenced.

    ``source`` ending exactly where its own recovery range says needs no ``accept_gap``: what is
    lost is then known to be what came after that backup."""
    snap = now_of(engine)
    tools = tools_of(snap)
    bound = sorted({s["ledger_id"] for s in tools.values() if s.get("ledger_id")})
    if len(bound) > 1:
        raise Refused(f"Tools are bound to several ledgers {bound}: name the one this is (one pool, one ledger)")
    live = read_head(path)
    part = path.with_name(f".{path.name}.new")
    part.unlink(missing_ok=True)
    range_ = None
    if source is not None:
        db = connect(source)
        why = effects.other_format(db) or effects.problem(db)
        if why:
            raise Refused(f"{source} cannot be used: {why}")
        meta, head = json.loads(db.execute("SELECT doc FROM meta").fetchone()[0]), chain_head(db)
        ns = namespace_of(snap)
        if (bound and meta["ledger_id"] != bound[0]) or (ns and meta["ns"] != ns):
            raise Refused(f"{source} is the ledger {meta['ledger_id']} of {meta['ns']}, not this system's")
        if range_path(source).exists():
            range_ = json.loads(range_path(source).read_text())
            if [range_["seq"], range_["head"]] != list(head):
                raise Refused(f"{source} does not end where its recovery range says")
        copy = sqlite3.connect(part)
        db.backup(copy)
        copy.close()
        db.close()
    else:
        if not bound or not namespace_of(snap):
            raise Refused("no Tool is bound to a ledger: init makes a new one")
        head = (0, "")
        _empty(part, bound[0], namespace_of(snap))
    if range_ is None and not accept_gap:
        raise Refused("nothing proves what is missing from it: --accept-gap records that you accept the gap")
    last = max([head[0], *(s.get("ledger_seq", 0) for s in tools.values()), *(
        h[0] for h in (live["head"], live["next"]) if h)] if live else [head[0], *(s.get("ledger_seq", 0) for s in tools.values())])
    db = connect(part)
    db.execute("BEGIN IMMEDIATE")
    t = _Txn(db, chain_head(db))
    gap = {"from_seq": head[0] + 1, "to_seq": last if live else None, "from_range": range_ and range_["id"],
           "journal_length": range_["journal_length"] if range_ else None, "by": by, "reason": reason, "at": now_ms()}
    t.meta["gaps"].append(gap)
    t.meta["fence"] = t.meta["fence"] or {"by": by, "reason": "recovered", "at": now_ms()}
    t.put_meta(seq=max(last, t.head[0]) + 1, kind="recovered")
    blocked = []
    for name, e in unsettled(tools):        # with a row, each can still be settled by whoever may
        call_id = e["call_id"]
        if t.row(call_id) is None:
            t.put("reserve", _blocked(call_id, name, e, t.meta["ns"]))
        if e["st"] == "intent":
            blocked.append(call_id)
    db.execute("COMMIT")
    head = t.head
    db.close()
    os.chmod(part, 0o600)
    head_path(path).unlink(missing_ok=True)  # between here and the next head file, no ledger is usable
    if path.exists():
        os.replace(path, path.with_name(f"{path.name}.replaced-{now_ms()}"))
    os.replace(part, path)
    write_head(path, head, None)
    return {"gap": gap, "open_intents_blocked": blocked, "fenced": True}


def _blocked(call_id: str, tool: str, e: dict, ns: str) -> dict:
    """The row of a call whose row was lost, under its identity (X1): the entry's end, key and operation, and the target
    and request digest its intent recorded (``Kept.named``), so that it is the call ``call_id`` names."""
    return {"call_id": call_id, "seq": 0, "class": "nonrepeatable", "state": "reserved", "reserved_at": now_ms(), "gap": True,
            "identity": decimals.normal({"v": 1, "ns": ns, "tool": tool, "end": e["via"], "key": e["key"], "op": e["req"]["op"],
                                         "target": e["target"]}),
            "req": {"digest": e["req_digest"]}, "origin": e["req"].get("origin"), "limits": {}, "retain": False,
            "generation": None, "intents": [[e.get("x"), e.get("n")]],
            "results": [["uncertain", e.get("x"), e.get("n")]] if e["st"] == "uncertain" else [], "result": None, "body": None,
            "attempts": [], "resolution": None, "provenance": None}


# ---- retention (X7, C-e) --------------------------------------------------------------------------------------


def drop_backup(held: Ledger, range_id: str, by: str) -> None:
    """The backup of this recovery range is no longer kept: nothing will be restored from it."""
    with held._write() as t:
        if all(r["id"] != range_id for r in t.meta["ranges"]):
            raise Refused(f"no recovery range {range_id}")
        t.meta["ranges"] = [r for r in t.meta["ranges"] if r["id"] != range_id]
        t.meta["decisions"].append({"what": "backup dropped", "range": range_id, "by": by, "at": now_ms()})
        t.put_meta()


def executable(snapshot: dict, tools: dict[str, dict], row: dict) -> bool:
    """Whether the call could be executed from this state: its Tool is there and holds the end, and the
    key is neither released nor recorded with an answer (an open intent, or a key still to come)."""
    i = row["identity"]
    if i["tool"] not in snapshot["executors"]:
        return False
    if i["end"] is None:                    # the Tool's own call (effects.Call.own): it can make it while it is there
        return True
    ch = channel(snapshot, i["end"])
    if ch is None or ch[i["end"]["sign"]]["owner"] != i["tool"]:
        return False
    s = tools.get(i["tool"], {})
    low = next((b for end, b in s.get("low", []) if end == i["end"]), 0)
    if isinstance(i["key"], int) and i["key"] < low:
        return False
    return not any(e["via"] == i["end"] and e["key"] == i["key"] and e["st"] != "intent" for e in s.get("record", []))


def prune(held: Ledger, engine: Engine, audit_days: float = AUDIT_DAYS) -> dict:
    """Removes the calls that can never be executed again: older than the audit period, ended and
    settled, every commit of theirs passed by the horizon and by that of every backup kept, and not
    executable at the horizon nor now. Age alone never removes one."""
    before = now_ms() - int(audit_days * 86_400_000)
    point = engine.point()
    horizons = [point["horizon"], *(r["horizon"] for r in held.meta()["ranges"])]
    reach = min(horizons)
    old = [r for r in held.rows() if r["reserved_at"] < before and r["state"] != "reserved" and r["results"]
           and not unresolved(r) and (r["resolution"] is None or r["resolution"]["at"] < before)]
    if not old or not point["horizon"]:
        return {"removed": 0, "kept": sum(1 for _ in held.rows())}

    def passed(x: Any, n: Any) -> bool | None:
        o = engine.outcome(x, n)
        if o["status"] == "not_applied":
            return None  # it never was in any history
        if o["status"] == "beyond_retention":
            return reach == point["horizon"]  # passed by the present horizon: by no earlier one for certain
        return o["record"] is not None and o["record"] <= reach

    states = [(snap, tools_of(snap)) for snap in (engine.snapshot(point["horizon"]), engine.snapshot(point["journal_length"]))]
    gone = []
    for r in old:
        marks = [passed(*c) for c in [*r["intents"], *(c[1:] for c in r["results"])]]
        if any(m is False for m in marks) or all(m is None for m in marks):
            continue
        if not any(executable(snap, tools, r) for snap, tools in states):
            gone.append(r)
    with held._write() as t:
        removed = 0
        for r in gone:
            if t.row(r["call_id"]) != r:  # it changed meanwhile
                continue
            t.db.execute("DELETE FROM attempts WHERE call_id = ?", (r["call_id"],))
            t.db.execute("DELETE FROM reservations WHERE call_id = ?", (r["call_id"],))
            removed += 1
        if removed:
            _rechain(t, removed)
    if removed:
        with held._lock:
            held._connection().execute("VACUUM")
    return {"removed": removed, "kept": sum(1 for _ in held.rows())}


def _rechain(t: _Txn, removed: int) -> None:
    """The chain starts again from an entry that names the one it follows: one entry per row kept."""
    t.db.execute("DELETE FROM log")
    t.append("pruned", "", sha256({"removed": removed, "after": t.head[0]}))
    for found in t.db.execute(f"SELECT {effects.ROW} FROM reservations ORDER BY seq").fetchall():
        row = effects.read_row(t.db, found)
        t.append("kept", row["call_id"], row_digest(row))
    t.put_meta()


# ---- the command -------------------------------------------------------------------------------------------------


def evidence(held: Ledger, engine: Engine, call_id: str, bodies: bool = False) -> dict:
    """What is known of one call. The decision is not made here: the principal resolves it, the Tool
    says whether the evidence allows it, and the Agent commits it (X4)."""
    row = held.seen(call_id)
    if row is None:
        raise Refused(f"no call {call_id}")
    return {**view(row, provenance(row, engine), bodies), "never_started": bool(row.get("never_started")),
            "in_a_gap": bool(row.get("gap")), "workers_returned_or_gone": effects.workers_done(row),
            "backend_deadline_passed": effects.passed_deadline(row)}


def main(argv: list[str] | None = None) -> None:
    a = argparse.ArgumentParser(prog="entelia-effects", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("command", choices=["init", "check", "effects", "fence", "unfence", "drain", "backup", "reconcile", "recover",
                                       "evidence", "drop-backup", "prune"])
    a.add_argument("what", nargs="?", help="evidence: the call_id; drop-backup: the range's id")
    a.add_argument("--ledger", type=Path, required=True)
    a.add_argument("--engine", help="the Engine's URL")
    a.add_argument("--admin-token", type=Path, help="the file of the Engine's admin token")
    a.add_argument("--worker-token", type=Path, help="the file of its worker token (commit outcomes)")
    a.add_argument("--namespace", help="init: the system's, when its Configurator has not committed it yet")
    a.add_argument("--by", help="who decides (recorded)")
    a.add_argument("--reason", default="")
    a.add_argument("--wait", type=float, default=60.0, help="drain: seconds")
    a.add_argument("--to", type=Path, help="backup: the copy to write")
    a.add_argument("--from", dest="source", type=Path, help="recover: the copy to put back (default: the file in place)")
    a.add_argument("--empty", action="store_true", help="recover: there is no copy at all")
    a.add_argument("--accept-gap", action="store_true")
    a.add_argument("--audit-days", type=float, default=AUDIT_DAYS)
    a.add_argument("--all", action="store_true", help="effects: every call, not only those to look at")
    a.add_argument("--bodies", action="store_true", help="effects, evidence: with the results kept (restricted data)")
    args = a.parse_args(argv)

    def need(name: str) -> Any:
        v = getattr(args, name.replace("-", "_"))
        if not v:
            raise Refused(f"{args.command}: give --{name}")
        return v

    def engine() -> Engine:
        worker = args.worker_token.read_text().strip() if args.worker_token else None
        return Engine(need("engine"), need("admin-token").read_text().strip(), worker)

    path, code = args.ledger, 0
    try:
        match args.command:
            case "init":
                out: Any = init(path, args.namespace, now_of(engine()))
            case "recover":
                source = None if args.empty else args.source or path
                out = recover(path, source, engine(), need("by"), need("reason"), args.accept_gap)
            case "check":
                held = opened(path)
                held.usable(fenced=False)
                meta = held.meta()
                out = {"usable": True, "fence": meta["fence"], "ledger_id": meta["ledger_id"], "namespace": meta["ns"],
                       "seq": meta["seq"], "gaps": meta["gaps"], "ranges": meta["ranges"]}
            case "effects":
                out = report(opened(path), engine(), args.all, args.bodies)
            case "fence":
                out = {"fence": fence(opened(path), need("by"), args.reason)}
            case "unfence":
                unfence(opened(path), need("by"))
                out = {"fence": None}
            case "drain":
                out = drain(opened(path), args.wait)
                code = 0 if out["drained"] else 1
            case "backup":
                out = backup(opened(path), engine(), need("to"), need("by"))
            case "reconcile":
                out = reconcile(opened(path), engine())
            case "evidence":
                out = evidence(opened(path), engine(), args.what or "", args.bodies)
            case "drop-backup":
                drop_backup(opened(path), args.what or "", need("by"))
                out = {"dropped": args.what}
            case "prune":
                out = prune(opened(path), engine(), args.audit_days)
    except effects.Unusable as e:
        out, code = {"usable": False, "why": e.why, "detail": str(e)}, 2
    print(decimals.dumps(out, indent=1))
    sys.exit(code)


if __name__ == "__main__":
    main()
