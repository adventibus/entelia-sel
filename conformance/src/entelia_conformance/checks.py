"""Contract checkers over a committed history (docs/spec/programs.md §15). Each takes the states
after every journal prefix ``J≤0 … J≤L`` (``history``) and returns the violations found. They check
what the SEL contracts say about committed data and ownership, on the retained history; they do not
replace the Engine oracle, which checks the history against the DEM.

- ``tool_records`` (SEL4 T1–T3): per Tool executor, an entry per ``(c̄, κ)``; entries are never
  removed; ``done`` and ``uncertain`` never change; an intent keeps its request; a non-repeatable
  operation enters the record as an intent, never directly as done (H_NR's precondition);
- ``ingress`` (SEL7.3 I0–I4, ``ResultsGrounded``): per User executor, request identity
  ``(session, seq)`` by request-identity.md revision 5 §7, from the committed states and, when the
  history comes with it, the input evidence (``taken``; see ``ingress`` for what each source shows);
- ``table_granted`` (SEL7 TableGranted): a session registry holds exactly the names its principal
  is allowed, each an end leading to a service of that name (``ui``: the session's own);
- ``member_records`` (SEL5.4, SEL-12): every member a registry records has it as its parent;
- ``acyclic`` (SEL-A, optional): the parent relation has no cycle;
- ``interaction`` (SEL10 through ``U``'s mirror, SEL-03 revision 2 §6), with the journal's records;
- ``confinement`` (SEL21, SEL-21 on this configuration): no channel joins members of sessions of two
  different principals; every Workspace scope and every Auth binding reachable from a session is
  its principal's.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from collections import OrderedDict
from collections.abc import Sequence
from typing import Any, Callable, TypeGuard

from entelia import codec
from entelia.standard import StandardExecutor
from entelia_std.protocol import state_of

from .layout import shown

CLASSES = ("read", "idempotent", "deduplicated", "nonrepeatable")  # least to most demanding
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
                self.states[cre] = (s[0], shown(*s))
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


def resolution(out: Any) -> str | None:
    """The disposition by which an unknown effect was settled, if ``out`` is the answer that says so."""
    said = (out.get("ok") or {}).get("resolved") if isinstance(out, dict) and isinstance(out.get("ok"), dict) else None
    if said == "happened":
        return said
    refused = out.get("refused") if isinstance(out, dict) else None
    if isinstance(refused, dict) and refused.get("why") == "resolved":       # README §1's form
        return refused.get("disposition")
    # the text form a history recorded before README §1's refusal form
    return refused.removeprefix("resolved: ") if isinstance(refused, str) and refused.startswith("resolved: ") else None


def resolved(e: dict, n: dict, now: list[dict]) -> bool:
    """The entry ``e``, unknown, became ``n`` by a resolution answered in the same state ``now``: ``intent(q)``
    became ``done(q, r)`` (T0)."""
    said = resolution(n.get("out"))
    return said is not None and n["st"] == "done" and {**n, "st": e["st"], "out": e["out"]} == e and any(
        x["req"].get("op") == "record_resolution" and x["req"].get("call_id") == e.get("call_id") and "ok" in (x.get("out") or {})
        and x["req"]["resolution"].get("disposition") == said for x in now)


def tool_records(h: list[Snapshot]) -> list[str]:
    """SEL4 T0 on the states alone (``tools.ToolContract`` has T0–T3 with the journal): ``low`` per caller end never decreases and rises
    only by reading a ``release`` of exactly the new bound through that end; a ``done`` entry goes
    only below its end's ``low``, or with its closed channel (T0″), as ``low`` then does; an ``intent`` or ``uncertain`` entry never goes (T0: a release ends
    no responsibility for an unsettled invocation); no entry is created below ``low``; a ``done`` or
    ``uncertain`` entry never changes, nor any entry's request; a non-repeatable entry starts as an
    intent. An unknown effect becomes ``done`` by its resolution alone. Each violation is tagged ``[tool/<rule>]``."""
    bad = []

    def fail(tag: str, text: str) -> None:
        bad.append(f"[tool/{tag}] {text}")

    known: set[str] = set(h[0].channels) if len(h) else set()  # every channel the history has had
    for i in range(1, len(h)):
        known |= set(h[i].channels)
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
            def closed(v: str) -> bool:  # a channel of the history leaves the state only by a close
                ch = key(json.loads(v)["chan"])
                return ch in known and ch not in h[i].channels

            if any(v not in low and not closed(v) for v in low0):
                fail("low-removed", f"J≤{i} {cre}: a low removed")
            if before and before[1].get("effect") != after.get("effect"):
                was, is_ = before[1].get("effect"), after.get("effect")
                if not (t == "std.model" and was in CLASSES and is_ in CLASSES and CLASSES.index(is_) > CLASSES.index(was)):
                    fail("effect-changed", f"J≤{i} {cre}: its effect class changed")  # SEL4: one class; a Model's only ever stricter
            for k, e in old.items():
                n = now.get(k)
                if n is None:
                    gone = closed(json.dumps(e["via"], sort_keys=True))
                    if not _below(e, low) and not gone:
                        fail("entry-removed", f"J≤{i} {cre}: entry {k} removed")
                    elif e["st"] != "done":
                        fail("unsettled-removed", f"J≤{i} {cre}: an {e['st']} entry {k} removed by a release or a close (T0)")
                elif e["st"] == "uncertain" and n["st"] == "done":  # settled: by whoever may, or by the operator for a caller that is gone
                    both = [h[i - 1].owner({**e["via"], "sign": sign}) for sign in "+-"]
                    if not (resolved(e, n, after["record"]) or resolution(n["out"]) and both == [cre, cre]):
                        fail("entry-changed", f"J≤{i} {cre}: the unknown effect {k} is done, with no resolution")
                elif e["st"] in ("done", "uncertain") and n != e:
                    fail("entry-changed", f"J≤{i} {cre}: a {e['st']} entry {k} changed")
                elif e["req"] != n["req"]:
                    fail("request-changed", f"J≤{i} {cre}: the request of {k} changed")
            for k, n in now.items():
                if k not in old and _below(n, low):
                    fail("created-below", f"J≤{i} {cre}: entry {k} created below its end's low")
                op = n["req"].get("op")
                nr = (t, op) in NONREPEATABLE or after.get("effect") == "nonrepeatable"
                if k not in old and nr and n["st"] != "intent":
                    fail("nonrepeatable-start", f"J≤{i} {cre}: non-repeatable {k} entered as {n['st']}, not as an intent")
    return bad


LANE = 1024  # the numbers one granted lane holds (R2)
CONTROL = {"respond", "stop", "close", "end", "resolve", "steer", "inspect"}  # control requests (R9); every other op is work
# R9's byte bounds, from the Engine's ``max_request_bytes`` (16 MiB): a commit carries its data in
# base64, beside an envelope, and the state several times (request-identity.md R9).
PAYLOAD = ((16 << 20) - (64 << 10)) * 3 // 4  # the bytes of data one commit can carry
STATE, CONTENT, ANSWER = PAYLOAD * 9 // 40, PAYLOAD // 11, PAYLOAD // 108  # a state; a file's content; an Agent's answer
SMALL, OPENING = 1 << 10, 8 << 10  # any other answer; a conversation being made
RESULT, QUESTION, RESOLUTION = PAYLOAD // 48, PAYLOAD // 360, 16 << 10  # a service's answer; a question; a resolution


def held_bytes(x: dict) -> int:
    """The bytes ``U``'s state takes in a commit."""
    return len(codec.encode({"type": "std.session", "state": x}))


def room_of(r: dict) -> int:
    """R9: what a request may still add to the state: the room reserved for its answer."""
    op = r.get("op")
    if r.get("status") == "done":
        return 0
    if op == "file" and r.get("status") == "dispatched" and r["file"]["op"] in ("read", "list"):
        return CONTENT
    if op == "respond":
        return 2 * len(codec.encode(r.get("answer"))) + SMALL
    rooms: dict[str | None, int] = {"task": OPENING + ANSWER, "message": ANSWER, "refresh": ANSWER, "open": OPENING,
                                    "steer": ANSWER, "configure": ANSWER, "inspect": ANSWER, "resolve": RESOLUTION + SMALL}
    return rooms.get(op, SMALL)


def reserved_bytes(x: dict) -> int:
    return sum(room_of(r) for r in (x.get("requests") or {}).values())


def brief(v: Any) -> Any:
    """R9: what a dispatched request keeps of what it carried: a text of more than 256 characters by
    its length and digest."""
    if isinstance(v, dict):
        return {k: brief(x) for k, x in v.items()}
    if isinstance(v, str) and len(v) > 256:
        return {"sha256": hashlib.sha256(v.encode()).hexdigest(), "chars": len(v)}
    return v


LIMITS = {  # R9's defaults (deployment settings ``session_limits``; tests pass small ones)
    "open_work_lanes": 16,       # open work lanes per owner
    "work_lanes": 64,            # work lanes per session, open or closed, not yet dropped
    "open_control_lanes": 1,     # open control lanes per owner
    "closed_control_lanes": 4,   # closed control lanes per owner, not yet dropped
    "entries": 4096,             # entries per session, work and control
    "entries_headroom": 256,     # work stops this many entries below ``entries``
    "bytes": STATE,              # the state's bytes, with the room reserved for answers
    "bytes_headroom": STATE // 8,  # work stops this many bytes below ``bytes`` (a question, half of it)
    "control": 64 << 10,         # the most one control request needs with its answer
}


def ingress(h: Sequence[Snapshot], allow: Callable[[str, str], bool],
            taken: Callable[[int], list[dict]] | None = None, limits: dict | None = None) -> list[str]:
    """SEL7.3 I0–I4 and ``ResultsGrounded`` on every User executor ``U``, on the state of
    request-identity.md revision 5 (``next_seq``, ``lanes``, ``requests`` keyed by the decimal
    ``seq``), by its §7. It imports nothing from the implementation: every expectation
    below is the spec's. Each violation is tagged ``[ingress/<rule>]``.

    **Two sources.** The committed states, and, with ``taken``, the input evidence: ``taken(i)`` is
    the list of inputs commit ``i`` (``h[i-1] → h[i]``) took, in the commit's input order, each a
    body without its assertion plus ``by``, the principal its token was minted for (and ``alias``,
    the input's target; an item without one applies to every ``U``). R0 is applied to them: the
    inputs in their order, each against the state the earlier ones left, except authorization
    (Allow and the delegations), a release's ``done`` check and a lane's use, read from ``h[i-1]``.
    With ``taken``, a commit for which it returns nothing took no input, so any change that needs
    one is reported.

    **Rules** (``limits``: R9's, default ``LIMITS``):

    - ``counter``: ``next_seq`` never falls; the new lanes tile ``[old next_seq, new next_seq)``,
      ``LANE`` numbers each; no two lanes overlap and none passes ``next_seq``; a new ``U`` holds no
      lane. Evidence: each new lane is granted by a ``reserve`` taken by the commit whose ``at`` is
      ``next_seq`` at its place, whose principal is the owner and whose ``kind`` (default ``work``)
      is the lane's; ``next_seq`` is where the granted reserves leave it.
    - ``lane``: a lane keeps ``owner``, ``kind``, ``from``, ``to``; ``from ≤ low ≤ to``; ``low`` never
      falls; ``open`` never returns to true; ``over`` is set only on a finished lane (``low = to``)
      and never cleared; ``by`` changes only with ``low``.
    - ``release``: a raised ``low`` names in ``by`` the lane's owner (with the ``release``
      delegation if not the principal) or the principal, with Allow, by the earlier state's
      delegations; a lane granted in the commit is not released in it. Evidence: ``low``/``by`` are
      exactly what the admissible ``release`` inputs taken by the commit leave (``below`` the new
      ``low``, ``by`` the last one's principal); a release over an entry not ``done`` in the earlier
      state (nor a response to a question settled there), or named by an outstanding call, or over a request taken earlier in the same commit, is
      inadmissible. **States alone cannot show that a release was taken**: without ``taken`` a
      forged acknowledgement (``low = to``, ``by`` the principal, no input) passes; with ``taken`` it
      is reported.
    - ``lane-close``: a lane granted in the commit is not closed in it. Evidence: ``open`` falls only
      by a ``lane_close`` input for that lane, from its owner (with the ``lane_close`` delegation) or
      the principal, with Allow, on a lane of the earlier state. A ``close {conversation}`` request
      closes no lane. Without ``taken`` a closing is not checked.
    - ``reserve`` (R7, R9): a new lane's owner is the principal or holds a ``reserve`` delegation in
      the earlier state, with Allow; the lane limits hold for each owner that got a lane (checked on
      the resulting state, which a correct intake never exceeds); entries: a commit whose new entries
      are all work leaves at most ``entries − entries_headroom``; one with no new ``end`` at most
      ``entries``; the same for ``bytes`` when no result is new in the commit (results may exceed it:
      accepted requests keep their responsibilities); after an ``end`` entry was recorded, no new
      work lane, work entry, ``stop``, ``close`` or ``resolve``, and no second ``end`` under another ``seq``.
      Evidence, at each input's place: the entry counts per request (work below the headroom,
      control below the limit, ``end`` always); a release or ``lane_close`` admissible by R4/R10 is
      applied (no limit refuses it); a control request admissible by R3/R7/R9 is taken whenever the
      entry count is under the limit and the bytes have room for one more body.
    - ``lane-removed``: a lane disappears only if the earlier state had it finished and ``over``.
    - ``placement``: every key is the decimal form of a ``seq`` (equal to the entry's own ``seq``,
      if recorded) lying in ``[low, to)`` of a lane owned by the entry's ``by``; a control lane holds
      only control requests, a work lane only work; a new entry's lane existed and was open in the
      earlier state; a new ``U`` holds no entry. Evidence: the commit took a request input for it,
      on its lane, by its ``by``, with its ``op``, at a place where the lane was open, ``seq`` in
      ``[low, to)``, and authorized.
    - ``entry-removed``: an entry goes only if its lane's ``low`` rose past it in the commit, it was
      ``done`` in the earlier state (or is a response whose question was settled there: it has no
      result and never will; I0 lets an acknowledgement retire an accepted or dispatched entry),
      and no call of the earlier state names it.
    - ``results``: a recorded result (``out`` not ``None``) never changes or goes while its entry
      stays; a result new in a commit is for a ``seq`` not retired at its end.
    - ``existing`` (I1, I2, I4): principal and alias never change; delegations only grow, each new
      one with the principal's ``delegate`` entry new in the commit; an entry keeps ``digest``,
      ``by``, ``op``; its status only advances; a new entry is of its ``by`` with Allow, as the
      principal or under a delegation of the earlier state; a dispatch is the one call carrying the
      accepted request, to an Agent of the session's registry; a new conversation is the answer of
      an ``open`` entry done in that commit.

    **Boundary.** The assertion is never committed, by design: whether an input was genuinely
    authenticated is shown by the negative integration tests, not here. ``by`` in the evidence is
    trusted as the deployment recorded it. The byte limits are checked on the bytes of the state
    itself, as it is committed, with the room R9 reserves. A request refused only for bytes,
    followed in the same commit by a release over its ``seq``, is reported (the stricter reading:
    the checker cannot tell that refusal from an admission it would have to refuse to release).

    **Readings** where the spec leaves a choice (the stricter one each time):
    - §7 rule 5 says no limit refuses a control request, R9 (revision 5) that control entries count
      toward the session limits and only the headroom is theirs: a control request may be refused
      at the session limit, never at the work headroom; ``end`` and a release never;
    - "work stops at" a limit: the total after taking the request stays within it;
    - a lane is dropped only if finished *and* marked ``over`` in the earlier state (R5's two
      transitions; rule 6 names only "finished");
    - lane limits count lanes by their ``open`` flag (a finished lane not closed is open);
    - any ``out`` other than ``None`` is a recorded result;
    - ``end`` is admitted once an ``end`` entry was ever recorded in the retained history (``U``'s
      own ending flag is not read); an outstanding call is any call of the earlier state naming the
      entry's ``seq``;
    - a new conversation is opened only by an ``open`` entry done in that commit."""
    lim = {**LIMITS, **(limits or {})}
    bad: list[str] = []
    ends: dict[str, set] = {}  # U → the seqs of every ``end`` entry recorded so far
    for cre, x in (h[0].of("std.session").items() if len(h) else []):
        ends[cre] = _ends(x)
    for i in range(1, len(h)):
        s = h[i]
        ev = None if taken is None else list(taken(i) or [])
        for cre, after in s.of("std.session").items():
            before = h[i - 1].states.get(cre)
            seen = ends.get(cre, set())
            if before is None or before[0] != "std.session":
                if _lanes(after):
                    bad.append(f"[ingress/counter] J≤{i} {cre}: a new U holds lanes no reserve granted")
                if after.get("requests"):
                    bad.append(f"[ingress/placement] J≤{i} {cre}: a new U holds entries no request made")
            else:
                covered = getattr(taken, "aliases", None)  # evidence complete for these U only (``evidence``)
                inputs = None if ev is None or (covered is not None and after.get("alias") not in covered) \
                    else [x for x in ev if x.get("alias", after.get("alias")) == after.get("alias")]
                bad += _ingress_commit(s, i, cre, before[1], after, allow, {**lim, **_committed(after)}, bool(seen), inputs)
            now = _ends(after)
            ends[cre] = seen | now
            if any((after.get("requests") or {})[k].get("by") != after.get("principal") for k in now - seen if seen):
                bad.append(f"[ingress/reserve] J≤{i} {cre}: a later end not of the principal ({sorted(ends[cre], key=int)})")
    return bad


def _committed(x: dict) -> dict:
    """The limits a ``U`` of format 7 committed at its creation (session.md §9), under this checker's names."""
    given = x.get("limits") if isinstance(x.get("limits"), dict) else {}
    return {{"control_headroom": "entries_headroom"}.get(k, k): v for k, v in given.items() if k in (*LIMITS, "control_headroom")}


def _lanes(x: dict) -> dict[str, Any]:
    return x.get("lanes") or {}


def _ends(x: dict) -> set:
    return {k for k, r in (x.get("requests") or {}).items() if r.get("op") == "end"}


def _seq(k: Any) -> int | None:
    """The ``seq`` a record key is the decimal form of, or ``None``."""
    if isinstance(k, str) and k.isascii() and k.isdigit() and str(int(k)) == k:
        return int(k)
    return None


def _kind(op: Any) -> str:
    return "control" if op in CONTROL else "work"


def _int(v: Any) -> TypeGuard[int]:
    return isinstance(v, int) and not isinstance(v, bool)


def _holding(lanes: dict, seq: int) -> tuple[str, dict] | None:
    """The lane with ``low ≤ seq < to``, if any."""
    return next(((n, l) for n, l in lanes.items() if l["low"] <= seq < l["to"]), None)


def _retired(x: dict, seq: int) -> bool:
    """§2: ``seq`` is retired iff ``seq < next_seq`` and no lane has ``low ≤ seq < to``."""
    return seq < x.get("next_seq", 0) and _holding(_lanes(x), seq) is None


def _may(b: dict, allow: Callable[[str, str], bool], u: Any, scope: str | None) -> bool:
    """``u`` may use ``scope`` in the session, by Allow and the earlier state's delegations (R7)."""
    return allow(u, f"session:{scope}") and (
        u == b["principal"] or any(d == u and scope in sc for d, sc in b.get("delegations", [])))


def _on_lane(b: dict, allow: Callable[[str, str], bool], u: Any, lane: dict, scope: str) -> bool:
    """R7: a delegate acts (release, ``lane_close``) only on lanes it owns; the principal on any."""
    return _may(b, allow, u, scope) and (u == b["principal"] or u == lane["owner"])


def _names(calls: list, k: str) -> bool:
    return any(str(c.get("request")) == k for c in calls)


def _ingress_commit(s: Snapshot, i: int, cre: str, b: dict, a: dict, allow: Callable[[str, str], bool],
                    lim: dict, ended: bool, inputs: list[dict] | None) -> list[str]:
    bad: list[str] = []

    def fail(tag: str, text: str) -> None:
        bad.append(f"[ingress/{tag}] J≤{i} {cre}: {text}")

    L0, L1 = _lanes(b), _lanes(a)
    R0, R1 = b.get("requests") or {}, a.get("requests") or {}
    n0, n1 = b.get("next_seq", 0), a.get("next_seq", 0)
    new_lanes = sorted((n for n in L1 if n not in L0), key=lambda n: L1[n]["from"])
    new_entries = [k for k in R1 if k not in R0]

    # ---- existing (I1, I2, I4) -------------------------------------------------------------
    if (b["principal"], b["alias"]) != (a["principal"], a["alias"]):
        fail("existing", "principal or alias changed")
    d0, d1 = b.get("delegations", []), a.get("delegations", [])
    if d0 != d1[:len(d0)]:
        fail("existing", "a delegation removed or changed")
    for d in d1[len(d0):]:
        if not any(R1[k].get("op") == "delegate" and R1[k].get("by") == a["principal"] for k in new_entries):
            fail("existing", f"delegation {d} added without the principal's request")
    for k, r in R0.items():
        n = R1.get(k)
        if n is None:
            continue
        if (n.get("digest"), n.get("by"), n.get("op")) != (r.get("digest"), r.get("by"), r.get("op")):
            fail("existing", f"request {k} changed")
        if ORDER.get(n.get("status"), -1) < ORDER.get(r.get("status"), -1):
            fail("existing", f"request {k} went back from {r.get('status')} to {n.get('status')}")
        if r.get("out") is not None and n.get("out") != r["out"]:
            fail("results", f"the recorded result of {k} changed")
        if r.get("status") != "dispatched" and n.get("status") == "dispatched":  # I1
            bad += _tagged("existing", _dispatch(s, i, cre, a, k, n))
    for k in new_entries:
        n = R1[k]
        if n.get("status") == "dispatched":  # I1: acceptance and dispatch in one commit
            bad += _tagged("existing", _dispatch(s, i, cre, a, k, n))
        u, op = n.get("by"), n.get("op")
        if not allow(u, f"session:{op}"):
            fail("existing", f"request {k} of {u} recorded without Allow")
        if u != b["principal"] and not any(d == u and op in sc for d, sc in d0):
            fail("existing", f"request {k} of {u}, neither the principal nor delegated for {op}")
    for c, conv in (a.get("conversations") or {}).items():  # opened only by its admitted ``open``, or its ``task``
        if c in (b.get("conversations") or {}):
            continue
        opener = [k for k in new_entries if R1[k].get("op") == "open" and R1[k].get("status") == "done"
                  and R1[k].get("out") == {"ok": {"conversation": c}}] \
            + [k for k in R0 if k in R1 and R1[k].get("op") == "open" and R0[k].get("status") != "done"
               and R1[k].get("status") == "done" and R1[k].get("out") == {"ok": {"conversation": c}}] \
            + [k for k in R1 if R1[k].get("op") == "task" and conv.get("once") and R1[k].get("conversation") == c
               and R1[k].get("status") == "dispatched" and (R0.get(k) or {}).get("status") != "dispatched"]
        if len(opener) != 1:
            fail("existing", f"conversation {c} opened without its open request")
        else:
            bad += _tagged("existing", _agent(s, i, cre, a, opener[0], conv["end"]))

    # ---- counter -----------------------------------------------------------------------------
    if n1 < n0:
        fail("counter", f"next_seq fell from {n0} to {n1}")
    at = n0
    for n in new_lanes:
        l = L1[n]
        if l["from"] != at or l["to"] != at + LANE:
            fail("counter", f"new lane {n} is [{l['from']}, {l['to']}), not [{at}, {at + LANE})")
        at = max(at, l["to"])
    if at != n1:
        fail("counter", f"next_seq moved {n0} → {n1}, not by the lanes granted")
    spans = sorted((l["from"], l["to"], n) for n, l in L1.items())
    for (f0, t0, x0), (f1, _, x1) in zip(spans, spans[1:]):
        if f1 < t0:
            fail("counter", f"lanes {x0} and {x1} overlap")
    for n, l in L1.items():
        if l["to"] > n1:
            fail("counter", f"lane {n} passes next_seq {n1}")

    # ---- lane ----------------------------------------------------------------------------------
    for n, l in L1.items():
        if l.get("kind") not in ("work", "control"):
            fail("lane", f"lane {n} of kind {l.get('kind')!r}")
        if not (l["from"] <= l["low"] <= l["to"]):
            fail("lane", f"lane {n} has low {l['low']} outside [{l['from']}, {l['to']}]")
        if l.get("over") and l["low"] != l["to"]:
            fail("lane", f"lane {n} marked over, not finished")
        o = L0.get(n)
        if o is None:
            if l["low"] != l["from"] or l.get("by") is not None:
                fail("release", f"lane {n} released in the commit that granted it")
            if not l.get("open"):
                fail("lane-close", f"lane {n} closed in the commit that granted it")
            continue
        if any(o.get(f) != l.get(f) for f in ("owner", "kind", "from", "to")):
            fail("lane", f"lane {n} changed its owner, kind or range")
        if l["low"] < o["low"]:
            fail("lane", f"lane {n}: low fell from {o['low']} to {l['low']}")
        if l.get("open") and not o.get("open"):
            fail("lane", f"lane {n} opened again")
        if o.get("over") and not l.get("over"):
            fail("lane", f"lane {n} no longer marked over")
        if l["low"] == o["low"] and l.get("by") != o.get("by"):
            fail("lane", f"lane {n}: by changed without a release")
        if l["low"] > o["low"] and not _on_lane(b, allow, l.get("by"), o, "release"):
            fail("release", f"lane {n} released to {l['low']} by {l.get('by')}, neither its owner (R7) nor the principal, or not allowed")

    # ---- lane-removed ----------------------------------------------------------------------
    for n, o in L0.items():
        if n not in L1 and not (o["low"] == o["to"] and o.get("over")):
            fail("lane-removed", f"lane {n} dropped, not finished and marked over in the earlier state")

    # ---- placement, entry-removed, results ------------------------------------------------
    for k, r in R1.items():
        q = _seq(k)
        if q is None or ("seq" in r and r["seq"] != q):
            fail("placement", f"entry {k!r} is not keyed by the decimal form of its seq")
            continue
        held = _holding(L1, q)
        if held is None:
            fail("placement", f"entry {k} lies in no lane's [low, to)")
            continue
        n, l = held
        if l["owner"] != r.get("by"):
            fail("placement", f"entry {k} of {r.get('by')} in lane {n} of {l['owner']}")
        if l.get("kind") != _kind(r.get("op")):
            fail("placement", f"{_kind(r.get('op'))} entry {k} ({r.get('op')}) in {l.get('kind')} lane {n}")
        if k not in R0:
            o = L0.get(n)
            if o is None or not o.get("open"):
                fail("placement", f"entry {k} taken on lane {n}, which was not open in the earlier state")
    for k, r in R0.items():
        if k in R1:
            continue
        q = _seq(k)
        o = _holding(L0, q) if q is not None else None
        l = L1.get(o[0]) if o else None
        if o is None or l is None or not (o[1]["low"] <= q < l["low"]):
            fail("entry-removed", f"entry {k} removed, its lane's low not raised past it")
        elif r.get("status") != "done" and not _question_settled(b, r):
            fail("entry-removed", f"entry {k} removed while {r.get('status')} in the earlier state")
        elif _names(b.get("calls", []), k):
            fail("entry-removed", f"entry {k} removed while a call names it")
    for k, r in R1.items():
        q = _seq(k)
        if r.get("out") is not None and (k not in R0 or R0[k].get("out") is None) and q is not None and _retired(a, q):
            fail("results", f"result recorded for retired seq {k}")
    for k, r in R0.items():
        if k in R1 and r.get("out") is not None and R1[k].get("out") is None:
            fail("results", f"the recorded result of {k} removed while its entry stays")

    # ---- reserve (R7, R9) ------------------------------------------------------------------
    for n in new_lanes:
        if not _may(b, allow, L1[n]["owner"], "reserve"):
            fail("reserve", f"lane {n} granted to {L1[n]['owner']}, neither the principal nor delegated for reserve, or not allowed")
    owners = {L1[n]["owner"] for n in new_lanes}
    for u in owners:
        mine = [l for l in L1.values() if l["owner"] == u]
        got = {L1[n]["kind"] for n in new_lanes if L1[n]["owner"] == u}
        if "work" in got and sum(l["kind"] == "work" and l.get("open") for l in mine) > lim["open_work_lanes"]:
            fail("reserve", f"{u} holds more than {lim['open_work_lanes']} open work lanes")
        if "control" in got and (sum(l["kind"] == "control" and bool(l.get("open")) for l in mine) > lim["open_control_lanes"]
                                 or sum(l["kind"] == "control" and not l.get("open") for l in mine) > lim["closed_control_lanes"]):
            fail("reserve", f"{u} holds more than {lim['open_control_lanes']} open or {lim['closed_control_lanes']} closed control lanes")
    if any(L1[n]["kind"] == "work" for n in new_lanes) and sum(l["kind"] == "work" for l in L1.values()) > lim["work_lanes"]:
        fail("reserve", f"more than {lim['work_lanes']} work lanes in the session")
    kinds = {_kind(R1[k].get("op")) for k in new_entries}
    has_end = any(R1[k].get("op") == "end" for k in new_entries)
    if kinds == {"work"} and len(R1) > lim["entries"] - lim["entries_headroom"]:
        fail("reserve", f"work taken past {lim['entries'] - lim['entries_headroom']} entries ({len(R1)})")
    if new_entries and not has_end and len(R1) > lim["entries"]:
        fail("reserve", f"requests taken past {lim['entries']} entries ({len(R1)})")
    fresh = any(r.get("out") is not None and (k not in R0 or R0[k].get("out") is None) for k, r in R1.items())
    if new_entries and not fresh and not has_end:
        size = held_bytes(a) + reserved_bytes(a)
        work = lim["bytes"] - lim["bytes_headroom"] // 2  # a question read in the same commit may use the other half
        if kinds == {"work"} and size > work:
            fail("reserve", f"work taken past {work} bytes ({size})")
        if size > lim["bytes"]:
            fail("reserve", f"requests taken past {lim['bytes']} bytes ({size})")
    if ended:
        for n in new_lanes:
            if L1[n]["kind"] == "work":
                fail("reserve", f"work lane {n} granted after end")
        for k in new_entries:
            if _kind(R1[k].get("op")) == "work" or R1[k].get("op") in ("stop", "close", "resolve"):
                fail("reserve", f"{R1[k].get('op')} {k} taken after end")

    if inputs is not None:
        bad += _evidence(i, cre, b, a, allow, lim, ended, inputs, new_lanes, new_entries)
    return bad


def _evidence(i: int, cre: str, b: dict, a: dict, allow: Callable[[str, str], bool], lim: dict, ended: bool,
              inputs: list[dict], new_lanes: list[str], new_entries: list[str]) -> list[str]:
    """The commit's inputs walked in order (R0), each against the state the earlier ones left;
    authorization, the ``done`` check and lane use read from the earlier state ``b``."""
    bad: list[str] = []

    def fail(tag: str, text: str) -> None:
        bad.append(f"[ingress/{tag}] J≤{i} {cre}: {text}")

    L0, L1 = _lanes(b), _lanes(a)
    R0, R1 = b.get("requests") or {}, a.get("requests") or {}
    nxt = b.get("next_seq", 0)
    low = {n: l["low"] for n, l in L0.items()}
    by = {n: l.get("by") for n, l in L0.items()}
    open_ = {n: bool(l.get("open")) for n, l in L0.items()}
    granted: dict[str, dict] = {}  # new lanes, as granted in the walk
    released: set[str] = set()     # lanes some admissible release moved
    closed: set[str] = set()       # lanes an admissible lane_close closed
    gone: set[str] = set()         # earlier entries an admissible release dropped
    pending: dict[str, str] = {}   # seq → lane: requests taken (or to be taken) in this commit
    grounded: set[str] = set()     # new entries whose request input was admissible at its place
    count = len(R0)
    size = held_bytes(b) + reserved_bytes(b)  # with what the requests taken so far in this commit may need

    def lanes_of(u: str | None) -> list[tuple[str, bool]]:
        return [(l["kind"], open_[n]) for n, l in [*L0.items(), *granted.items()] if l["owner"] == u]

    for x in inputs:
        op, u, n = x.get("op"), x.get("by"), x.get("lane")
        if op == "reserve":
            if n in L1 and n not in L0 and n not in granted:
                l = L1[n]
                if x.get("at") != nxt or l["from"] != nxt:
                    fail("counter", f"lane {n} granted for a reserve whose at {x.get('at')} was not next_seq {nxt} at its place")
                if l["owner"] != u:
                    fail("counter", f"lane {n} of {l['owner']} granted for {u}'s reserve")
                if l.get("kind") != x.get("kind", "work"):
                    fail("counter", f"lane {n} of kind {l.get('kind')} granted for a {x.get('kind', 'work')} reserve")
                if not _may(b, allow, u, "reserve"):
                    fail("reserve", f"lane {n} granted to {u}, not authorized in the earlier state")
                mine = lanes_of(u)
                if l.get("kind") == "work":
                    if sum(k == "work" and o for k, o in mine) >= lim["open_work_lanes"] \
                            or sum(ll["kind"] == "work" for ll in [*L0.values(), *granted.values()]) >= lim["work_lanes"]:
                        fail("reserve", f"work lane {n} granted at a lane limit")
                    if ended:
                        fail("reserve", f"work lane {n} granted after end")
                elif sum(k == "control" and o for k, o in mine) >= lim["open_control_lanes"] \
                        or sum(k == "control" and not o for k, o in mine) >= lim["closed_control_lanes"]:
                    fail("reserve", f"control lane {n} granted at a control-lane limit")
                granted[n] = l
                open_[n] = True
                nxt = l["to"]
            continue
        if op == "lane_close":
            if n in L0 and _on_lane(b, allow, u, L0[n], "lane_close") and open_[n]:
                open_[n] = False
                closed.add(n)
            continue
        if op == "release":
            below = x.get("below")
            if n not in L0 or not _on_lane(b, allow, u, L0[n], "release") or not _int(below) \
                    or not low[n] < below <= L0[n]["to"]:
                continue
            under = [k for k in R0 if k not in gone and (at := _seq(k)) is not None and low[n] <= at < below]
            if any(R0[k].get("status") != "done" and not _question_settled(b, R0[k]) or _names(b.get("calls", []), k) for k in under) \
                    or any(m == n and low[n] <= int(q) < below for q, m in pending.items()):
                continue  # not settled in the view, named by a call, or taken in this very commit
            low[n], by[n] = below, u
            released.add(n)
            gone.update(under)
            count -= len(under)
            continue
        q = x.get("seq")  # a request: R3, R6, R7, R9
        if not _int(q) or n not in L0 or not open_[n] or L0[n]["owner"] != u or not low[n] <= q < L0[n]["to"] \
                or not _may(b, allow, u, op) or L0[n].get("kind") != _kind(op):
            continue
        k = str(q)
        if (k in R0 and k not in gone) or k in pending:
            continue  # a retry or a conflict: nothing new
        # a later ``end`` of the principal is taken after the first (session.md §8: closers asked again, a stopping
        # target left, an outcome reported); nothing else but control
        if ended and (_kind(op) == "work" or op in ("stop", "close", "resolve") or op == "end" and u != b["principal"]):
            if k in R1 and k not in R0:
                fail("reserve", f"{op} {k} taken after end")
            continue
        room = op == "end" or (count < lim["entries"] - (lim["entries_headroom"] if _kind(op) == "work" else 0))
        if k in R1 and k not in R0:
            if R1[k].get("op") != op or R1[k].get("by") != u:
                fail("placement", f"entry {k} is not the request taken for it ({op} of {u})")
            if not room:
                fail("reserve", f"{_kind(op)} request {k} taken at {count} entries, past its limit")
            grounded.add(k)
        elif room and op in CONTROL and size + lim["control"] <= lim["bytes"]:
            fail("reserve", f"control request {op} {k} refused with room left")
        elif not room:
            continue  # refused at the limit: correct, and nothing pending
        pending[k] = n
        count += 1
        size += len(json.dumps(x)) + SMALL + (CONTENT if op == "file" else 2 * len(json.dumps(x)) + OPENING + ANSWER)
        if op == "end":
            ended = True

    for n in new_lanes:
        if n not in granted:
            fail("counter", f"lane {n} granted with no reserve taken for it")
    if granted and nxt != a.get("next_seq", 0) or not granted and a.get("next_seq", 0) != b.get("next_seq", 0):
        fail("counter", f"next_seq {a.get('next_seq', 0)} is not where the reserves taken leave it ({nxt})")
    for n, o in L0.items():
        l = L1.get(n)
        if l is None:
            continue
        if (l["low"], l.get("by")) != (low[n], by[n]):
            if l["low"] != o["low"] or l.get("by") != o.get("by"):
                fail("release", f"lane {n} released to {l['low']} by {l.get('by')} without such an admissible release taken")
            else:
                fail("reserve", f"an admissible release of lane {n} to {low[n]} by {by[n]} refused")
        if o.get("open") and not l.get("open") and n not in closed:
            fail("lane-close", f"lane {n} closed without an admissible lane_close taken")
        if n in closed and l.get("open"):
            fail("reserve", f"an admissible lane_close of lane {n} refused")
    for k in new_entries:
        if k not in grounded:
            fail("placement", f"entry {k} with no admissible request taken for it at its place")
    return bad


def _tagged(tag: str, problems: list[str]) -> list[str]:
    """Prefixes each problem with the ``ingress`` rule it violates (request-identity.md §7)."""
    return [f"[ingress/{tag}] {p}" for p in problems]


def _dispatch(s: Snapshot, i: int, cre: str, x: dict, k: str, r: dict) -> list[str]:
    """I1 and effect correspondence: the dispatch is the call for ``k`` carrying the accepted
    request, to an Agent whose environment is an end to this session's registry ``R``."""
    if r["op"] == "respond":  # SEL-03: a response is dispatched as its one Respond on ι, not a call
        return []  # checked by ``interaction`` (rule ``respond``)
    calls = [c for c in x["calls"] if str(c.get("request")) == str(k)]  # a call names its request's seq
    if r["op"] == "file":  # the User API's files: one call, exactly the admitted one, through the
        # session's own scoped Workspace end (so the Workspace's scope bounds it)
        ends = [e for n, e in sorted(x["scoped"].items()) if (x["descs"].get(n) or {}).get("kind") == "workspace"]
        sent = {**(r.get("file") or {}), "origin": x["session"]}  # said to the ledger (external-effects.md X3)
        if len(calls) != 1 or brief(calls[0]["req"]) != sent or calls[0]["via"] not in ends[:1]:
            return [f"J≤{i} {cre}: dispatch of {k} is not one call carrying the accepted file request to the session's workspace"]
        return []
    wanted = {"op": r["op"], **({"text": r["text"]} if "text" in r else {}),
              **({"settings": r["settings"]} if r["op"] == "configure" and "settings" in r else {})}
    if r["op"] == "resolve":  # external-effects.md X4: who decides, as the assertion said, and under what
        given = r.get("resolve") or {}
        if not set(given) <= {"call_id", "disposition", "evidence", "note"}:
            return [f"J≤{i} {cre}: resolve {k} carries more than its request"]
        wanted = {**wanted, **given, "by": brief(r["by"]), "under": "principal" if r["by"] == x["principal"] else "delegation"}
    if len(calls) != 1 or brief(calls[0]["req"]) != wanted:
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
    reg = s.peer(x["r"]) if x["r"] else None
    if agent not in s.states:  # no executor of a standard state there: no target
        return [f"J≤{i} {cre}: dispatch of {k} not to a {x['target']['type']} of this session's registry"]
    env = s.states[agent][1].get("env")
    if s.states[agent][0] != x["target"]["type"] or not isinstance(env, dict) \
            or s.peer(env.get("endpoint", {"chan": {}, "sign": "+"})) != reg:
        return [f"J≤{i} {cre}: dispatch of {k} not to a {x['target']['type']} of this session's registry"]
    if s.states[agent][1].get("stream") not in (None, "", f"stream:{x.get('session')}:{(_chan(via) or '').replace(':', '.')}"):
        return [f"J≤{i} {cre}: dispatch of {k} with another conversation's stream reference"]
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
        if n == "home" and "home" in (target.get("session_fields") or []) and isinstance(v, str) and isinstance(x.get(n), str) \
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
        if kinds.get(name, {}).get("kind") in ("session", "provisioned") and (p := s.peer(end)) is not None:
            members.add(p)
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
            # a provisioned service with ``lend`` (session.md 26 December: a Sandbox) stays with U, as a scoped end
            lent = {v["name"]: v for v in svcs if v["kind"] == "provisioned" and v.get("lend") is not None}
            want = {v["name"]: v for v in svcs if v["kind"] != "scoped" and v["name"] not in lent}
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
                elif v["kind"] == "session" and (s.states[holder][0] if holder in s.states else "") != v["type"]:
                    bad.append(f"J≤{i} {r}: entry {name!r} does not lead to a {v['type']}")
                elif v["kind"] == "provisioned" and not _joined(s, holder, s.peer(sp["grants"][v["grant"]])):
                    # provenance: the provider the grant leads to made it (it keeps the spawn end)
                    bad.append(f"J≤{i} {r}: entry {name!r} does not lead to a child of the granted provider")
            for name, cl in (x.get("closers") or {}).items():  # U's own end for a configured end call
                v = want.get(name) or lent.get(name)
                to = x["scoped"].get(name) if name in lent else table.get(name)
                if v is None or v["kind"] != "provisioned" or cl["call"] != v.get("end") \
                        or (cl["st"] == "held" and (s.owner(cl["end"]) != u or to is None or s.peer(cl["end"]) != s.peer(to))):
                    bad.append(f"J≤{i} {u}: closer {name!r} is not its own end to the provisioned service with its configured call")
            if {n for n, v in {**want, **lent}.items() if v.get("end") is not None} != set(x.get("closers") or {}):
                bad.append(f"J≤{i} {u}: closers are not exactly the provisioned services with an end call")
            if rx.get("desc", {}) != {n: sp["descriptions"][n] for n in table if n in sp["descriptions"]}:
                bad.append(f"J≤{i} {r}: descriptions are not the Provider's for its names")
            if len(rx["admins"]) != 1 or s.owner(rx["admins"][0]) != r or s.peer(rx["admins"][0]) != u:
                bad.append(f"J≤{i} {r}: admin ends are not exactly its end toward U (AdminInitial)")
            if set(x["scoped"]) != {v["name"] for v in svcs if v["kind"] == "scoped"} | set(lent) \
                    or any(s.owner(e) != u for e in x["scoped"].values()) or set(x.get("lend") or {}) != set(lent):
                bad.append(f"J≤{i} {u}: scoped ends are not the allowed scoped services'")
            for v in svcs:  # provenance: a scoped end leads to the service its grant names
                e = x["scoped"].get(v["name"]) if v["kind"] == "scoped" else None
                if e is not None and s.peer(e) != s.peer(sp["grants"][v["grant"]]):
                    bad.append(f"J≤{i} {u}: scoped end {v['name']!r} does not lead to the granted service")
                e = x["scoped"].get(v["name"]) if v["name"] in lent else None
                if e is not None and not _joined(s, s.peer(e), s.peer(sp["grants"][v["grant"]])):
                    bad.append(f"J≤{i} {u}: lent end {v['name']!r} does not lead to a child of the granted provider")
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
            if not d:
                continue
            r = s.peer(d)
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
                o = s.peer(ref)
                p = member.get(o) if o is not None else None
                if p is not None and not (prefix == f"/users/{p}" or prefix.startswith(f"/users/{p}/")):
                    bad.append(f"J≤{i} scope {prefix} reachable from {p}'s session")
        for _, x in s.of("std.auth").items():
            for ref, principal, *_ in x["bound"]:  # [end, principal(, resources)]
                o = s.peer(ref)
                p = member.get(o) if o is not None else None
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
            found = packages.program(type_)()
            _programs[type_] = found if isinstance(found, StandardExecutor) else None
        except Exception:  # noqa: BLE001
            _programs[type_] = None
    return _programs[type_]


def _typed(prog: Any, data: list) -> Any:
    from entelia.wire import Payload
    found = codec.decode_typed(Payload.from_json(data))
    return prog.State.from_value(found[1]) if found else None


def _checked(prog: Any, before: Any, after: Any) -> list[str]:
    """A ``StandardExecutor`` declares its contract as ``check(before, after)``. It is asked here about whole
    commits, so a commit of several steps may pass through states it would not name."""
    if not isinstance(after, prog.State):
        return [f"committed data its program {prog.type} does not decode"]
    return [] if before is None or prog.check(before, after) else [f"{prog.type}: its check refuses this change"]


def declared_contracts(h: list[Snapshot]) -> list[str]:
    """Each program's own contract, ``check(before, after)``, on every change of a committed state. Nothing
    here is specific to a program: a third-party package is checked by what it declares."""
    bad: list[str] = []
    typed: dict[str, tuple[str, Any]] = {}
    for i, s in enumerate(h):
        now = {}
        for cre, (t, _) in s.states.items():
            prog = _program(t)
            if prog is None:
                continue
            raw, old = json.dumps(s.data[cre], sort_keys=True), typed.get(cre)
            now[cre] = old if old and old[0] == raw else (raw, _typed(prog, s.data[cre]))
            if now[cre] is not old:
                bad += [f"J≤{i} {cre}: {why}" for why in _checked(prog, old and old[1], now[cre][1])]
        typed = now
    return bad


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


class Evidence:
    """The inputs each commit took (``taken(i)``), and the ``U`` whose every input's fate is known (``aliases``)."""

    def __init__(self, by_record: dict[int, list[tuple[Any, dict]]], aliases: set) -> None:
        self.by_record, self.aliases = by_record, aliases

    def __call__(self, i: int) -> list[dict]:
        return [x for _, x in sorted(self.by_record.get(i, []), key=lambda t: t[0])]


def evidence(submitted: Sequence[dict], status: Callable[[dict], dict]) -> Evidence:
    """The input evidence ``ingress`` takes (request-identity.md §7), from what a test deployment
    recorded for each input it submitted: ``{alias, id, by, body}``, the body without its
    assertion, ``by`` the principal its token was minted for, ``id`` the Engine's input id.
    ``status(item)`` is ``GET /v1/external/{alias}/inputs/{id}``: an input belongs to commit ``i``
    only if it is ``committed`` with ``record = i`` (a rolled-back or fenced one belongs to no
    retained commit). Within a commit the inputs are in input-id order, the order the Engine offers
    pending inputs in; a deployment whose commits take them in another order passes its own.

    The answer's ``aliases`` are the ``U`` whose every recorded input has a known fate. Evidence is
    used for those only: for a ``U`` whose alias no longer answers (it ended and was unbound) or
    whose inputs went past the horizon, partial evidence would report inputs as missing, so that
    ``U`` is checked on its states alone, as without evidence."""
    by_record: dict[int, list[tuple[Any, dict]]] = {}
    known, unknown = set(), set()
    for item in submitted:
        st = status(item) or {}
        if st.get("status") in ("committed", "rolled_back", "fenced", "pending"):
            known.add(item["alias"])
        else:  # no answer (the alias unbound, or past the horizon): this U's evidence is incomplete
            unknown.add(item["alias"])
        if st.get("status") == "committed":
            body = {k: v for k, v in item["body"].items() if k != "assertion"}
            by_record.setdefault(st["record"], []).append((item["id"], {**body, "by": item["by"], "alias": item["alias"]}))

    return Evidence(by_record, known - unknown)  # only the U whose every input's fate is known are checked with it


def all_checks(h: list[Snapshot], allow: Callable[[str, str], bool], records: list[dict] | None = None,
               taken: Callable[[int], list[dict]] | None = None) -> list[str]:
    """Every checker; ``taken``, the input evidence when the history comes with it (``evidence``)."""
    out = tool_records(h) + ingress(h, allow, taken) + table_granted(h, allow) + confinement(h) + member_records(h) \
        + acyclic(h) + declared_contracts(h) + registered_members(h)
    if records is not None:  # SEL3–SEL13 commit by commit, from the Lean statements
        from .contracts import contract_violations
        out += contract_violations(h, records, allow)
    if records is not None:
        out += session_flows(h, records) + interaction(h, records)
    return out


# ---- SEL-03: the interaction lifecycle (interaction-lifecycle.md §6; Formal v0.1.2 SEL10, SEL7.3) ----
#
# Written from the rules, not from the implementation, and named by rule tags
# (``[interaction/<rule>]``). The properties are checked over one retained history (a restore
# replaces the journal after its point: I-14): a resolution, once mirrored, never changes, what was
# removed stays removed, and an identity is unique over the whole retained history, not only while
# it is retained. The Formal obligations each tag covers:
#
#   message    ``response μ = (ι, u, r)`` and ``reply μ = (κ, r)``: a message names what it is about
#   result     ``ResultsGrounded``; ``U``'s own answers are marked, listed, and never a task result
#   respond    I1, I2: one dispatch occurrence per response, carrying it, through ι
#   responder  ``ResponsesAuthorized``: U's policy and the question's ``mayRespond``, fixed
#   admitted   ``ResponseAdmitted``: the service resolves only by a response it read, from a user its
#              recorded question admits, and tells the resolution to no other
#   identity   ``IdentityAllocated``, ``IdentityInjective``, ``KeptWithEntry``
#   announced  ``Announced``: what the service tells is in its view or its final state
#   mirror     ``Observed``: what U records of a question, it had, or read in that commit
#   withdrawn  a withdrawn question gives no response a result
#   service    a resolution is told, once for each response, and never lost
#   reclaim    T0 for the service's entries; R5 for U's prompts

SETTLED_PROMPTS = 64
OWN_ANSWERS = {  # what U may answer to a request it dispatched to nobody, by operation (user-api.md)
    "respond": {"unknown_prompt", "not_authorized", "not_permitted", "not_responder"},
    "delegate": {"denied", "not_permitted", "bad_request", "quota"},
    "revoke": {"not_permitted", "bad_request"},
    "task": {"bad_target", "bad_request", "unresolved_effects", "closed"},
    "open": {"bad_target", "unresolved_effects"},
    "message": {"unknown_conversation", "closed", "bad_request", "unresolved_effects"},
    "steer": {"unknown_conversation", "closed", "bad_request"},
    "configure": {"unknown_conversation", "closed", "bad_request"},     # and ``not_settable: <field>``
    "inspect": {"unknown_conversation", "closed"},
    "stop": {"unknown_conversation", "already_stopped", "closed"},
    "close": {"unknown_conversation", "closed"},
    "refresh": {"unknown_conversation", "closed"},
    "file": {"no_files", "bad_request", "quota", "not_permitted"},
    "resolve": {"unknown_effect", "closed", "bad_request"},
    "end": {"bad_request", "not_permitted"},
}


ANY_OWN = {"too_large", "bad_request", "unknown_op"}  # R9: refused before anything of it was kept; an op U does not know
LATE_OWN = {"result_too_large"}  # R9: what a dispatch answered, above the room reserved for it


def _own_answer(op: Any, out: Any, conversations: dict) -> bool:
    """``out`` is one of the answers U gives by itself: a listed refusal, or the outcome of what U
    itself did (a delegation added, a conversation opened, the session ended)."""
    if not isinstance(out, dict) or len(out) != 1:
        return False
    if "refused" in out:  # any other operation: ``bad_request`` only
        return out["refused"] in OWN_ANSWERS.get(op, set()) | ANY_OWN \
            or op == "configure" and isinstance(out["refused"], str) and out["refused"].startswith("not_settable: ")
    ok = out.get("ok")
    if op == "delegate":
        return ok == {}
    if op == "revoke":
        return isinstance(ok, dict) and set(ok) == {"revoked"}
    if op == "open":
        return isinstance(ok, dict) and set(ok) == {"conversation"} and ok["conversation"] in conversations
    if op == "resolve":                     # of an effect whose Agent has ended: the decision is U's
        return isinstance(ok, dict) and set(ok) == {"resolution"}
    return op == "end" and isinstance(ok, dict) and set(ok) <= {"cleanup_required"}


def _what(m: Any) -> tuple:
    """What a question is: its kind, that kind's fields, and the conversation it is asked in (of a
    ``Prompt`` or of ``U``'s record of it)."""
    get = m.get if isinstance(m, dict) else lambda f, d=None: getattr(m, f, d)
    return get("kind", "question"), get("about"), get("conversation")


def _chan(x: Any) -> str | None:
    """The channel key of an end, as states and steps write it."""
    if isinstance(x, dict) and "chan" in x:
        return key(x["chan"])
    return None


def _messages(value: Any) -> list:
    from entelia.wire import Payload
    from entelia_std import protocol as P
    out = []
    for m, n in Payload.from_json(value).items():
        for cls in (P.Respond, P.Resolved, P.NotAdmitted, P.Prompt, P.Withdraw, P.Release, P.Reply, P.Call):
            v = cls.from_bytes(m)
            if type(v) is cls:
                out += [v] * n
                break
    return out


def _moved(rec: dict, op: str) -> list[tuple]:
    return [(_chan(st["ep"]), m) for st in rec.get("steps") or [] if st["op"] == op for m in _messages(st["value"])]


def written(rec: dict) -> list[tuple]:
    """The messages a commit's record writes, decoded: ``(channel key, message)``."""
    return _moved(rec, "write")


def _chan_of_prompt(pid: Any) -> str | None:
    """The channel key of a prompt's User API id: its channel's name, parts joined by ``.``
    (user-api.md: a prompt is named by its channel ι)."""
    return pid.replace(".", ":") if isinstance(pid, str) else None


def _named(m: Any, ck: str | None) -> bool:
    """The message names the channel it is on."""
    try:
        return m.iota is not None and key(m.iota) == ck
    except (TypeError, ValueError, KeyError, AttributeError, StopIteration):
        return False


def _may_respond(q: dict, u: Any) -> bool:
    return q.get("responders") is None or u in q["responders"]


def _users(x: Any) -> Any:
    return sorted(set(x)) if isinstance(x, list) else x


def _question_settled(x: dict, r: dict) -> bool:
    """A response to a question that state ``x`` of ``U`` records settled: nothing more happens to it,
    so an acknowledgement may retire it without a result (SEL7.3 I0 lets it retire any entry)."""
    return r.get("op") == "respond" and any(
        _chan(p["iota"]) == _chan_of_prompt(r.get("prompt")) and p["status"] in ("resolved", "withdrawn")
        for p in x.get("prompts", []))


def interaction(h: Sequence[Snapshot], records: Sequence[dict], settled_prompts: int = SETTLED_PROMPTS) -> list[str]:
    """SEL10 and the interaction part of SEL7.3, through ``U``'s mirror and the Interaction service,
    commit by commit (``records[i-1]`` takes ``h[i-1]`` to ``h[i]``)."""
    from entelia_std import protocol as P
    bad: list[str] = []

    def fail(tag: str, i: int, cre: str, why: str) -> None:
        bad.append(f"[interaction/{tag}] J≤{i} {cre}: {why}")

    responds: dict[str, list] = {}  # ι → the requests a Respond was written for
    turned_down: dict[str, set] = {}  # ι → those of them U read a refusal for
    admitted: dict[str, set] = {}  # ι → the requests whose Respond the service read and may answer
    resolveds: dict[str, list] = {}  # ι → [(i, request)] Resolved written on it
    resolved_by_service: dict[str, tuple] = {}  # ι → (i, answer, by, service)
    settled_at: dict[tuple, int] = {}  # (U, prompt) → the commit that settled it
    dropped: set = set()  # (U, prompt)
    removed_ids: set = set()  # (service, ι)
    owner_of: dict = {}  # ι → (service, the call's via, key): the one call it ever identified
    sent_as: dict = {}  # (U, seq) → (channel key, call key): the call that dispatched it
    bound: dict = {}  # (service, channel key) → the highest release read on it

    def pid(p: dict) -> str:
        return _chan(p["iota"]) or ""

    for i in range(1, min(len(h), len(records) + 1)):
        a, b, rec = h[i - 1], h[i], records[i - 1]
        actor, steps = rec["actor"], rec.get("steps") or []  # every record names its actor (as ``Commit`` reads it)
        reads, writes = _moved(rec, "read"), _moved(rec, "write")

        def state(s: Snapshot, cre: str, type_: str) -> dict | None:
            return s.states[cre][1] if s.states.get(cre, ("",))[0] == type_ else None

        ui = [y for y in (state(a, actor, "std.ui"), state(b, actor, "std.ui")) if y is not None]  # view, final
        for ck, m in writes:
            if isinstance(m, (P.Respond, P.Resolved, P.NotAdmitted)) and not _named(m, ck):
                fail("message", i, actor, f"{type(m).__name__} on {ck} names {m.iota}")
            if isinstance(m, P.Respond):
                got = responds.setdefault(ck, [])
                if m.request in got or set(got) - turned_down.get(ck, set()):
                    fail("respond", i, actor, f"a second Respond written on ι {ck}")
                got.append(m.request)
            if isinstance(m, P.Resolved):
                told = resolveds.setdefault(ck, [])
                if any(q == m.request for _, q in told):
                    fail("service", i, actor, f"a second Resolved for request {m.request} written on ι {ck}")
                told.append((i, m.request))
                known = resolved_by_service.get(ck)
                # the resolving commit may be this one: the final state is looked at below
                if not any(_chan(e.get("iota")) == ck and e.get("st") == "done"
                           and e.get("out") == P.ok({"answer": m.answer, "by": m.by}) for y in ui for e in y["record"]):
                    fail("announced", i, actor, f"Resolved on ι {ck}, recorded neither in the view nor at the end")
                if known is not None and (known[1], known[2]) != (m.answer, m.by):
                    fail("service", i, actor, f"Resolved on ι {ck} is not the service's committed resolution")
            if isinstance(m, P.Prompt) and ui and not any(
                    _chan(e.get("iota")) == ck and e["req"].get("question") == m.question
                    and (e["req"].get("kind", "question"), e["req"].get("about"), e["req"].get("conversation")) == _what(m)
                    and all(_users(e["req"].get(f)) == _users(getattr(m, f)) for f in ("responders", "observers"))
                    for y in ui for e in y["record"]):
                fail("announced", i, actor, f"the prompt told on ι {ck} is not the recorded question")
            if isinstance(m, P.Reply) and ui and "ok" in m.out and not any(
                    _chan(e["via"]) == ck and e["key"] == m.key and e.get("out") == m.out for y in ui for e in y["record"]):
                fail("announced", i, actor, f"the result of call {m.key} on {ck} told, recorded neither in the view nor at the end")

        # -- U: the mirror, its responses, its reclamation ---------------------------------------
        for cre, x1 in b.of("std.session").items():
            x0 = state(a, cre, "std.session")
            P0 = {pid(p): p for p in (x0 or {}).get("prompts", [])}
            P1 = {pid(p): p for p in x1.get("prompts", [])}
            R0 = (x0 or {}).get("requests", {})
            R1 = x1.get("requests", {})
            view_allowed = sorted({x0["principal"], *(d for d, sc in x0.get("delegations", []) if "respond" in sc)}) if x0 else None
            for k, p in P1.items():
                q = P0.get(k)
                if q is None:
                    if (cre, k) in dropped:
                        fail("reclaim", i, cre, f"prompt {k} recorded again after it was dropped")
                    if p["status"] != "pending":
                        fail("mirror", i, cre, f"prompt {k} taken as {p['status']}, not pending")
                    # U's own policy: the principal and the respond delegates of the commit's view
                    if view_allowed is not None and sorted(p.get("allowed") or []) != view_allowed:
                        fail("responder", i, cre, f"prompt {k}: allowed {p.get('allowed')} is not the view's principal and respond delegates {view_allowed}")
                    # the question and its restrictions: exactly what the prompt read on ι carried
                    carried = [m for ck, m in reads if ck == k and isinstance(m, P.Prompt)] if actor == cre else []
                    if not any((m.question, _what(m)) == (p.get("question"), _what(p)) for m in carried):
                        fail("mirror", i, cre, f"prompt {k} recorded without reading that question on ι")
                    for f in ("responders", "observers"):
                        if carried and _users(p.get(f)) != _users(getattr(carried[0], f)):
                            fail("responder", i, cre, f"prompt {k}: {f} {p.get(f)} is not the question's {getattr(carried[0], f)}")
                    continue
                if any(p.get(f) != q.get(f) for f in ("allowed", "responders", "observers")):
                    fail("responder", i, cre, f"prompt {k}: who may answer or observe it changed")
                if (p.get("question"), _what(p)) != (q.get("question"), _what(q)):
                    fail("mirror", i, cre, f"prompt {k}: its question changed")
                if q["status"] == "resolved" and (p["status"] != "resolved" or (p.get("answer"), p.get("by")) != (q.get("answer"), q.get("by"))):
                    fail("mirror", i, cre, f"prompt {k}: a resolution changed ({q['status']} → {p['status']})")
                elif q["status"] == "withdrawn" and p["status"] != "withdrawn":
                    fail("mirror", i, cre, f"prompt {k}: withdrawn, then {p['status']}")
                elif q["status"] == "pending" and p["status"] == "resolved":
                    settled_at[(cre, k)] = i
                    if actor != cre or not any(ck == k and isinstance(m, P.Resolved) and _named(m, ck)
                                               and (m.answer, m.by) == (p.get("answer"), p.get("by")) for ck, m in reads):
                        fail("mirror", i, cre, f"prompt {k} resolved without reading that resolution on ι")
                elif q["status"] == "pending" and p["status"] == "withdrawn":
                    settled_at[(cre, k)] = i
                    ch = b.channels.get(k)
                    if ch is None or ch["+"]["owner"] != cre or ch["-"]["owner"] != cre \
                            or ch["+"].get("h") or ch["-"].get("h"):
                        fail("mirror", i, cre, f"prompt {k} withdrawn without ι whole in U, nothing unread")
                    if resolveds.get(k):
                        fail("mirror", i, cre, f"prompt {k} withdrawn although its resolution was written on ι")
            for k, q in P0.items():
                if k in P1:
                    continue
                dropped.add((cre, k))
                if q["status"] == "pending":
                    fail("reclaim", i, cre, f"pending prompt {k} dropped")
                    continue
                # R5: no response left in the commit's result names it (a release in the same commit
                # removes the responses first: the prompt goes with them, not before)
                if any(r.get("op") == "respond" and _chan_of_prompt(r.get("prompt")) == k for r in R1.values()):
                    fail("reclaim", i, cre, f"prompt {k} dropped while an unreleased response names it")
                t = settled_at.get((cre, k))
                if t is not None:
                    later = sum(1 for (c2, k2), t2 in settled_at.items() if c2 == cre and k2 != k and t2 >= t)
                    # R9: fewer are kept when they take more than half the headroom, but always the last
                    kept = sum(len(codec.encode(p)) for k2, p in {**P0, **P1}.items() if settled_at.get((cre, k2), -1) >= t)
                    if later < settled_prompts and not (later and kept > STATE // 16):
                        fail("reclaim", i, cre, f"prompt {k} dropped among the last {settled_prompts} settled")
            for rk, r in R1.items():
                r0 = R0.get(rk)
                was, now = (r0 or {}).get("status"), r.get("status")
                responding = r.get("op") == "respond"
                pk = _chan_of_prompt(r.get("prompt")) if responding else None
                p = P1.get(pk) if pk is not None else None
                if p is not None and r.get("by") not in (p.get("allowed") or []):
                    fail("responder", i, cre, f"response {rk} by {r.get('by')}, not allowed by U's policy for prompt {r['prompt']}")
                if p is not None and not _may_respond(p, r.get("by")):
                    fail("responder", i, cre, f"response {rk} by {r.get('by')}, outside the question's responders for prompt {r['prompt']}")

                # ResultsGrounded, for every operation: a task result needs the dispatch, and a reply
                # naming it read in this commit; the only other answer is one of U's own, marked
                if now != "done" and (r.get("out") is not None or r.get("own")):
                    fail("result", i, cre, f"request {rk} has the answer {r.get('out')} while {now}")
                if now == "done" and was != "done":
                    if r.get("own"):
                        out = r.get("out") if isinstance(r.get("out"), dict) else {}
                        late = out.get("refused") in LATE_OWN or isinstance(out.get("ok"), dict) and "result_too_large" in out["ok"]
                        if late:
                            most = room_of({**r, "status": "dispatched"})
                            if not any((ck, m.key) == sent_as.get((cre, rk)) and len(codec.encode(m.out)) > most
                                       for ck, m in reads if isinstance(m, P.Reply)):
                                fail("result", i, cre, f"request {rk}: no answer above {most} bytes was read")
                            continue
                        returned = any((ck, m.key) == sent_as.get((cre, rk)) for ck, m in reads if isinstance(m, P.Call))
                        if (was == "dispatched" or (cre, rk) in sent_as) and not (returned and P.outcome(out) == "refused"):
                            fail("result", i, cre, f"request {rk} was dispatched, and answered by U itself")
                        if not _own_answer(r.get("op"), r.get("out"), x1.get("conversations") or {}):
                            fail("result", i, cre, f"{r.get('op')} {rk}: {r.get('out')} is no answer of U's own")
                    else:
                        if responding:
                            grounded = any(
                                ck == pk and _named(m, ck) and str(m.request) == rk
                                and (isinstance(m, P.Resolved) and r.get("out") == P.ok({"answer": m.answer, "by": m.by})
                                     or isinstance(m, P.NotAdmitted) and r.get("out") == P.refused(m.why))
                                for ck, m in reads if isinstance(m, (P.Resolved, P.NotAdmitted)))
                        else:
                            grounded = any((ck, m.key) == sent_as.get((cre, rk)) and m.out == r.get("out")
                                           for ck, m in reads if isinstance(m, P.Reply))
                        if actor != cre or was != "dispatched" or not grounded:
                            fail("result", i, cre, f"request {rk} ({was}) got the result {r.get('out')} with no reply to its dispatch read")
                            if p is not None and p["status"] == "withdrawn":
                                fail("withdrawn", i, cre, f"response {rk} to withdrawn prompt {pk} got a result")

                if now == "dispatched" and was != "dispatched":
                    if responding:
                        ours = [m for ck, m in writes if ck == pk and isinstance(m, P.Respond)]
                        if actor != cre or len(ours) != 1 or (str(ours[0].request), ours[0].answer, ours[0].principal) != (rk, r.get("answer"), r.get("by")):
                            fail("respond", i, cre, f"response {rk} dispatched without its one Respond on ι")
                        if pk is not None and P0.get(pk, {}).get("status", "pending") != "pending":
                            fail("respond", i, cre, f"response {rk} written for prompt {r['prompt']}, {P0[pk]['status']} in the view")
                    else:
                        for c in x1.get("calls", []):
                            if str(c.get("request")) == rk and c not in (x0 or {}).get("calls", []):
                                sent_as[(cre, rk)] = (_chan(c["via"]), c["key"])
            for rk in R0:
                if rk not in R1:
                    sent_as.pop((cre, rk), None)
            if actor == cre:
                for ck, m in reads:
                    if isinstance(m, P.NotAdmitted) and _named(m, ck):
                        turned_down.setdefault(ck, set()).add(m.request)
                for ck, m in writes:
                    if not isinstance(m, P.Respond):
                        continue
                    if ck in P0 and P0[ck]["status"] != "pending":
                        fail("respond", i, cre, f"Respond written on ι {ck}, {P0[ck]['status']} in the view")
                    r = R1.get(str(m.request)) or {}
                    if r.get("status") != "dispatched" or _chan_of_prompt(r.get("prompt")) != ck \
                            or (R0.get(str(m.request)) or {}).get("status") == "dispatched":
                        fail("respond", i, cre, f"Respond on ι {ck} is the dispatch of no recorded response")

        # -- the service: its identities, its admission of a response, its entries' removal -------
        for cre, y1 in b.of("std.ui").items():
            y0 = state(a, cre, "std.ui")
            E0 = {_k(e): e for e in (y0 or {}).get("record", [])}
            E1 = {_k(e): e for e in y1.get("record", [])}
            under = {_chan(e.get("iota")): e for e in E0.values()}  # ι → the call the view records
            made = {key(st["chan"]) for st in steps if st["op"] == "dup"} if actor == cre else set()
            mine = reads if actor == cre else []
            for ck, m in mine:
                if isinstance(m, P.Respond) and ck in under and _named(m, ck) and _may_respond(under[ck]["req"], m.principal):
                    admitted.setdefault(ck, set()).add(m.request)
                if isinstance(m, P.Release):
                    bound[cre, ck] = max(bound.get((cre, ck), 0), m.below)
            for kk, e in E1.items():
                e0, ck = E0.get(kk), _chan(e.get("iota"))
                if ck is None:
                    fail("identity", i, cre, f"call {kk} recorded without its identity")
                    continue
                if owner_of.setdefault(ck, (cre, kk)) != (cre, kk):  # over the whole retained history
                    fail("identity", i, cre, f"the identity {ck} names a second call {kk}")
                if e0 is None:
                    if ck not in made or ck in a.channels:
                        fail("identity", i, cre, f"the identity {ck} of call {kk} was not allocated in the commit that recorded it")
                    if e["st"] != "intent":
                        fail("admitted", i, cre, f"call {kk} recorded as {e['st']}, with no intent in the view")
                    continue
                if e0.get("iota") != e["iota"] or e0["st"] == "done" and e0.get("out") != e.get("out"):
                    fail("identity", i, cre, f"call {kk}: its identity, or its responder, changed while recorded")
                if e["st"] == "done" and e0["st"] != "done":
                    out = (e.get("out") or {}).get("ok") or {}
                    resolved_by_service[ck] = (i, out.get("answer"), out.get("by"), cre)
                    if not any(c == ck and isinstance(m, P.Respond) and _named(m, c)
                               and (m.answer, m.principal) == (out.get("answer"), out.get("by")) for c, m in mine):
                        fail("admitted", i, cre, f"call {kk} resolved without reading that response on its ι {ck}")
                    if not _may_respond(e0["req"], out.get("by")):
                        fail("admitted", i, cre, f"call {kk} resolved by {out.get('by')}, whom its question excludes")
            for ck, m in writes if actor == cre else []:
                if isinstance(m, P.Resolved) and m.request not in admitted.get(ck, set()):
                    fail("admitted", i, cre, f"the resolution of ι {ck} told to request {m.request}, not admitted there")
            # an entry (and with it its identity) goes only by T0: released by its caller (a release
            # read on the call's channel, now or before), or that channel closed; closing ι is no ground
            for kk, e in E0.items():
                via = _chan(e.get("via"))
                if kk in E1 or via not in b.channels:
                    continue
                if not (isinstance(e["key"], int) and e["key"] < bound.get((cre, via), 0)):
                    fail("reclaim", i, cre, f"call {kk} removed, not released, its channel open")
            ids0 = {_chan(x) for x in (y0 or {}).get("ids", [])}
            ids1 = {_chan(x) for x in y1.get("ids", [])}
            for ck in ids0 - ids1:
                removed_ids.add((cre, ck))
                if any(_chan(e.get("iota")) == ck for e in E1.values()):
                    fail("reclaim", i, cre, f"the identity {ck} removed while its call's entry is kept")
            for ck in ids1 - ids0:
                if (cre, ck) in removed_ids:
                    fail("reclaim", i, cre, f"the removed identity {ck} recorded again")
        for ck, (t, _, _, svc) in resolved_by_service.items():
            if resolveds.get(ck):
                continue
            y = b.states.get(svc)
            if y is None or y[0] != "std.ui" or not any(_chan(n.get("iota")) == ck and "why" not in n for n in y[1].get("notices", [])):
                fail("service", i, svc, f"the resolution of ι {ck} (J≤{t}) neither written nor kept to write")
    return bad
