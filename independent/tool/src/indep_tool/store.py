"""The notes store: the backend outside Entelia (README §3, §8a rule 4).

One SQLite file ``<dir>/notes.sqlite``. Every change is tagged with the call's ``call_id`` in the same transaction,
so the store can say afterwards whether one call happened (``lookup``). Each request carries the deadline the Tool
fixed when it recorded the intent; the store refuses a request past it, under its write lock, so once the deadline
has passed and ``lookup`` holds that lock, a call not found can never land (the ``deadline`` fence, tool.md §6).

The store reports exactly one of three failures (README §3): ``NotSent`` (nothing reached it), ``Rejected(kind)``
(it did nothing) and ``Unknown`` (sent, no usable answer). Any other exception counts as ``Unknown``.

**Faults, for tests only.** A file ``<dir>/faults.json`` holding a list of ``{"op": str, "when": "before" |
"after" | "lost"}`` makes the next request of that operation fail once, in order: ``before`` raises ``Unknown``
without doing anything, ``after`` does it and then raises ``Unknown`` (the answer lost), ``lost`` does it and then
raises ``WorkerLost`` (the Worker dies before it can commit what it got).
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any


class NotSent(Exception):
    """Nothing reached the store."""


class Rejected(Exception):
    """The store answered that it did nothing."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class Unknown(Exception):
    """Sent, and no usable answer."""


class WorkerLost(BaseException):
    """Test fault: the Worker is gone right after the store did the work (never caught by the Tool)."""


def now_ms() -> int:
    return int(time.time() * 1000)


SCHEMA = """
create table if not exists notes (name text primary key, value text not null, version integer not null);
create table if not exists log (call_id text primary key, op text not null, result text not null);
create table if not exists reserved (call_id text primary key, deadline integer not null);
create table if not exists counter (id integer primary key check (id = 0), version integer not null);
insert or ignore into counter values (0, 0);
"""


class Store:
    def __init__(self, directory: str) -> None:
        self.dir = Path(directory)

    def _open(self) -> sqlite3.Connection:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.dir / "notes.sqlite", timeout=5, isolation_level=None)
            db.executescript(SCHEMA)
            return db
        except (OSError, sqlite3.Error) as e:
            raise NotSent(str(e)) from None

    def _fault(self, op: str) -> str | None:
        path = self.dir / "faults.json"
        if not path.exists():
            return None
        faults = json.loads(path.read_text())
        for i, f in enumerate(faults):
            if f.get("op") == op:
                del faults[i]
                path.write_text(json.dumps(faults))
                return f.get("when")
        return None

    # ---- the ledger: one reservation per call, before any attempt ----------------------------------------------

    def reserve(self, call_id: str, deadline: int) -> bool:
        """``True``: the first attempt of this call. ``False``: an attempt was reserved before (by a Worker that may
        have sent it). ``NotSent`` if the reservation could not be written."""
        db = self._open()
        try:
            cur = db.execute("insert or ignore into reserved values (?, ?)", (call_id, deadline))
            return cur.rowcount == 1
        except sqlite3.Error as e:
            raise NotSent(str(e)) from None
        finally:
            db.close()

    # ---- the operations -------------------------------------------------------------------------------------------

    def apply(self, call_id: str, req: dict[str, Any], deadline: int) -> dict[str, Any]:
        """Carries out ``req`` (put, get, list, delete), tagged with ``call_id``, refused past ``deadline``."""
        op = req["op"]
        fault = self._fault(op)
        if fault == "before":
            raise Unknown("fault: lost before the store")
        db = self._open()
        try:
            try:
                db.execute("begin immediate")
            except sqlite3.Error as e:
                raise NotSent(str(e)) from None
            try:
                if now_ms() > deadline:
                    db.execute("rollback")
                    raise Rejected("expired")
                result = self._do(db, req)
                db.execute("insert into log values (?, ?, ?)", (call_id, op, json.dumps(result, sort_keys=True)))
                db.execute("commit")
            except Rejected:
                raise
            except Exception as e:  # noqa: BLE001 — sent, outcome unknown
                raise Unknown(str(e)) from None
        finally:
            db.close()
        if fault == "after":
            raise Unknown("fault: the answer was lost")
        if fault == "lost":
            raise WorkerLost()
        return result

    @staticmethod
    def _do(db: sqlite3.Connection, req: dict[str, Any]) -> dict[str, Any]:
        op = req["op"]
        if op == "get":
            row = db.execute("select value, version from notes where name = ?", (req["name"],)).fetchone()
            if row is None:
                return {"missing": True}
            return {"name": req["name"], "value": row[0], "version": row[1]}
        if op == "list":
            rows = db.execute("select name, version from notes where name > ? and name like ? escape '\\' "
                              "order by name limit ?",
                              (req.get("cursor", ""), _like(req.get("prefix", "")), req["limit"] + 1)).fetchall()
            out: dict[str, Any] = {"notes": [{"name": n, "version": v} for n, v in rows[:req["limit"]]]}
            if len(rows) > req["limit"]:
                out["next"] = rows[req["limit"] - 1][0]
            return out
        if op == "put":
            version = db.execute("update counter set version = version + 1 returning version").fetchone()[0]
            db.execute("insert into notes values (?, ?, ?) on conflict(name) do update set value = excluded.value, "
                       "version = excluded.version", (req["name"], req["value"], version))
            return {"name": req["name"], "version": version}
        if op == "delete":
            cur = db.execute("delete from notes where name = ?", (req["name"],))
            return {"name": req["name"], "deleted": cur.rowcount == 1}
        raise ValueError(op)

    # ---- reconcile ------------------------------------------------------------------------------------------------

    def lookup(self, call_id: str, deadline: int) -> str:
        """What became of one call: ``happened`` (tagged change found), ``not_happened`` (not found, and its deadline
        passed while this holds the write lock: every request of it is refused from now on, so it can never land), or
        ``unknown``. Never a guess."""
        try:
            db = self._open()
        except NotSent:
            return "unknown"
        try:
            db.execute("begin immediate")
            found = db.execute("select 1 from log where call_id = ?", (call_id,)).fetchone()
            passed = now_ms() > deadline
            db.execute("rollback")
        except sqlite3.Error:
            return "unknown"
        finally:
            db.close()
        if found:
            return "happened"
        return "not_happened" if passed else "unknown"


def _like(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
