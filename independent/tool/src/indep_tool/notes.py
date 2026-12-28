"""``indep.notes``: a key-value notes store as a Tool (tool.md Part I), written with the Entelia SDK only.

**Operations** (``call {key, req}``; README §1):

- ``describe {}`` → ``ok {tool, ends, effects, ops, timed, offer}`` (tool.md §4.3);
- ``put {name, value}`` → ``ok {name, version}``; ``get {name}`` → ``ok {name, value, version}`` or
  ``refused(not_found)``; ``list {prefix?, limit?, cursor?}`` → ``ok {notes: [{name, version}], next?}``;
  ``delete {name}`` → ``ok {name, deleted: bool}``;
- ``narrow {ops}`` → ``ok {ep}``: a new calling end carrying only ``ops`` (never more than the asking end);
- the settlement operations of tool.md §4.2: ``check_effect``, ``record_resolution``, ``resolver``, ``reconcile``,
  ``unsettled``.

**Class** ``nonrepeatable``: every operation that reaches the store (put, get, list, delete) is recorded as an intent
in a commit, reserved in the store's ledger, sent once, and its result committed with its reply. A Worker lost after
the reservation leaves an ``uncertain {call_id}`` answer; the Tool never sends the call again. put and delete are
effects; get and list are effect-free: an uncertain get or list closes ``not_happened`` on ``no_effect`` and does not
count toward the 64 of its end (tool.md §6, §9). Unsettled calls are kept in this Tool's own state, never in a shared
ledger: it ends only once every one is settled.

**Sizes** (tool.md §4.3, §9). ``describe.sizes``: a request up to ``REQUEST_BYTES`` (its JSON in UTF-8) is never
``too_large``; no result is above ``RESULT_BYTES``. Its record (recorded answers, text keys' included, and calls) holds
at most ``RECORD_LIMIT`` entries: at it, a new call other than settlement is ``refused(no_room)``.

**Ends.** Every end of the Tool's channel is a calling end (``ends: "open"``), unless the creation says ``"bound"``:
then only the ends named at creation (``bound``, ``manage``) and ends made by ``narrow`` carry operations, and a plain
duplicate gets ``refused(unbound)``. Resolver ends carry only the settlement rights they were made with.

**Ending.** The ``stop`` notice on the ``manage`` end: new calls are refused ``ending``; calls already read are
answered; settlement goes on while any call is unsettled; then every end is given back and the Tool ends.

**Structure** (README §8a). Handlers validate and digest into state only. The one state function ``serve`` sends,
lends, gives back, calls the store and commits: one store call per commit.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from entelia.errors import RetryLater
from entelia.standard import StandardExecutor, State, Unhandled, handle, state
from entelia.wire import Endpoint

from . import store as backend
from .store import now_ms

TYPE = "indep.notes"
CLASS = "nonrepeatable"
STORE_OPS = ("put", "get", "list", "delete")
EFFECT_OPS = ("put", "delete")
SETTLE_OPS = ("check_effect", "record_resolution", "resolver", "reconcile", "unsettled")
CALL_OPS = ("describe", "narrow", *STORE_OPS, *SETTLE_OPS)
UNRESOLVED_LIMIT = 64        # tool.md §9
RESOLVER_LIMIT = 256         # tool.md §9
VALUE_MAX = 16 * 1024
NAME_MAX = 256
TEXT_MAX = 1024              # evidence, note
RESOLUTION_MAX = 16 * 1024   # tool.md §9
REQUEST_BYTES = 80 * 1024    # a value at VALUE_MAX characters of 4 bytes each, a name and the rest fit
RESULT_BYTES = 96 * 1024     # the largest of get (name, value), list (64 names) and unsettled (64 calls)
RECORD_LIMIT = 4096          # entries of the record together (tool.md §9, the record total)
DISPOSITIONS = ("happened", "not_happened", "superseded")

INPUT_SCHEMAS: dict[str, dict] = {
    "put": {"type": "object", "properties": {"name": {"type": "string", "minLength": 1, "maxLength": NAME_MAX},
                                             "value": {"type": "string", "maxLength": VALUE_MAX}},
            "required": ["name", "value"], "additionalProperties": False},
    "get": {"type": "object", "properties": {"name": {"type": "string", "minLength": 1, "maxLength": NAME_MAX}},
            "required": ["name"], "additionalProperties": False},
    "list": {"type": "object", "properties": {"prefix": {"type": "string", "maxLength": NAME_MAX},
                                              "limit": {"type": "integer", "minimum": 1, "maximum": 64},
                                              "cursor": {"type": "string"}}, "additionalProperties": False},
    "delete": {"type": "object", "properties": {"name": {"type": "string", "minLength": 1, "maxLength": NAME_MAX}},
               "required": ["name"], "additionalProperties": False},
}
DESCRIPTIONS = {"put": "Store a note under a name, replacing any note of that name.",
                "get": "Read the note of a name.",
                "list": "List note names (with their versions), in name order, paged.",
                "delete": "Delete the note of a name."}


def _canon(v: Any) -> str:
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def revision(op: str) -> str:
    """tool.md §4.3: a digest of what the operation takes and does (its input schema and the Tool's class)."""
    return "sha256:" + hashlib.sha256(_canon({"op": op, "input_schema": INPUT_SCHEMAS[op], "class": CLASS})
                                      .encode()).hexdigest()


def etext(e: Endpoint) -> str:
    return _canon(e.to_json())


def etext_of(e: dict) -> str:
    return _canon(e["ref"])


def ktext(key: Any) -> str:
    return _canon(key)


class NotesState(State):
    # creation
    store: str = ""                       # the store's directory (outside Entelia)
    manage: Endpoint | None = None        # the creator's end: also the only end whose `stop` is taken
    ends_mode: str = "open"               # "open" | "bound"
    bound: list[Endpoint] = []            # with "bound": the ends that carry every operation
    effect_deadline_ms: int = 30000       # the deadline fence, fixed at creation (tool.md §4.3, F1)
    # running
    format: int = 1
    ends: dict[str, Any] = {}             # end text -> EndRec (below)
    calls: dict[str, Any] = {}            # call_id -> CallRec (below)
    outbox: list[Any] = []                # [{"to": Ref, "msg"}]: replies with no record (released, conflict, unbound)
    seq: int = 0                          # orders the calls to the store as they were read
    stopping: bool = False
    strays: int = 0                       # messages that could never be taken


# EndRec  = {"ref": Ref, "kind": "calling" | "resolver", "ops": [op] | None (every op), "below": int | None,
#            "recs": {key text: Rec}; resolver only: "names": [call_id], "rights": ["check" | "settle"],
#            "by": end text of the asker}
# Rec     = {"key", "req", "owed": int, "out": Out | None, "work": None | "store" | "lend" | "reconcile",
#            "cid": call_id | None}
# CallRec = {"end": end text, "key", "op", "req", "n": order read, "phase": "new" | "intent" | "done" | "uncertain",
#            "since": ms | None, "deadline": ms | None, "resolution": Resolution | None}
# Invariants: a CallRec in "new" or "intent" has its Rec; an unsettled CallRec ("uncertain", no resolution) is never
# removed; a Rec with "out" None has "work" set.


def _ok(v: Any) -> dict:
    return {"ok": v}


def _no(why: Any) -> dict:
    return {"refused": why}


def _reply(rec: dict, out: dict) -> dict:
    return {"p": "reply", "key": rec["key"], "req": rec["req"], "out": out}


class Notes(StandardExecutor[NotesState]):
    type = TYPE

    def check(self, before: Any, after: Any) -> bool:
        return after.ends_mode in ("open", "bound") and after.effect_deadline_ms > 0 and bool(after.store)

    # ==== handlers: validate and digest into state ==============================================================

    @handle()
    def received(self, ctx, m: Unhandled) -> None:
        s, via = ctx.state, ctx.via
        v = m._value if isinstance(m._value, dict) else {}
        p = v.get("p")
        if p == "call" and set(v) == {"p", "key", "req"}:
            self._call(s, via, v["key"], v["req"])
        elif p == "release" and isinstance(v.get("below"), int) and not isinstance(v.get("below"), bool):
            self._release(s, via, v["below"])
        elif p == "stop":
            if s.manage is not None and via == s.manage:
                s.stopping = True
            # from any other end: read, no effect (tool.md §8)
        else:
            s.strays += 1

    # ---- the envelope (tool.md §4.1, §5, §7) --------------------------------------------------------------------

    def _end(self, s: NotesState, via: Endpoint) -> dict | None:
        t = etext(via)
        e = s.ends.get(t)
        if e is None:
            if s.ends_mode == "bound" and not (via == s.manage or via in s.bound):
                return None
            e = s.ends[t] = {"ref": via.to_json(), "kind": "calling", "ops": None, "below": None, "recs": {}}
        return e

    def _call(self, s: NotesState, via: Endpoint, key: Any, req: Any) -> None:
        if not (isinstance(key, int) and not isinstance(key, bool) or isinstance(key, str) and 1 <= len(key) <= 128):
            s.strays += 1                      # no key a reply could carry
            return
        e = self._end(s, via)
        if e is None:
            s.outbox.append({"to": via.to_json(), "msg": {"p": "reply", "key": key, "req": req, "out": _no("unbound")}})
            return
        rec = e["recs"].get(ktext(key))
        if rec is not None:
            if rec["req"] == req:
                rec["owed"] += 1               # a repeat: the one recorded answer, once there is one (§7)
            else:
                s.outbox.append({"to": e["ref"], "msg": {"p": "reply", "key": key, "req": req, "out": _no("conflict")}})
            return
        if isinstance(key, int) and e["below"] is not None and key < e["below"]:
            s.outbox.append({"to": e["ref"], "msg": {"p": "reply", "key": key, "req": req, "out": _no("released")}})
            return
        op = req.get("op") if isinstance(req, dict) else None
        if op not in SETTLE_OPS and self._kept(s) >= RECORD_LIMIT:     # run out of room, not too large (tool.md §5)
            s.outbox.append({"to": e["ref"], "msg": {"p": "reply", "key": key, "req": req, "out": _no("no_room")}})
            return
        rec = {"key": key, "req": req, "owed": 1, "out": None, "work": None, "cid": None}
        e["recs"][ktext(key)] = rec
        rec["out"] = self._request(s, e, rec)

    def _release(self, s: NotesState, via: Endpoint, below: int) -> None:
        e = s.ends.get(etext(via))
        if e is None:
            return
        e["below"] = max(below, e["below"] if e["below"] is not None else below)
        for kt, rec in list(e["recs"].items()):
            if isinstance(rec["key"], int) and rec["key"] < e["below"] and rec["out"] is not None and not rec["owed"]:
                del e["recs"][kt]
                self._forget(s, rec)

    def _forget(self, s: NotesState, rec: dict) -> None:
        """A call's record leaves with its recorded answer, unless it is unsettled (tool.md §8)."""
        cid = rec["cid"] if rec["work"] == "store" else None
        if cid is not None and cid in s.calls and not self._unsettled(s.calls[cid]):
            del s.calls[cid]

    # ---- one request: its answer now, or ``None`` with the work recorded ------------------------------------------

    def _request(self, s: NotesState, e: dict, rec: dict) -> dict | None:
        req = rec["req"]
        op = req.get("op") if isinstance(req, dict) else None
        if not isinstance(op, str):
            return _no("bad_request")
        if op not in CALL_OPS:
            return _no("unknown_op")
        if e["kind"] == "resolver" and op not in SETTLE_OPS:
            return _no("not_permitted")
        if e["kind"] == "calling" and e["ops"] is not None and op not in e["ops"] and op != "describe":
            return _no("not_permitted")
        if s.stopping and op not in SETTLE_OPS and op != "describe":
            return _no("ending")
        if len(_canon(req).encode()) > REQUEST_BYTES:
            return _no("too_large")
        return getattr(self, "_op_" + op)(s, e, rec, req)

    def _op_describe(self, s, e, rec, req) -> dict:
        return _ok(describe(s)) if set(req) == {"op"} else _no("bad_request")

    def _op_narrow(self, s, e, rec, req) -> dict | None:
        ops = req.get("ops")
        if set(req) != {"op", "ops"} or not isinstance(ops, list) or not ops \
                or not all(isinstance(o, str) and o in CALL_OPS and o != "describe" for o in ops) \
                or len(set(ops)) != len(ops):
            return _no("bad_request")
        if e["ops"] is not None and not set(ops) <= set(e["ops"]):
            return _no("not_permitted")
        rec["work"] = "lend"
        return None

    # ---- the store's operations ---------------------------------------------------------------------------------

    def _op_put(self, s, e, rec, req):
        return self._store_call(s, e, rec, req, {"name", "value"}, set())

    def _op_get(self, s, e, rec, req):
        return self._store_call(s, e, rec, req, {"name"}, set())

    def _op_delete(self, s, e, rec, req):
        return self._store_call(s, e, rec, req, {"name"}, set())

    def _op_list(self, s, e, rec, req):
        return self._store_call(s, e, rec, req, set(), {"prefix", "limit", "cursor"})

    def _store_call(self, s, e, rec, req, need: set, may: set) -> dict | None:
        fields = set(req) - {"op"}
        if not need <= fields <= need | may:
            return _no("bad_request")
        if "name" in req and not (isinstance(req["name"], str) and 1 <= len(req["name"]) <= NAME_MAX):
            return _no("bad_request")
        if any(f in req and not (isinstance(req[f], str) and len(req[f]) <= NAME_MAX) for f in ("prefix", "cursor")):
            return _no("bad_request")
        if "limit" in req and not (isinstance(req["limit"], int) and not isinstance(req["limit"], bool)
                                   and 1 <= req["limit"] <= 64):
            return _no("bad_request")
        if "value" in req:
            if not isinstance(req["value"], str):
                return _no("bad_request")
            if len(req["value"]) > VALUE_MAX:
                return _no("too_large")
        if req["op"] in EFFECT_OPS and self._held(s, etext_of(e)) >= UNRESOLVED_LIMIT:
            return _no("unresolved_effects")
        s.seq += 1
        cid = f"{req['op']}-{secrets.token_hex(8)}"
        sent = dict(req, limit=req.get("limit", 64)) if req["op"] == "list" else req
        s.calls[cid] = {"end": etext_of(e), "key": rec["key"], "op": req["op"], "req": sent, "phase": "new", "n": s.seq,
                        "since": None, "deadline": None, "resolution": None}
        rec["cid"], rec["work"] = cid, "store"
        return None

    @staticmethod
    def _unsettled(c: dict) -> bool:
        return c["phase"] == "uncertain" and c["resolution"] is None

    def _held(self, s: NotesState, end: str) -> int:
        """Unsettled calls of an end that may have an effect, and such calls in flight (each may become one): tool.md
        §9's bound. An effect-free get or list does not count (C2)."""
        return sum(1 for c in s.calls.values() if c["end"] == end and c["op"] in EFFECT_OPS
                   and (self._unsettled(c) or c["phase"] in ("new", "intent")))

    @staticmethod
    def _kept(s: NotesState) -> int:
        """The record total: every recorded answer of every end, and every call kept."""
        return sum(len(e["recs"]) for e in s.ends.values()) + len(s.calls)

    # ---- settlement (tool.md §4.2, §5) --------------------------------------------------------------------------

    def _named(self, s: NotesState, e: dict, cid: Any, right: str) -> tuple[dict | None, dict | None]:
        """The call ``cid`` as seen through end ``e``, or the refusal."""
        if not isinstance(cid, str):
            return None, _no("bad_request")
        c = s.calls.get(cid)
        if e["kind"] == "resolver":
            if cid not in e["names"] or c is None:
                return None, _no("unknown_call")
            if right not in e["rights"]:
                return None, _no("not_permitted")
            return c, None
        if c is None or c["end"] != etext_of(e) or c["phase"] in ("new", "intent"):
            return None, _no("unknown_call")
        return c, None

    def _judge(self, c: dict, disposition: str, evidence: Any) -> dict:
        """What ``check_effect`` says of closing ``c`` with ``disposition`` now (tool.md §5, §6)."""
        at = now_ms()
        fenced = "deadline" if c["deadline"] is not None and at > c["deadline"] else None
        if c["resolution"] is not None:
            return {"allowed": False, "why": "already_resolved", "fenced": fenced, "at": at,
                    "resolution": c["resolution"]}
        if c["phase"] != "uncertain":
            return {"allowed": False, "why": "not_uncertain", "fenced": fenced, "at": at}
        if disposition == "happened":     # no result of an uncertain call was received, so none is kept (C4)
            return {"allowed": True, "basis": "statement", "fenced": fenced, "at": at, "kept": False}
        if disposition == "not_happened":
            if c["op"] not in EFFECT_OPS:
                return {"allowed": True, "basis": "no_effect", "fenced": fenced, "at": at}
            if fenced is None:
                return {"allowed": False, "why": "may_still_complete", "fenced": None, "at": at}
            if not evidence:
                return {"allowed": False, "why": "evidence_required", "fenced": fenced, "at": at}
            return {"allowed": True, "basis": "inspected", "fenced": fenced, "at": at}
        # superseded: no operation of this Tool is supersedable (describe.effects.supersedable is empty)
        return {"allowed": False, "why": "not_superseding", "fenced": fenced, "at": at}

    @staticmethod
    def _shape(req: dict, need: set[str], may: set[str]) -> bool:
        return need <= set(req) <= need | may

    def _op_check_effect(self, s, e, rec, req) -> dict:
        if not self._shape(req, {"op", "call_id", "disposition"}, {"by", "evidence"}):
            return _no("bad_request")
        d = req["disposition"]
        if d not in DISPOSITIONS or (d == "superseded") != ("by" in req) \
                or "by" in req and not isinstance(req["by"], str) \
                or "evidence" in req and not (isinstance(req["evidence"], str) and len(req["evidence"]) <= TEXT_MAX):
            return _no("bad_request")
        c, no = self._named(s, e, req["call_id"], "check")
        return no or _ok(self._judge(c, d, req.get("evidence")))

    def _op_record_resolution(self, s, e, rec, req) -> dict:
        if not self._shape(req, {"op", "call_id", "resolution"}, set()):
            return _no("bad_request")
        c, no = self._named(s, e, req["call_id"], "settle")
        if no:
            return no
        r = req["resolution"]
        if not _resolution_ok(r, req["call_id"]):
            return _no("bad_request")
        if c["resolution"] is not None:
            same = c["resolution"]["resolution_id"] == r["resolution_id"]
            return _ok({"recorded": r["resolution_id"]}) if same else _no("already_resolved")
        j = self._judge(c, r["disposition"], r.get("evidence"))
        if not j["allowed"]:
            return _no({"why": "disallowed", "cause": j["why"]})
        c["resolution"] = r
        return _ok({"recorded": r["resolution_id"]})

    def _op_resolver(self, s, e, rec, req) -> dict | None:
        if not self._shape(req, {"op", "calls", "rights"}, set()):
            return _no("bad_request")
        calls, rights = req["calls"], req["rights"]
        if not (isinstance(calls, list) and calls and all(isinstance(x, str) for x in calls)
                and len(set(calls)) == len(calls) and isinstance(rights, list) and rights
                and all(x in ("check", "settle") for x in rights) and len(set(rights)) == len(rights)):
            return _no("bad_request")
        for cid in calls:
            c = s.calls.get(cid)
            mine = cid in e["names"] if e["kind"] == "resolver" else (c is not None and c["end"] == etext_of(e))
            if not mine or c is None or not self._unsettled(c):
                return _no("unknown_call")
        if e["kind"] == "resolver" and not set(rights) <= set(e["rights"]):
            return _no("not_permitted")
        asker = etext_of(e)
        for r in s.ends.values():
            if r["kind"] == "resolver" and r["by"] == asker and set(calls) <= set(r["names"]) \
                    and set(rights) <= set(r["rights"]):
                return _no("already_given")
        lending = sum(1 for x in s.ends.values() for y in x["recs"].values()
                      if y["work"] == "lend" and y["out"] is None and y["req"]["op"] == "resolver")
        if sum(1 for r in s.ends.values() if r["kind"] == "resolver") + lending >= RESOLVER_LIMIT:
            return _no("too_many_resolvers")
        rec["work"] = "lend"
        return None

    def _op_reconcile(self, s, e, rec, req) -> dict | None:
        if not self._shape(req, {"op", "call_id"}, set()):
            return _no("bad_request")
        c, no = self._named(s, e, req["call_id"], "settle")
        if no:
            return no
        if c["resolution"] is not None:
            return _no({"why": "already_resolved", "resolution": c["resolution"]})
        if c["phase"] != "uncertain":
            return _no("unknown_call")
        rec["cid"], rec["work"] = req["call_id"], "reconcile"
        return None

    def _op_unsettled(self, s, e, rec, req) -> dict:
        if not self._shape(req, {"op"}, {"limit", "cursor"}):
            return _no("bad_request")
        limit = req.get("limit", 64)
        if not (isinstance(limit, int) and not isinstance(limit, bool) and 1 <= limit <= 64) \
                or "cursor" in req and not isinstance(req["cursor"], str):
            return _no("bad_request")
        after = None
        if "cursor" in req:
            try:
                since, cid = json.loads(req["cursor"])
                after = (int(since), str(cid))
            except (ValueError, TypeError):
                return _no("bad_request")
        mine = sorted((c["since"], cid, c) for cid, c in s.calls.items() if self._unsettled(c)
                      and (cid in e["names"] if e["kind"] == "resolver" else c["end"] == etext_of(e)))
        if after is not None:
            mine = [x for x in mine if (x[0], x[1]) > after]
        page = mine[:limit]
        out: dict[str, Any] = {"calls": [{"call_id": cid, "key": c["key"], "op": c["op"], "since": since}
                                         for since, cid, c in page]}
        if len(mine) > limit:
            out["next"] = _canon([page[-1][0], page[-1][1]])
        return _ok(out)

    # ==== the state function ==================================================================================

    @state
    def serve(self, ctx) -> None:
        """Waits for: calls, releases, the `stop` notice, ends given back. Sends: replies, lent ends, settled resolvers
        given back, every end given back at the end. Calls the store: one call per commit, each after its intent is
        committed. Next: itself; it ends the Tool once stopping and nothing is owed, in flight or unsettled."""
        s = ctx.state
        if s.stopping and not ctx.view.endpoints:
            ctx.terminate()                                  # the first commit of this activation; nothing owned
            return
        self._lend(ctx)
        self._upkeep(ctx)
        new = [c for c in s.calls.values() if c["phase"] == "new"]
        if new:                                              # README §4: the intent first, never sent unrecorded
            at = now_ms()
            for c in new:
                c["phase"], c["since"], c["deadline"] = "intent", at, at + s.effect_deadline_ms
            ctx.commit()
        for cid in sorted((c for c, x in s.calls.items() if x["phase"] == "intent"), key=lambda c: s.calls[c]["n"]):
            self._attempt(ctx, cid)
        for e in list(s.ends.values()):
            for rec in e["recs"].values():
                if rec["work"] == "reconcile" and rec["out"] is None:
                    self._reconcile(ctx, e, rec)
        self._upkeep(ctx)
        if s.stopping and self._quiet(s):
            self._give_all_back(ctx)

    # ---- lending: resolvers and narrowed ends ---------------------------------------------------------------------

    def _lend(self, ctx) -> None:
        s = ctx.state
        for t, e in list(s.ends.items()):
            for rec in e["recs"].values():
                if rec["work"] != "lend" or rec["out"] is not None:
                    continue
                req = rec["req"]
                mine = ctx.duplicate(Endpoint.from_json(e["ref"]))   # the asker owns the other end of it
                new = {"ref": mine.to_json(), "below": None, "recs": {}}
                if req["op"] == "resolver":
                    new.update(kind="resolver", ops=None, names=list(req["calls"]), rights=list(req["rights"]), by=t)
                else:
                    new.update(kind="calling", ops=list(req["ops"]))
                s.ends[etext(mine)] = new
                rec["out"] = _ok({"ep": mine.dual.to_json()})

    # ---- upkeep: owed replies, settled resolvers back, given-back channels closed ---------------------------------

    def _upkeep(self, ctx) -> None:
        s = ctx.state
        for o in s.outbox:
            ctx.send(Endpoint.from_json(o["to"]), o["msg"])
        s.outbox = []
        owned = set(ctx.view.endpoints)
        for t, e in list(s.ends.items()):
            ref = Endpoint.from_json(e["ref"])
            if ref not in owned:
                continue
            for rec in e["recs"].values():
                if rec["owed"] and rec["out"] is not None:
                    for _ in range(rec["owed"]):
                        ctx.send(ref, _reply(rec, self._answer(s, rec)))
                    rec["owed"] = 0
            if e["kind"] == "resolver" and ref.dual not in owned \
                    and not any(cid in s.calls and self._unsettled(s.calls[cid]) for cid in e["names"]) \
                    and not any(r["out"] is None for r in e["recs"].values()):
                ctx.transfer(ref, ref)                       # tool.md §2: a settled resolver goes back by itself
                self._drop_end(s, t)
        for ref in sorted(owned, key=Endpoint.sort_key):
            if ref.sign == "+" and ref.dual in owned and not ctx.view.unread(ref) and not ctx.view.unread(ref.dual):
                ctx.close(ref)                               # an end given back to us: both ends are ours
                self._drop_end(s, etext(ref))
                self._drop_end(s, etext(ref.dual))
        ctx.commit()

    def _drop_end(self, s: NotesState, t: str) -> None:
        e = s.ends.pop(t, None)
        for rec in (e or {}).get("recs", {}).values():
            self._forget(s, rec)

    def _answer(self, s: NotesState, rec: dict) -> dict:
        """The recorded answer; for a settled call asked again under its key, its resolution (tool.md §5)."""
        c = s.calls.get(rec["cid"]) if rec["work"] == "store" else None
        r = c["resolution"] if c else None
        if r is None:
            return rec["out"]
        if r["disposition"] == "happened":
            return _ok({"resolved": "happened"})
        if r["disposition"] == "superseded":
            return _ok({"resolved": "superseded", "by": r["superseded_by"]})
        return _no({"why": "resolved", "disposition": "not_happened"})

    # ---- the store: one call per commit ---------------------------------------------------------------------------

    def _attempt(self, ctx, cid: str) -> None:
        s = ctx.state
        c = s.calls[cid]
        st = backend.Store(s.store)
        try:
            first = st.reserve(cid, c["deadline"])
        except backend.NotSent:
            raise RetryLater(1000) from None                 # nothing reserved or sent; the intent stays committed
        out: dict
        if not first:
            out = {"uncertain": {"call_id": cid}}            # an earlier attempt may have reached the store
        else:
            try:
                got = st.apply(cid, c["req"], c["deadline"])
                out = _no("not_found") if got.get("missing") else _ok(got)
            except backend.Rejected as r:
                out = _no(r.kind)                            # the store said it did nothing
            except (backend.NotSent, backend.Unknown):
                out = {"uncertain": {"call_id": cid}}        # reserved: the ledger says an attempt was made
        c["phase"] = "uncertain" if "uncertain" in out else "done"
        e = s.ends.get(c["end"])
        rec = e["recs"].get(ktext(c["key"])) if e else None
        if rec is not None:
            rec["out"] = out
            if rec["owed"] and Endpoint.from_json(e["ref"]) in ctx.view.endpoints:
                ctx.send(Endpoint.from_json(e["ref"]), _reply(rec, out))
                rec["owed"] = 0
        elif c["phase"] == "done":
            del s.calls[cid]
        ctx.commit()

    def _reconcile(self, ctx, e: dict, rec: dict) -> None:
        s = ctx.state
        cid = rec["cid"]
        c = s.calls.get(cid)
        if c is None or c["resolution"] is not None:
            rec["out"] = _ok({"disposition": c["resolution"]["disposition"]}) if c else _no("unknown_call")
        else:
            d = backend.Store(s.store).lookup(cid, c["deadline"])
            if d != "unknown":                               # tool.md §5: the Tool records it itself
                c["resolution"] = {"resolution_id": f"reconciled:{cid}", "call_id": cid, "disposition": d,
                                   "by": TYPE, "at": now_ms(), "basis": "reconciled",
                                   "retry": "new_call_allowed" if d == "not_happened" else "none"}
            rec["out"] = _ok({"disposition": d})
        ref = Endpoint.from_json(e["ref"])
        if rec["owed"] and ref in ctx.view.endpoints:
            ctx.send(ref, _reply(rec, rec["out"]))
            rec["owed"] = 0
        ctx.commit()

    # ---- ending ---------------------------------------------------------------------------------------------------

    def _quiet(self, s: NotesState) -> bool:
        return not s.outbox and not any(c["phase"] in ("new", "intent") or self._unsettled(c) for c in s.calls.values()) \
            and all(r["out"] is not None and not r["owed"] for e in s.ends.values() for r in e["recs"].values())

    def _give_all_back(self, ctx) -> None:
        """Every end goes back to its holder (README §6), unread calls with it; the next activation, owning nothing,
        ends the Tool."""
        s = ctx.state
        for ref in sorted(ctx.view.endpoints, key=Endpoint.sort_key):
            if ref.dual in ctx.view.endpoints:
                if ref.sign == "+":
                    ctx.close(ref)
            else:
                ctx.transfer(ref, ref)
        s.ends, s.calls = {}, {}
        ctx.commit()


def _resolution_ok(r: Any, cid: str) -> bool:
    """tool.md §4.2's Resolution."""
    if not isinstance(r, dict) or len(_canon(r)) > RESOLUTION_MAX:
        return False
    need = {"resolution_id", "call_id", "disposition", "by", "at", "basis", "retry"}
    if not need <= set(r) <= need | {"under", "evidence", "note", "superseded_by"}:
        return False
    if not (isinstance(r["resolution_id"], str) and r["resolution_id"] and r["call_id"] == cid
            and r["disposition"] in DISPOSITIONS and isinstance(r["by"], str) and isinstance(r["basis"], str)
            and isinstance(r["at"], int) and not isinstance(r["at"], bool)
            and r["retry"] in ("none", "new_call_allowed")):
        return False
    if any(f in r and not (isinstance(r[f], str) and len(r[f]) <= TEXT_MAX) for f in ("evidence", "note")):
        return False
    if (r["disposition"] == "superseded") != ("superseded_by" in r):
        return False
    return r["disposition"] != "superseded" or r["retry"] == "none"


def describe(s: NotesState) -> dict:
    return {
        "tool": TYPE,
        "ends": s.ends_mode,
        "effects": {"class": CLASS, "repeat_safe": ["get", "list"], "effect_free": ["get", "list"],
                    "supersedable": [], "fences": ["deadline"], "effect_deadline_ms": s.effect_deadline_ms,
                    "reconcile": True, "unresolved_limit": UNRESOLVED_LIMIT, "retain_results": False},
        "ops": {op: {"revision": revision(op)} for op in STORE_OPS},
        "timed": {},
        "sizes": {"request_bytes": REQUEST_BYTES, "result_bytes": RESULT_BYTES},
        "offer": {"tools": [{"name": f"notes_{op}", "description": DESCRIPTIONS[op], "operation": op,
                             "input_schema": INPUT_SCHEMAS[op], "revision": revision(op), "answer": "result",
                             "files": "none"} for op in STORE_OPS]},
    }
