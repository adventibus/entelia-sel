"""The effect ledger (docs/spec/proposals/external-effects.md): what the Tools of a pool have done,
or may have done, to the outside world. A restore of the Engine takes states back; it takes no
external effect back, and it never touches this file.

**One identity per call** (X1). ``call_id = sha256(JCS(I))``: the system's namespace, the Tool's
executor, the caller's end and key, the operation, the target and the request.

**Reserved before it is invoked** (X2). One write transaction checks the fence, takes the next
``seq`` and inserts; only once it is durable does the invocation start. ``reservations`` holds one
row per ``call_id``, ``attempts`` one row per invocation (C-f).

**Complete, or not used** (C-b). Every write appends an entry to a hash chain, ``log``. Its head is
also in ``<ledger>.head``, a file of its own, synced before the invocation starts. A ledger put
back to an earlier state no longer ends where the head file says, and invokes nothing
(``ledger_incomplete``).

The head file is ``{head, next}``: ``next`` is written before the transaction that makes it the
head commits, so a crash between the two leaves a ledger that ends at one of them. Once the
reservation is durable ``next`` becomes ``head``, and only then does the invocation start: a
ledger that ends at ``head`` while ``next`` is pending has lost nothing that was invoked.

**It never starts by itself.** A missing, foreign, damaged or incomplete ledger makes the Worker
refuse (``Unusable``): no answer is given and the intent stays open. Creating one, and accepting a
gap in one, are the operator's commands (``effects_admin``).

**Confidential** (C-g). Result bodies are kept up to 64 KiB, only here, and never logged. A Tool with
``retain_results = False`` keeps digests.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import bounds, decimals, process, resolution, runtime
from . import protocol as P
from .jcs import jcs, sha256
from .keyed import Job

log = logging.getLogger("entelia_std.effects")

KEPT_BYTES = 64 << 10  # a result or request body kept; beyond it only its digest
RESERVED = ("idempotent", "deduplicated", "nonrepeatable")  # the classes recorded (C-f)

SCHEMA = """
CREATE TABLE meta (id INTEGER PRIMARY KEY CHECK (id = 1), doc TEXT NOT NULL);
CREATE TABLE log (seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, call_id TEXT NOT NULL, digest TEXT NOT NULL,
                  prev TEXT NOT NULL, hash TEXT NOT NULL);
CREATE INDEX log_call ON log (call_id, seq);
CREATE TABLE reservations (call_id TEXT NOT NULL UNIQUE, seq INTEGER NOT NULL, class TEXT NOT NULL,
                           state TEXT NOT NULL, reserved_at INTEGER NOT NULL, doc TEXT NOT NULL, body TEXT);
CREATE TABLE attempts (call_id TEXT NOT NULL, n INTEGER NOT NULL, at INTEGER NOT NULL, owner TEXT NOT NULL,
                       x INTEGER, commit_n INTEGER, outcome TEXT, ended INTEGER, PRIMARY KEY (call_id, n));
"""


FORMAT = 1  # of the ledger, said in its own record; raised with every change of what it keeps. No other is read


# How soon a Worker tries again an activation that found the ledger unusable. Not the Worker's growing pause for a
# transient failure: the executor is not offered before the time its release names, whatever arrives, so the calls
# that need no ledger (``READS``, the answers of resolvers) would wait that long too (scheduler.md §3).
AGAIN_MS = 2_000


class Unusable(runtime.NotHere):
    """Nothing may be invoked: ``why`` is ``ledger_unavailable``, ``ledger_incomplete`` or ``fenced``. The call
    stays where it was, nothing committed for it, and is tried again in ``AGAIN_MS``."""

    def __init__(self, why: str, detail: str) -> None:
        super().__init__(f"{why}: {detail}", after_ms=AGAIN_MS)
        self.why = why


class NeverAgain(Exception):
    """The call is reserved already and its class does not allow another invocation."""


def new_namespace() -> str:
    """A system's namespace: random, made once at its bootstrap (X1)."""
    return "ns-" + secrets.token_hex(16)


def now_ms() -> int:
    return int(time.time() * 1000)


def identity(*, ns: str, tool: str, end: Any, key: Any, op: str, target: Any, req: dict) -> dict:
    """The identity is by value (programs.md §19): a number written otherwise (``0.5``, ``5e-1``) makes no
    other call, so it can never be a way around "not repeated"."""
    return decimals.normal({"v": 1, "ns": ns, "tool": tool, "end": end, "key": key, "op": op, "target": target, "req": req})


def bounded(value: Any, keep: bool = True) -> dict:
    """``{digest, size}``, with ``body`` if it may be kept and is small enough. Whatever a service
    answered can be recorded, its numbers as they came: a value with no canonical form (NaN, a driver's
    own type), or nested too deep to be carried, is taken as its text, and one that is not Unicode is
    kept by its digest alone."""
    try:
        value = {"text": bounds.as_text(value)} if decimals.deeper(value, bounds.DEPTH) else decimals.admit(value)
        text = jcs(value)
    except (TypeError, ValueError):
        value = {"text": bounds.as_text(value)}
        text = jcs(value)
    size = len(text.encode("utf-8", "surrogatepass"))
    return {"digest": sha256(value), "size": size,
            **({"body": value} if keep and size <= KEPT_BYTES and is_unicode(text) else {})}


def is_unicode(text: str) -> bool:
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True


# ---- the file ------------------------------------------------------------------------------------


def head_path(path: str | Path) -> Path:
    return Path(f"{path}.head")


def read_head(path: str | Path) -> dict | None:
    try:
        v = json.loads(head_path(path).read_text())
        return v if isinstance(v["head"], list) and (v["next"] is None or isinstance(v["next"], list)) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def sync_file(path: Path, text: str) -> None:
    """``path`` replaced by ``text`` atomically, and durable on return."""
    part = path.with_name(f".{path.name}.part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)
    if os.name == "posix":
        d = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(d)
        finally:
            os.close(d)


def write_head(path: str | Path, head: tuple, following: tuple | None) -> None:
    sync_file(head_path(path), json.dumps({"head": list(head), "next": list(following) if following else None}))


def connect(path: str | Path) -> sqlite3.Connection:
    """An existing ledger file, every commit of it durable. Never creates one."""
    db = sqlite3.connect(f"file:{Path(path).resolve().as_posix()}?mode=rw", uri=True, timeout=30,
                         isolation_level=None, check_same_thread=False)
    db.execute("PRAGMA synchronous=FULL")
    return db


def entry_hash(seq: int, kind: str, call_id: str, digest: str, prev: str) -> str:
    return sha256([seq, kind, call_id, digest, prev])


ROW = "call_id, seq, class, state, reserved_at, doc, body"


def read_row(db: sqlite3.Connection, found: tuple) -> dict:
    call_id, seq, class_, state, reserved_at, doc, body = found
    attempts = [{"n": n, "at": at, "owner": json.loads(owner), "x": x, "commit_n": cn, "outcome": out, "ended": ended}
                for n, at, owner, x, cn, out, ended in db.execute(
                    "SELECT n, at, owner, x, commit_n, outcome, ended FROM attempts WHERE call_id = ? ORDER BY n", (call_id,))]
    return {**json.loads(doc), "call_id": call_id, "seq": seq, "class": class_, "state": state,
            "reserved_at": reserved_at, "body": body, "attempts": attempts}


def row_digest(row: dict) -> str:
    return sha256(row)


class _Txn:
    """One write transaction: what it changes is appended to the chain with it."""

    def __init__(self, db: sqlite3.Connection, head: tuple) -> None:
        self.db, self.head = db, head
        self.meta = json.loads(db.execute("SELECT doc FROM meta").fetchone()[0])

    def append(self, kind: str, call_id: str, digest: str, seq: int | None = None) -> int:
        seq = self.head[0] + 1 if seq is None else seq
        prev = self.head[1]
        h = entry_hash(seq, kind, call_id, digest, prev)
        self.db.execute("INSERT INTO log VALUES (?, ?, ?, ?, ?, ?)", (seq, kind, call_id, digest, prev, h))
        self.head = (seq, h)
        return seq

    def row(self, call_id: str) -> dict | None:
        """The call's row, checked against the chain's last entry for it."""
        found = self.db.execute(f"SELECT {ROW} FROM reservations WHERE call_id = ?", (call_id,)).fetchone()
        said = self.db.execute("SELECT digest FROM log WHERE call_id = ? ORDER BY seq DESC LIMIT 1", (call_id,)).fetchone()
        row = read_row(self.db, found) if found else None
        if (said[0] if said else None) != (row_digest(row) if row else None):
            raise Unusable("ledger_unavailable", f"row {call_id} is not the one the chain records")
        return row

    def put(self, kind: str, row: dict) -> None:
        """Inserts or replaces a row with its attempts. ``seq`` 0: a new row, numbered here."""
        if not row["seq"]:
            row["seq"] = self.head[0] + 1
        cols = ("call_id", "seq", "class", "state", "reserved_at", "body", "attempts")
        doc = jcs({k: v for k, v in row.items() if k not in cols})
        values = (row["call_id"], row["seq"], row["class"], row["state"], row["reserved_at"], doc, row["body"])
        if kind == "reserve":
            self.db.execute("INSERT INTO reservations VALUES (?, ?, ?, ?, ?, ?, ?)", values)
        else:
            self.db.execute("UPDATE reservations SET seq = ?2, class = ?3, state = ?4, reserved_at = ?5, doc = ?6, "
                            "body = ?7 WHERE call_id = ?1", values)
        for a in row["attempts"]:
            self.db.execute("INSERT OR REPLACE INTO attempts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (row["call_id"], a["n"], a["at"], jcs(a["owner"]), a["x"], a["commit_n"], a["outcome"], a["ended"]))
        self.append(kind, row["call_id"], row_digest(row))

    def put_meta(self, seq: int | None = None, kind: str = "meta") -> None:
        doc = jcs(self.meta)
        self.db.execute("UPDATE meta SET doc = ?", (doc,))
        self.append(kind, "", sha256(self.meta), seq)


STARTS = ("created", "pruned")  # the first entry of a chain
JUMPS = ("recovered",)  # an entry that may skip sequence numbers: those of a recorded gap


def chain_problem(db: sqlite3.Connection, after: tuple | None = None) -> tuple[str | None, tuple]:
    """Verifies the chain (from the entry ``after``, or whole): ``(problem, head)``."""
    head = after
    where = (after[0],) if after else (-1,)
    for seq, kind, call_id, digest, prev, h in db.execute(
            "SELECT seq, kind, call_id, digest, prev, hash FROM log WHERE seq > ? ORDER BY seq", where):
        if h != entry_hash(seq, kind, call_id, digest, prev):
            return f"entry {seq} does not hash to what it records", head or (0, "")
        if head is None and kind not in STARTS:
            return "its first entries are missing", (0, "")
        if head is not None and (prev != head[1] or (seq != head[0] + 1 and kind not in JUMPS)):
            return f"entry {seq} does not follow entry {head[0]}", head
        head = (seq, h)
    return (None, head) if head else ("its chain is empty", (0, ""))


def other_format(db: sqlite3.Connection) -> str | None:
    """Why this code does not read the ledger; None if it does, or if nothing in it can be read
    (``problem`` says what is wrong then)."""
    try:
        found = json.loads(db.execute("SELECT doc FROM meta").fetchone()[0]).get("format")
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return None
    if found == FORMAT:
        return None
    return f"it is of {'no recorded format' if found is None else f'format {found}'}, this code reads {FORMAT}; it is not changed"


def problem(db: sqlite3.Connection) -> str | None:
    """Verifies the whole ledger: the file, the chain, and that the rows are the ones it records."""
    try:
        [(sound,)] = db.execute("PRAGMA integrity_check(1)").fetchall()
        if sound != "ok":
            return f"integrity_check: {sound}"
        bad, _ = chain_problem(db)
        if bad:
            return bad
        said = dict(db.execute("SELECT call_id, digest FROM log ORDER BY seq"))  # the last entry of each
        if said.pop("", None) != sha256(json.loads(db.execute("SELECT doc FROM meta").fetchone()[0])):
            return "its own record is not the one the chain records"
        for found in db.execute(f"SELECT {ROW} FROM reservations"):
            row = read_row(db, found)
            if said.pop(row["call_id"], None) != row_digest(row):
                return f"row {row['call_id']} is not the one the chain records"
        if said:
            return f"{len(said)} rows the chain records are missing"
        [(stray,)] = db.execute("SELECT count(*) FROM attempts WHERE call_id NOT IN (SELECT call_id FROM reservations)")
        return f"{stray} attempts of no reservation" if stray else None
    except (sqlite3.Error, ValueError, TypeError) as e:
        return f"{type(e).__name__}: {e}"


def chain_head(db: sqlite3.Connection) -> tuple:
    return tuple(db.execute("SELECT seq, hash FROM log ORDER BY seq DESC LIMIT 1").fetchone() or (0, ""))


class Ledger:
    """An open ledger. Every use checks it again: the file may be replaced, and other Workers write."""

    def __init__(self, path: str | Path, ns: str) -> None:
        self.path, self.ns = Path(path), ns
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._file: tuple | None = None  # which file the connection is of
        self._seen: tuple | None = None  # the head this process has verified the chain up to

    # ---- opening and verifying ---------------------------------------------------------------------

    def _connection(self) -> sqlite3.Connection:
        try:
            st = os.stat(self.path)
        except OSError:
            self.close()
            raise Unusable("ledger_unavailable", f"no ledger at {self.path}") from None
        if self._db is None or self._file != (st.st_dev, st.st_ino):
            self.close()
            try:
                self._db = connect(self.path)
            except sqlite3.Error as e:
                raise Unusable("ledger_unavailable", str(e)) from None
            self._file = (st.st_dev, st.st_ino)
        return self._db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
            self._db = self._file = self._seen = None

    def _verified(self, db: sqlite3.Connection) -> tuple:
        """The head, once this file is this system's, sound, and complete (inside a transaction)."""
        why = other_format(db)
        if why:
            raise Unusable("ledger_unavailable", why)
        kept = self._seen and db.execute("SELECT hash FROM log WHERE seq = ?", (self._seen[0],)).fetchone()
        if kept and self._seen is not None and kept[0] == self._seen[1]:
            bad, head = chain_problem(db, self._seen)
        else:
            bad = problem(db)
            head = chain_head(db) if not bad else (0, "")
        if bad:
            self._seen = None
            raise Unusable("ledger_unavailable", bad)
        ns = json.loads(db.execute("SELECT doc FROM meta").fetchone()[0])["ns"]
        if ns != self.ns:
            raise Unusable("ledger_unavailable", f"it is of the system {ns}, not {self.ns}")
        file = read_head(self.path)
        if file is None or list(head) not in (file["head"], file["next"]):
            raise Unusable("ledger_incomplete", f"it ends at entry {head[0]}, its head file says "
                                                f"{file['head'][0] if file else 'nothing'}")
        self._seen = head
        return head

    @contextmanager
    def _write(self, seal: bool = True) -> Iterator[_Txn]:
        """One durable transaction. If the body changes nothing, neither does the file. Without
        ``seal`` its loss may go unseen, and may only claim less than was known (``finish``)."""
        with self._lock:
            db = self._connection()
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.Error as e:
                raise Unusable("ledger_unavailable", str(e)) from None
            try:
                head = self._verified(db)
                t = _Txn(db, head)
                yield t
                if t.head == head:
                    db.execute("ROLLBACK")
                    return
                write_head(self.path, head, t.head)
                db.execute("COMMIT")
            except BaseException as e:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                if isinstance(e, (sqlite3.Error, OSError)):
                    raise Unusable("ledger_unavailable", str(e)) from None
                raise
            self._seen = t.head
            if seal:
                self._seal(db, t.head)

    def _seal(self, db: sqlite3.Connection, head: tuple) -> None:
        """``next`` becomes ``head``, under the write lock. If another write has come since, its own
        head file already has ours as ``head``."""
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                if chain_head(db) == head:
                    write_head(self.path, head, None)
            finally:
                db.execute("ROLLBACK")
        except (sqlite3.Error, OSError) as e:
            raise Unusable("ledger_unavailable", str(e)) from None

    # ---- what a Tool's Worker asks ---------------------------------------------------------------------

    def usable(self, ledger_id: str = "", ledger_seq: int = 0, fenced: bool = True) -> str:
        """The ledger's id, once it may be used by a Tool bound to ``ledger_id`` that has committed
        ``ledger_seq``; else ``Unusable``. ``fenced``: also refused while fenced."""
        with self._write() as t:
            self._bound(t, ledger_id, ledger_seq)
            if fenced:
                self._open(t)
            return t.meta["ledger_id"]

    @staticmethod
    def _bound(t: _Txn, ledger_id: str, ledger_seq: int) -> None:
        if ledger_id and ledger_id != t.meta["ledger_id"]:
            raise Unusable("ledger_unavailable", f"the executor is bound to the ledger {ledger_id}, this is "
                                                 f"{t.meta['ledger_id']}")
        if t.head[0] < ledger_seq:
            raise Unusable("ledger_unavailable", f"it ends at {t.head[0]}, below the {ledger_seq} the executor "
                                                 "committed: a stale copy")

    @staticmethod
    def _open(t: _Txn) -> None:
        if t.meta["fence"]:
            raise Unusable("fenced", f"effects are fenced since {t.meta['fence']['at']} by {t.meta['fence']['by']}")

    def reserve(self, call: "Call") -> int:
        """Reserves ``call`` and records its attempt; returns the reservation's ``seq``. From here the
        invocation may start. ``NeverAgain`` if it was reserved before and may not be repeated."""
        with self._write() as t:
            self._bound(t, call.ledger_id, call.ledger_seq)
            self._open(t)
            row = t.row(call.call_id)
            new = row is None
            if row is None:
                row = call.new_row()
            elif not repeatable(row, now_ms()):
                raise NeverAgain(row["state"])
            commit = [call.x, call.n]
            if commit not in row["intents"]:
                row["intents"].append(commit)
            row["state"] = "reserved"
            row["attempts"].append({"n": len(row["attempts"]) + 1, "at": now_ms(), "owner": process.me(),
                                    "x": call.x, "commit_n": call.n, "outcome": None, "ended": None})
            t.put("reserve" if new else "attempt", row)
            return row["seq"]

    def unsettled(self, call: "Call", told: list) -> None:
        """The call's intent ended ``uncertain`` in the commit ``told``. With no row, it was never
        invoked; the row made here says so and stops any later invocation of it."""
        with self._write() as t:
            self._bound(t, call.ledger_id, call.ledger_seq)
            self._open(t)
            row = t.row(call.call_id)
            new = row is None
            if row is None:
                row = {**call.new_row(), "state": "failed", "never_started": True}
            lose(row)
            self._result(row, "uncertain", told)
            if new or t.row(call.call_id) != row:
                t.put("reserve" if new else "told", row)

    @staticmethod
    def _result(row: dict, what: str, commit: list) -> None:
        """The last one counts. A Worker whose right has ended may still finish its call and say ``done``: its
        commit is never applied, so it does not count over what a later right has told (rights only grow)."""
        said, all_ = [what, *commit], row["results"]
        if said in all_[-2:]:
            return
        late = bool(all_) and None not in (commit[0], all_[-1][1]) and commit[0] < all_[-1][1]
        all_.insert(len(all_) - late, said)

    def finish(self, call_id: str, outcome: str | None, out: Any, told: tuple[str, list] | None) -> None:
        """The last attempt ended ``finished`` or ``failed`` with ``out`` (None: no news of it); ``told``:
        the result and the commit that records it. Repeated with the same values it changes nothing."""
        with self._write(seal=False) as t:
            row = t.row(call_id)
            if row is None:
                raise Unusable("ledger_incomplete", f"it has no reservation of {call_id}, which was invoked")
            before = jcs(row)
            if outcome is not None and row["attempts"][-1]["outcome"] is None:
                row["attempts"][-1].update(outcome=outcome, ended=now_ms())
                row["state"] = outcome
                if outcome == "finished":
                    kept = bounded(out, row["retain"])
                    row["result"] = {k: kept[k] for k in ("digest", "size")}
                    row["body"] = jcs(kept["body"]) if "body" in kept else None
            if told:
                self._result(row, *told)
            if jcs(row) != before:
                t.put(outcome or "told", row)

    def resolve(self, call_id: str, resolution: dict) -> dict:
        """Records the Agent's committed resolution. The one kept: this one, or, if another
        ``resolution_id`` is there already, that one."""
        with self._write() as t:
            self._open(t)
            row = t.row(call_id)
            if row is None:
                raise KeyError(call_id)
            if row["resolution"] is None:
                row["resolution"] = resolution
                t.put("resolved", row)
            return row["resolution"]

    # ---- reading ------------------------------------------------------------------------------------

    def row(self, call_id: str) -> dict | None:
        with self._write() as t:
            return t.row(call_id)

    def seen(self, call_id: str) -> dict | None:
        """The row, with what can be said now of the Workers that never returned (``lose``): judged on that, and
        written unless the ledger is fenced, when it takes no write (X5); then it is written when next seen."""
        with self._write() as t:
            row = t.row(call_id)
            if row is not None and lose(row) and not t.meta["fence"]:
                t.put("lost", row)
            return row

    def rows(self, origin: str | None = None) -> Iterator[dict]:
        """Every row, or those of the session ``origin``, oldest first."""
        where, given = ("WHERE json_extract(doc, '$.origin') = ?", (origin,)) if origin else ("", ())
        with self._write() as t:
            found = t.db.execute(f"SELECT {ROW} FROM reservations {where} ORDER BY seq", given).fetchall()
            rows = [read_row(t.db, f) for f in found]
        yield from rows

    def meta(self) -> dict:
        with self._write() as t:
            return {**t.meta, "seq": t.head[0], "head": t.head[1]}


def lose(row: dict) -> bool:
    """Marks the attempts whose Worker is proven gone without having returned: ``lost``, at the time
    it is first seen. The effect stays unknown, and the row ``reserved``; but that Worker sends
    nothing any more."""
    found = [a for a in row["attempts"] if a["outcome"] is None and process.gone(a["owner"]) is True]
    for a in found:
        a.update(outcome="lost", ended=now_ms())
    return bool(found)


def abandoned(held: Ledger, session: str) -> list[dict]:
    """The effects of ``session`` that the operator's last reconciliation (``effects_admin``) found outside the
    current history, or could not place: what a user is told of them. No result, no request. A call is the
    session's by the end it came through, as that reconciliation placed it (``provenance.session``)."""
    return [{"call_id": r["call_id"], "op": r["identity"]["op"], "intent": r["provenance"]["intent"],
             "effect": r["provenance"]["effect"]}
            for r in held.rows() if r["provenance"] and r["provenance"].get("session") == session
            and r["provenance"]["intent"] != "applied"]


def repeatable(row: dict, now: int) -> bool:
    """Whether the class allows another invocation of a reserved call (C-f)."""
    if row["resolution"] is not None or row.get("gap") or row.get("never_started"):
        return False
    if row["results"] and row["results"][-1][0] == "uncertain":
        return False  # told uncertain: from then on only a resolution settles it
    if row["class"] == "deduplicated":
        ttl = row["limits"].get("dedup_ttl_ms")
        return ttl is not None and now - row["reserved_at"] <= ttl
    return row["class"] == "idempotent"


# ---- a Tool's call, on its Worker ------------------------------------------------------------------


_invoking: contextvars.ContextVar[str | None] = contextvars.ContextVar("entelia_call_id", default=None)


def current_call_id() -> str | None:
    """The ``call_id`` of the invocation the calling code runs in."""
    return _invoking.get()


@contextmanager
def reported() -> Iterator[None]:
    """The Worker's health report says whether the ledger could be used."""
    ctx = runtime.current()
    try:
        yield
    except Unusable as e:
        if ctx is not None:
            ctx.report("effects", {"why": e.why, "detail": str(e)})
        raise
    if ctx is not None:
        ctx.report("effects", None)


def check_configured(worker: runtime.StdWorker) -> None:
    """A Worker of Tools says at its start whether it will be able to invoke."""
    try:
        ledger(worker.cfg).usable(fenced=False)
        worker.report("effects", None)
    except Unusable as e:
        worker.report("effects", {"why": e.why, "detail": str(e)})


def ledger(cfg: dict | None = None) -> Ledger:
    """The ledger this Worker's configuration names (``effect_ledger``), of its system
    (``system_namespace``). Not configured: ``Unusable``, never a ledger made here."""
    cfg = runtime.config() if cfg is None else cfg
    path, ns = cfg.get("effect_ledger"), cfg.get("system_namespace")
    if not path or not ns:
        raise Unusable("ledger_unavailable", "the Worker's configuration names no 'effect_ledger' and 'system_namespace'")
    with _open_lock:
        held = _opened.get((str(path), ns))
        if held is None:
            held = _opened[str(path), ns] = Ledger(path, ns)
    return held


_opened: dict[tuple[str, str], Ledger] = {}
_open_lock = threading.Lock()

LIMITS = ("client_wait_ms", "effect_deadline_ms", "dedup_ttl_ms")


class Call:
    """One call of a Tool as the ledger knows it: its identity, and what the Tool declares of it."""

    def __init__(self, tool: Any, s: Any, job: Job, class_: str, commit: list, *, call_id: str | None = None,
                 generation: int | None = None) -> None:
        def declared(name: str) -> Any:
            v = getattr(tool, name, None)
            return v(s) if callable(v) else v

        req = job.req
        self.ledger = ledger()
        self.ledger_seq = s.ledger_seq
        self.ledger_id = self.ledger.usable(s.ledger_id, s.ledger_seq, fenced=False)
        self.x, self.n = commit  # the commit that intends it
        self.generation = generation
        end = P.ref(job.via) if job.via is not None else None     # None: the executor's own call (``own``)
        self.identity = identity(ns=self.ledger.ns, tool=runtime.executor() or "local", end=end, key=job.key,
                                 op=req["op"], target=tool.target(s, job), req=tool.identified(req))
        self.call_id = call_id or sha256(self.identity)
        self.class_ = class_
        self.retain = declared("retain_results") is not False
        self.limits = {k: v for k in LIMITS if (v := declared(k)) is not None}
        self.shown = tool.shown(req)

    @classmethod
    def own(cls, tool: Any, s: Any, key: str, req: dict, class_: str, commit: list) -> "Call":
        """A call the executor makes for its own effect (Sandbox ``release``; tool.md change 5): no calling end, so its
        identity names none and no caller can make it; reserved, run and reported to the operator like any other. ``key``
        names it among the executor's own calls."""
        return cls(tool, s, Job(None, key, req), class_, commit)  # type: ignore[arg-type]  # an end no caller has

    def new_row(self) -> dict:
        kept = bounded(self.shown)
        return {"call_id": self.call_id, "seq": 0, "class": self.class_, "state": "reserved", "reserved_at": now_ms(),
                "identity": {k: v for k, v in self.identity.items() if k != "req"},
                "req": {"digest": sha256(self.identity["req"]), **({"shown": kept["body"]} if "body" in kept else {})},
                "origin": self.identity["req"].get("origin"), "limits": self.limits, "retain": self.retain,
                "generation": self.generation, "intents": [[self.x, self.n]], "results": [],
                "result": None, "body": None, "attempts": [], "resolution": None, "provenance": None}

    def unfenced(self) -> None:
        """``Unusable`` unless a reservation could be made now."""
        self.ledger.usable(self.ledger_id, self.ledger_seq)

    def reserve(self) -> int:
        return self.ledger.reserve(self)

    def unsettled(self, commit: list) -> None:
        self.ledger.unsettled(self, commit)

    def run(self, f: Any, commit: list) -> Any:
        """The reserved invocation, and its end recorded. ``commit``: the one that will record ``out``."""
        token = _invoking.set(self.call_id)
        try:
            out = f()
            if not P.is_answer(out):
                raise TypeError(f"{self.identity['op']}: what was returned is no answer")
        except BaseException:
            self._end("failed", None, None)
            raise
        finally:
            _invoking.reset(token)
        self._end("finished", out, ("uncertain" if "uncertain" in out else "done", commit))
        return out

    def told(self, what: str, commit: list) -> None:
        """The commit that records the result, which a recomputation may have moved."""
        self._end(None, None, (what, commit))

    def _end(self, outcome: str | None, out: Any, told: tuple | None) -> None:
        """A known end is never lost to the ledger's trouble: the row then stays ``reserved``, which
        claims less than is known."""
        try:
            self.ledger.finish(self.call_id, outcome, out, told)
        except Unusable as e:
            log.warning("the end of %s was not recorded: %s", self.call_id, e.why)


# ---- settling an uncertain call (tool.md §4.2, §5, §6) ---------------------------------------------------------
#
# Three facts are kept apart (tool.md §6): what happened to this call (``happened``, ``not_happened``: only on
# evidence about this call), whether it is fenced (it can no longer land: ``deadline``, ``process_gone``,
# ``version``; a fence is never evidence by itself), and whether its operation is repeat-safe (the Tool's
# ``REPEAT_SAFE``, which no answer here depends on).


DISPOSITIONS = ("happened", "not_happened", "superseded")


def hook(tool: Any, name: str) -> Any:
    """A hook the Tool gives (``reconcile``, ``gone``, ``outdated``), or None."""
    f = getattr(tool, name, None) if tool is not None else None
    return f if callable(f) else None


def ops_of(tool: Any, name: str) -> frozenset:
    """A set of operations the Tool declares (``EFFECT_FREE``, ``READS``, ``SUPERSEDABLE``); none if it says nothing."""
    return frozenset(getattr(tool, name, None) or ()) if tool is not None else frozenset()


def serve(tool: Any, s: Any, job: Job) -> tuple[dict, dict | None]:
    """``check_effect``, ``record_resolution`` and ``reconcile``, through the end the call was made through
    (``job.via``; a resolver's calls are asked as of that end), and nobody else: ``(answer, resolution)``, the
    resolution being the one the ledger keeps for the call when the state is to take it (``ToolService.adopt``).
    The ledger is written, if at all, before the caller commits: asked again, the same is answered."""
    req, held = job.req, ledger()
    held.usable(s.ledger_id, s.ledger_seq, fenced=False)
    if req["op"] == "reconcile" and hook(tool, "reconcile") is None:
        return P.refused("unsupported"), None
    row = held.seen(req["call_id"]) if isinstance(req.get("call_id"), str) else None
    if row is None or row["identity"]["end"] != P.ref(job.via) or row["identity"]["tool"] != (runtime.executor() or "local"):
        return P.refused("unknown_call"), None
    if req["op"] == "check_effect":
        if not checkable(req):
            return P.refused("bad_request"), None
        return P.ok({**check(tool, s, row, req["disposition"], req.get("evidence"), req.get("by")), "at": now_ms()}), None
    if req["op"] == "reconcile":
        return reconciled(tool, s, held, row)
    given = req.get("resolution")
    if not is_resolution(given, row["call_id"]):
        return P.refused("bad_request"), None
    if row["resolution"] is None:
        allowed = check(tool, s, row, given["disposition"], given.get("evidence"), given.get("superseded_by"))
        if not allowed["allowed"]:
            return P.refused("disallowed", cause=allowed["why"]), None
    kept = held.resolve(row["call_id"], given)      # the first one recorded stays
    out = P.ok({"recorded": kept["resolution_id"]}) if kept["resolution_id"] == given["resolution_id"] \
        else P.refused("already_resolved")
    return out, kept


def checkable(req: dict) -> bool:
    """``{call_id, disposition, by?, evidence?}``: ``by``, a call's name, only and always with ``superseded``."""
    d, by, ev = req.get("disposition"), req.get("by"), req.get("evidence")
    return d in DISPOSITIONS and (isinstance(by, str) if d == "superseded" else by is None) \
        and (ev is None or isinstance(ev, str) and len(ev) <= resolution.TEXT_MAX)


def is_resolution(given: Any, call_id: str) -> bool:
    """A ``Resolution`` (tool.md §4.2) as far as the Tool depends on it: its id, a disposition of the three, of
    this call, ``superseded_by`` only and always with ``superseded``, a ``retry`` that fits it, within its size."""
    if not isinstance(given, dict) or not isinstance(given.get("resolution_id"), str) or given.get("disposition") not in DISPOSITIONS:
        return False
    d, by = given["disposition"], given.get("superseded_by")
    return given.get("call_id", call_id) == call_id and (isinstance(by, str) if d == "superseded" else by is None) \
        and given.get("retry", resolution.RETRY[d]) == resolution.RETRY[d] \
        and all(given.get(t) is None or isinstance(given[t], str) and len(given[t]) <= resolution.TEXT_MAX for t in ("evidence", "note")) \
        and bounds.size(given) <= bounds.RESOLUTION


def uncertain(row: dict) -> bool:
    return bool(row["results"]) and row["results"][-1][0] == "uncertain"


def fence(tool: Any, s: Any, row: dict) -> str | None:
    """The fence that holds for the call (tool.md §6), or None. Each is permanent: ``deadline``, the backend's
    own refusal of a request older than the deadline declared for the call, passed since its last attempt
    ended; ``process_gone``, every local process of it proven ended (``gone``); ``version``, its version
    condition no longer holding at a backend whose versions never come back (``outdated``)."""
    if passed_deadline(row):
        return "deadline"
    gone = hook(tool, "gone")
    if gone is not None and workers_done(row) and gone(s, row) is True:
        return "process_gone"
    outdated = hook(tool, "outdated")
    if outdated is not None and outdated(s, row) is True:
        return "version"
    return None


def check(tool: Any, s: Any, row: dict, disposition: Any, evidence: Any = None, by: Any = None) -> dict:
    """``{allowed: True, basis, fenced, result? | kept: False}`` or ``{allowed: False, why, fenced, resolution?}``.
    It observes only (tool.md §5, C3): what the ledger and the state keep, never the backend; the ``reconcile`` hook is
    ``reconcile``'s alone, which records what it finds (then this answers ``already_resolved``). ``not_happened`` only
    on evidence about this call: nothing sent (``never_started``), no outside effect at all (``no_effect``), or the
    caller's inspection while the call is fenced (``inspected``); never a timeout, a gone Worker or a passed deadline
    alone. ``superseded`` only under every condition of tool.md §6. ``happened`` goes with the result the Tool received
    and kept, or ``kept: False`` (C4)."""
    fenced = fence(tool, s, row)

    def said(**x: Any) -> dict:
        return {**x, "fenced": fenced}
    if row["resolution"] is not None:
        return said(allowed=False, why="already_resolved", resolution=row["resolution"])
    if not uncertain(row):
        return said(allowed=False, why="not_uncertain")
    if disposition == "happened":  # the principal's statement; the result the ledger kept goes with it, if there is one
        result = kept_result(row)
        return said(allowed=True, basis="statement", **({"result": result} if result is not None else {"kept": False}))
    if disposition == "not_happened":
        if row.get("never_started"):
            return said(allowed=True, basis="never_started")
        if row["identity"]["op"] in ops_of(tool, "EFFECT_FREE") | ops_of(tool, "READS"):
            return said(allowed=True, basis="no_effect")
        if fenced is None:
            return said(allowed=False, why="may_still_complete")
        return said(allowed=True, basis="inspected") if evidence else said(allowed=False, why="evidence_required")
    if fenced is None:
        return said(allowed=False, why="may_still_complete")
    return said(allowed=True, basis="superseded") if superseding(tool, s, row, by) else said(allowed=False, why="not_superseding")


def superseding(tool: Any, s: Any, row: dict, by: Any) -> bool:
    """``by`` covers the call (tool.md §6, "Closings"): its operation is ``SUPERSEDABLE``; ``by`` is a later call of the
    same Tool through the same end, of the same operation and target (resource and scope), settled by the backend's
    own answer, not by a resolution; and that answer, as recorded, shows the effect the first call asked for achieved
    (``achieved``)."""
    op, achieved = row["identity"]["op"], getattr(tool, "achieved", None)
    if op not in ops_of(tool, "SUPERSEDABLE") or not callable(achieved) or not isinstance(by, str) or by == row["call_id"]:
        return False
    later = ledger().row(by)
    if later is None or later["resolution"] is not None or later["seq"] <= row["seq"] or uncertain(later) \
            or {k: later["identity"][k] for k in ("tool", "end", "op", "target")} != {k: row["identity"][k] for k in ("tool", "end", "op", "target")}:
        return False
    record = getattr(s, "record", ())
    first = next((k for k in record if k.call_id == row["call_id"]), None)
    kept = next((k for k in record if k.call_id == by and P.ref(k.job.via) == row["identity"]["end"]), None)
    return first is not None and kept is not None and kept.out is not None and P.outcome(kept.out) == "ok" \
        and achieved(s, first.job.req, kept.job.req, kept.out["ok"]) is True


def reconciled(tool: Any, s: Any, held: Ledger, row: dict) -> tuple[dict, dict | None]:
    """``reconcile``: the Tool asks its backend about the call, once, and records a definite answer itself. Asked
    again after a lost Worker, the ledger's resolution answers and the backend is not asked."""
    if row["resolution"] is not None:
        return P.ok({"disposition": row["resolution"]["disposition"]}), row["resolution"]
    if not uncertain(row):
        return P.refused("unknown_call"), None
    try:
        found = tool.reconcile(s, row["call_id"], row)
    except runtime.NotHere:
        raise                               # another Worker asks
    except Exception as e:  # noqa: BLE001 — a backend that cannot be read: unknown, never a guess
        log.warning("reconcile of %s: %s", row["call_id"], type(e).__name__)
        found = "unknown"
    if found not in ("happened", "not_happened"):
        return P.ok({"disposition": "unknown"}), None
    kept = held.resolve(row["call_id"], {
        "resolution_id": "reconcile:" + row["call_id"], "call_id": row["call_id"], "disposition": found,
        "by": runtime.executor() or "local", "at": now_ms(), "basis": "reconciled", "retry": resolution.RETRY[found]})
    return P.ok({"disposition": kept["disposition"]}), kept


def kept_result(row: dict) -> dict | None:
    """The outside result the Tool received for the call and the ledger kept, as ``check_effect`` shows it; None when
    it received none (its attempt gave no answer, or answered ``uncertain`` itself) or kept none (``retain_results``)."""
    if not row["body"]:
        return None
    body = json.loads(row["body"])
    return None if P.is_answer(body) and P.outcome(body) == "uncertain" else shown_result(row)


def shown_result(row: dict) -> dict:
    """What the ledger kept of the result, as an answer can carry it: cut beyond half of what is
    reserved for that answer. The operator reads the whole (``entelia-effects effects --bodies``)."""
    return bounds.fit(P.ok(json.loads(row["body"])), bounds.RESOLUTION // 2, ran=True)["ok"]


def workers_done(row: dict) -> bool:
    """It was invoked, and no Worker is in an invocation of it any more (``lose`` applied)."""
    return bool(row["attempts"]) and all(a["outcome"] is not None for a in row["attempts"])


def passed_deadline(row: dict) -> bool:
    """The backend's guarantee holds by now. It is counted from the end of the Worker's invocation, not
    from its reservation: the Worker may have sent the request at any moment in between."""
    deadline = row["limits"].get("effect_deadline_ms")
    return deadline is not None and workers_done(row) and now_ms() > max(a["ended"] for a in row["attempts"]) + deadline
