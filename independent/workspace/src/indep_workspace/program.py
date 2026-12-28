"""The Workspace executor `indep.workspace` (workspace.md Part I), on the SDK's standard level.

One handler reads every message: a call is checked (form, end, scope, mode, key) and either refused at once (the
answer recorded and owed) or kept as a job; `release` raises the end's low key; anything else is counted and dropped.
One state function serves: it answers the intent a lost activation left (`uncertain`), sends owed answers, closes
channels given back to it, gives back settled resolvers, serves jobs (a storage job in a `nonrepeatable` Workspace
commits its intent before the storage call and its answer after it), then the ending.

Ends are kept by name (`Endpoint.to_json()`); the state is plain data.

Not offered (declared in `describe`): multi-part uploads (`parts: null`), attachments (`attachment: null`),
`proof`/`reconcile`; hence no sweep (`timed.sweep_ms` is repeated as created, there is nothing to sweep).
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from typing import Any

from entelia import State, StandardExecutor, codec, handle, state
from entelia.wire import Endpoint

from . import requests as R
from .store import ABSENT, Lost, Refused, Store, after_of, cursor

LIMITS = {"read_bytes": 262_144, "list_page": 256, "glob_limit": 256, "search_limit": 100,
          "search_bytes": 4 * 2**20, "max_file_bytes": 262_144, "upload_bytes": 0, "upload_ttl_s": 0}
MAX_WORK = 32            # accepted, unanswered calls (§9)
MAX_RECORDS = 1024       # recorded answers per end not yet released
MAX_UNSETTLED = 64       # per end, calls that may have an effect (tool.md §9; an effect-free read does not count)
MAX_KEPT = 1024          # unsettled calls of every kind together: the record total (tool.md §9); at it `no_room`
RESULT_BYTES = 1 << 20   # the largest result, as encoded (describe.sizes); a larger read is `result_too_large`
MAX_RESOLVERS = 256
PER_ACTIVATION = 8       # jobs served per activation


class WorkspaceState(State):
    resource: str = ""
    root: str = ""                       # the storage directory of `resource`
    effect_class: str = "nonrepeatable"  # or "idempotent" (the creator states no two writers share a path)
    conditional: bool = False
    limits: dict[str, int] = {}          # over LIMITS
    sweep_ms: int | None = None
    scopes: list[Any] = []               # [{end, prefix, mode}]
    manage: Any = None                   # the management end, or null once its channel closed
    resolvers: list[Any] = []            # [{end, calls, rights, asker}]
    stage: str = "open"                  # open | closing | handing | ended
    closer: Any = None                   # the accepted `close` job
    work: list[Any] = []                 # [{end, ep, key, req}]
    outbox: list[Any] = []               # [{ep, msg}]: answers owed, decided by the handler
    records: dict[str, Any] = {}         # end -> key -> {req, out, call_id}
    low: dict[str, int] = {}             # end -> keys below are released
    intent: Any = None                   # a storage job whose call may have been made
    seq: int = 0
    unsettled: list[Any] = []            # [{seq, call_id, end, key, op, since, free, handed}]
    resolutions: dict[str, Any] = {}     # call_id -> {resolution, end}
    strays: int = 0


def text_of(ref: Any) -> str:
    return json.dumps(ref, sort_keys=True, separators=(",", ":"))


def refused(why: str, **detail: Any) -> dict:
    """README §5 (G1): the name alone, or `{why, ...detail}`."""
    return {"refused": {"why": why, **detail} if detail else why}


def now_ms() -> int:
    return int(time.time() * 1000)


def key_ok(key: Any) -> bool:
    return (isinstance(key, int) and not isinstance(key, bool)) or (isinstance(key, str) and 1 <= len(key) <= 128)


class Workspace(StandardExecutor[WorkspaceState]):
    type = "indep.workspace"

    # ---- creation ------------------------------------------------------------------------------------------

    def check(self, before: Any, after: Any) -> bool:
        if before is not None:
            return True
        s = after
        ends = [x.get("end") for x in s.scopes if isinstance(x, dict)] + ([s.manage] if s.manage is not None else [])
        return (bool(s.resource) and len(s.resource) <= 256 and s.root.startswith("/")
                and s.effect_class in ("idempotent", "nonrepeatable")
                and (not s.conditional or s.effect_class == "nonrepeatable")
                and set(s.limits) <= set(LIMITS) and all(v > 0 for v in s.limits.values())
                and (s.sweep_ms is None or s.sweep_ms > 0)
                and all(isinstance(x, dict) and set(x) == {"end", "prefix", "mode"} and R.normal(x["prefix"])
                        and not R.hidden(x["prefix"]) and x["mode"] in ("r", "rw") for x in s.scopes)
                and all(self._ref(e) for e in ends) and len({text_of(e) for e in ends}) == len(ends)
                and s.stage == "open" and not (s.work or s.outbox or s.records or s.unsettled or s.intent))

    @staticmethod
    def _ref(e: Any) -> bool:
        try:
            return Endpoint.from_json(e).to_json() == e
        except Exception:  # noqa: BLE001
            return False

    def lim(self, s: WorkspaceState, name: str) -> int:
        return s.limits.get(name, LIMITS[name])

    def request_bytes(self, s: WorkspaceState) -> int:
        """describe.sizes.request_bytes: the largest content in base64, and room for its path and fields."""
        most = max(self.lim(s, "read_bytes"), self.lim(s, "max_file_bytes"))
        return 4 * ((most + 2) // 3) + 65536

    # ---- who an end is -------------------------------------------------------------------------------------

    @staticmethod
    def role(s: WorkspaceState, end: str) -> tuple[str, Any] | None:
        for x in s.scopes:
            if text_of(x["end"]) == end:
                return "scope", x
        if s.manage is not None and text_of(s.manage) == end:
            return "manage", None
        for r in s.resolvers:
            if text_of(r["end"]) == end:
                return "resolver", r
        return None

    # ---- the handler ---------------------------------------------------------------------------------------

    @handle()
    def received(self, ctx, message) -> None:
        s, via = ctx.state, ctx.via
        if ctx.owns(via.dual):          # a channel given back: what is left on it is read and dropped
            s.strays += 1
            return
        try:
            v = codec.decode(message.payload)
        except codec.EncodingError:
            v = None
        p = v.get("p") if isinstance(v, dict) else None
        if p == "call":
            self.called(ctx, via, v)
        elif p == "release" and isinstance(v.get("below"), int) and not isinstance(v["below"], bool):
            self.released(ctx, text_of(via.to_json()), v["below"])
        else:
            s.strays += 1               # notices (`stop`, `Stop`, …) are read and ignored (§8)

    def called(self, ctx, via: Endpoint, v: dict) -> None:
        s = ctx.state
        key, req = v.get("key"), v.get("req")
        if set(v) != {"p", "key", "req"} or not key_ok(key):
            s.strays += 1
            return
        end, kt = text_of(via.to_json()), json.dumps(key)
        reply = lambda out: s.outbox.append({"ep": via.to_json(), "msg": {"p": "reply", "key": key, "req": req,  # noqa: E731
                                                                         "out": out}})
        rec = s.records.get(end, {}).get(kt)
        if rec is not None:
            reply(rec["out"] if rec["req"] == req else refused("conflict"))
            return
        busy = [j for j in [*s.work, s.intent, s.closer] if j and j["end"] == end and j["key"] == key]
        if busy:
            if busy[0]["req"] == req:
                ctx.defer()              # a repeat waits for the one recorded answer (tool.md §7)
            else:
                reply(refused("conflict"))
            return
        if isinstance(key, int) and key < s.low.get(end, -2**63):
            reply(refused("released"))
            return
        if len(s.work) >= MAX_WORK or len(s.records.get(end, {})) >= MAX_RECORDS:
            ctx.defer()                  # no room: left unread until there is (§9)
            return
        out = self.refusal(s, end, req)
        if out is None:
            s.work.append({"end": end, "ep": via.to_json(), "key": key, "req": req})
            return
        if self.role(s, end) is not None:
            s.records.setdefault(end, {})[kt] = {"req": req, "out": out, "call_id": None}
        reply(out)

    def released(self, ctx, end: str, below: int) -> None:
        s = ctx.state
        if any(j and j["end"] == end and isinstance(j["key"], int) and j["key"] < below
               for j in [*s.work, s.intent, s.closer]):
            ctx.defer()
            return
        s.low[end] = max(below, s.low.get(end, below))
        recs = s.records.get(end, {})
        for kt in [k for k, r in recs.items() if isinstance(json.loads(k), int) and json.loads(k) < below]:
            del recs[kt]

    def refusal(self, s: WorkspaceState, end: str, req: Any) -> dict | None:
        """The refusal of a new call, or None: accepted (workspace.md §3, §5)."""
        if s.stage == "ended":
            return refused("ending")
        role = self.role(s, end)
        if not isinstance(req, dict) or not isinstance(req.get("op"), str):
            return refused("bad_request", field="op")
        op = req["op"]
        if role is None:
            return refused("no_scope")
        if op not in R.ALL:
            return refused("unknown_op")
        kind, scope = role
        if kind == "scope":
            if s.stage != "open" and op not in R.SETTLE:
                return refused("ending")
            if op in R.MANAGE:
                return refused("not_permitted")
        elif kind == "manage":
            if not (s.stage == "handing" and op in ("unsettled", "resolver")):
                if s.stage != "open":
                    return refused("ending")
                if op not in (*R.MANAGE, "describe"):
                    return refused("not_permitted")
        elif op not in R.SETTLE:
            return refused("not_permitted")
        if op not in R.FIELDS:
            return refused("unsupported")
        if len(codec.encode(req)) > self.request_bytes(s):          # a fixed limit of one message (tool.md §5)
            return refused("too_large", size=len(codec.encode(req)), most=self.request_bytes(s))
        field = R.check(req)
        if field is not None:
            return refused("bad_request", field=field)
        if kind != "scope":
            return None
        for path in R.paths(req):
            if R.hidden(path) or not R.within(path, scope["prefix"]):
                return refused("out_of_scope", prefix=scope["prefix"])
        if op in R.CHANGES:
            if scope["mode"] != "rw":
                return refused("read_only")
            if (op in R.CONDITIONAL or "expected_version" in req) and not s.conditional:
                return refused("unsupported")
            if sum(u["end"] == end and not u["free"] for u in s.unsettled) >= MAX_UNSETTLED:
                return refused("unresolved_effects")
        if op in R.STORAGE and len(s.unsettled) >= MAX_KEPT:
            return refused("no_room")                               # capacity at run time, not the message's size
        if op == "write":
            size = len(req["text"].encode()) if "text" in req else len(req["data"]) * 3 // 4
            if size > self.lim(s, "read_bytes"):
                return refused("too_large", size=size, most=self.lim(s, "read_bytes"))
        return None

    # ---- the state function --------------------------------------------------------------------------------

    @state
    def serve(self, ctx) -> None:
        """Waits for calls; sends answers; serves jobs (storage: intent, call, answer); ends after `close`."""
        s = ctx.state
        if s.stage == "ended":
            self.end(ctx)
            return
        if s.intent is not None:                    # a lost activation may have made this call
            job, s.intent = s.intent, None
            self.answer(ctx, job, {"uncertain": None}, job["call_id"])
            ctx.commit()
        self.upkeep(ctx)
        for _ in range(PER_ACTIVATION):
            if not s.work:
                break
            self.serve_one(ctx, s.work.pop(0))
        if not s.work and s.stage in ("closing", "handing"):
            self.closing(ctx)

    def upkeep(self, ctx) -> None:
        """Owed answers sent; channels given back closed (their scope and records go); settled resolvers given back."""
        s = ctx.state
        for o in s.outbox:
            self.send(ctx, o["ep"], o["msg"])
        s.outbox = []
        done = set()
        for e in sorted(ctx.view.endpoints, key=Endpoint.sort_key):
            if e.chan in done or not ctx.owns(e.dual):
                continue
            if ctx.view.unread(e) or ctx.view.unread(e.dual):
                continue
            done.add(e.chan)
            ctx.close(e)
            for x in (e, e.dual):
                self.forget(s, x.to_json())
        for r in list(s.resolvers):
            if not any(u["call_id"] in r["calls"] for u in s.unsettled):
                ep = Endpoint.from_json(r["end"])
                if ctx.owns(ep) and not ctx.owns(ep.dual):
                    ctx.transfer(ep, ep)
                s.resolvers.remove(r)

    @staticmethod
    def forget(s: WorkspaceState, ref: Any) -> None:
        t = text_of(ref)
        s.scopes = [x for x in s.scopes if text_of(x["end"]) != t]
        s.resolvers = [r for r in s.resolvers if text_of(r["end"]) != t]
        if s.manage is not None and text_of(s.manage) == t:
            s.manage = None
        s.records.pop(t, None)
        s.low.pop(t, None)

    def send(self, ctx, ep_ref: Any, msg: dict) -> None:
        ep = Endpoint.from_json(ep_ref)
        if ctx.owns(ep) and not ctx.owns(ep.dual):
            ctx.send(ep, msg)

    def answer(self, ctx, job: dict, out: dict, call_id: str | None = None) -> None:
        s = ctx.state
        if "ok" in out and job["req"]["op"] in R.EFFECT_FREE and len(codec.encode(out)) > RESULT_BYTES:
            out = refused("result_too_large", size=len(codec.encode(out)), most=RESULT_BYTES)   # a read: nothing changed
        if "uncertain" in out:
            out = {"uncertain": {"call_id": call_id}}
            s.unsettled.append({"seq": s.seq, "call_id": call_id, "end": job["end"], "key": job["key"],
                                "op": job["req"]["op"], "since": now_ms(),
                                "free": job["req"]["op"] in R.EFFECT_FREE, "handed": False})
        if self.role(s, job["end"]) is not None:
            s.records.setdefault(job["end"], {})[json.dumps(job["key"])] = {"req": job["req"], "out": out,
                                                                           "call_id": call_id}
        self.send(ctx, job["ep"], {"p": "reply", "key": job["key"], "req": job["req"], "out": out})

    def serve_one(self, ctx, job: dict) -> None:
        s = ctx.state
        op = job["req"]["op"]
        role = self.role(s, job["end"])
        if role is None:                            # its end was given back meanwhile: nobody to answer
            return
        if op not in R.STORAGE:
            out = self.local(ctx, job, role)
            if out is not None:
                self.answer(ctx, job, out)
            return
        s.seq += 1
        call_id = f"{s.resource}:{s.seq}:{secrets.token_hex(6)}"
        if s.effect_class == "nonrepeatable":       # every storage operation runs at most once (§6.1)
            s.intent = {**job, "call_id": call_id}
            ctx.commit()
        out = self.storage(s, job["req"], role[1])
        s.intent = None
        self.answer(ctx, job, out, call_id)
        ctx.commit()

    def storage(self, s: WorkspaceState, req: dict, scope: dict) -> dict:
        """One storage operation: its `ok`, a refusal (nothing changed), or `uncertain`."""
        store = Store(s.root, s.resource)
        op, base = req["op"], req.get("path", scope["prefix"])
        try:
            store.open()
            if op == "stat":
                return {"ok": store.stat(req["path"])}
            if op == "read":
                return {"ok": store.read(req, self.lim(s, "read_bytes"))}
            if op == "list":
                return {"ok": store.list(req, self.lim(s, "list_page"))}
            if op == "glob":
                return {"ok": store.glob(req, base, self.lim(s, "glob_limit"))}
            if op == "search":
                return {"ok": store.search(req, base, self.lim(s, "search_limit"), self.lim(s, "search_bytes"),
                                           self.lim(s, "read_bytes"))}
            expected = req.get("expected_version", ABSENT)
            if op == "write":
                content = req["text"].encode() if "text" in req else base64.b64decode(req["data"], validate=True)
                return {"ok": store.write(req["path"], content, bool(req.get("exclusive")), expected)}
            if op == "delete":
                return {"ok": store.delete(req["path"], expected)}
            if op == "mkdir":
                return {"ok": store.mkdir(req["path"])}
            if op == "move":
                return {"ok": store.move(req["from"], req["to"], expected, req.get("to_version", ABSENT))}
            if op == "edit":
                return {"ok": store.edit(req["path"], req["expected_version"], req["edits"],
                                         self.lim(s, "read_bytes"))}
            raise AssertionError(op)
        except Refused as r:
            detail = {"prefix": scope["prefix"]} if r.why == "out_of_scope" else r.detail
            return refused(r.why, **detail)
        except ValueError:                          # bad base64: nothing was sent
            return refused("bad_request", field="data")
        except Lost:
            return {"uncertain": None}
        except Exception:  # noqa: BLE001 - the storage failed; a change past its rename may have landed
            return {"uncertain": None} if store.landing else refused("unavailable")

    # ---- local operations (no storage call) ---------------------------------------------------------------

    def local(self, ctx, job: dict, role: tuple[str, Any]) -> dict | None:
        s, req = ctx.state, job["req"]
        op, (kind, it) = req["op"], role
        if op == "describe":
            return {"ok": self.describe(s, it if kind == "scope" else None)}
        if op in ("narrow", "derive"):
            prefix, mode = req.get("prefix", it["prefix"]), req.get("mode", it["mode"])
            if not R.within(prefix, it["prefix"]) or R.hidden(prefix) or (mode == "rw" and it["mode"] != "rw"):
                return refused("beyond_scope")
            mine = ctx.duplicate(Endpoint.from_json(job["ep"]))     # lent with the `ok` (README §6)
            s.scopes.append({"end": mine.to_json(), "prefix": prefix, "mode": mode})
            return {"ok": {"ep": mine.dual.to_json()}}
        if op == "holders":
            counts: dict[tuple, int] = {}
            for x in s.scopes:
                counts[(x["prefix"], x["mode"])] = counts.get((x["prefix"], x["mode"]), 0) + 1
            rows = [{"prefix": p, "mode": m, "count": c} for (p, m), c in sorted(counts.items())]
            return {"ok": self.page(rows, req, "scopes")}
        if op == "uploads":
            return {"ok": {"uploads": []}}                         # none is ever staged here
        if op == "cancel_upload":
            return {"ok": {"cancelled": False}}
        if op == "close":
            s.stage, s.closer = "closing", job
            return None
        return self.settle(ctx, job, kind, it)

    def page(self, rows: list, req: dict, name: str) -> dict:
        try:
            at = int(after_of(req.get("cursor"), req) or 0)
        except Refused:
            at = -1
        limit = min(req.get("limit", 64), 64)
        if at < 0:
            return {name: []}
        out: dict = {name: rows[at:at + limit]}
        if at + limit < len(rows):
            out["next"] = cursor(at + limit, req)
        return out

    def describe(self, s: WorkspaceState, scope: dict | None) -> dict:
        cond = s.conditional
        ops = [o for o in (*R.READS, *R.CHANGES, "narrow", "derive", *R.SETTLE, *R.MANAGE)
               if cond or o not in R.CONDITIONAL]
        rev = {o: "sha256:" + hashlib.sha256(json.dumps(
            [o, sorted(R.FIELDS[o].items()), s.effect_class, cond], sort_keys=True).encode()).hexdigest() for o in ops}
        tools = []
        if scope is not None:
            for o in ("read", "list", "glob", "search", "write", "edit", "delete"):
                if o in rev and (scope["mode"] == "rw" or o in R.READS):
                    tools.append({"name": f"workspace_{o}", "description": f"Workspace `{o}` (workspace.md §4.2)",
                                  "operation": o, "input_schema": self.schema(o), "revision": rev[o],
                                  "paths": [k for k, (t, _) in R.FIELDS[o].items() if t == R.PATH],
                                  "answer": "result", "files": "changes" if o in R.CHANGES else "none"})
        return {
            "scope": {"prefix": scope["prefix"], "mode": scope["mode"]} if scope else None,
            "effects": {"class": s.effect_class, "effect_free": list(R.EFFECT_FREE),
                        "repeat_safe": [*R.READS, "mkdir", "narrow", "derive", "holders", "uploads", "close",
                                        "check_effect", "unsettled"],
                        "supersedable": [], "fences": [], "reconcile": False, "unresolved_limit": MAX_UNSETTLED,
                        "retain_results": False},
            "ops": {o: {"revision": r} for o, r in rev.items()},
            "abilities": {"versions": True, "versions_return": True, "conditional": cond, "proof": False,
                          "mkdir": True, "move": "atomic" if cond else "none", "parts": None, "search": True,
                          "attachment": None},
            "limits": {k: self.lim(s, k) for k in LIMITS},
            "timed": {"sweep_ms": s.sweep_ms},
            "sizes": {"request_bytes": self.request_bytes(s), "result_bytes": RESULT_BYTES},   # tool.md §4.3
            "offer": {"tools": tools},
        }

    @staticmethod
    def schema(op: str) -> dict:
        kinds = {R.PATH: {"type": "string"}, "str": {"type": "string"}, "int": {"type": "integer"},
                 "bool": {"type": "boolean"}, "version?": {"type": ["string", "null"]},
                 "edits": {"type": "array", "items": {"type": "object", "properties": {
                     "old": {"type": "string"}, "new": {"type": "string"}}, "required": ["old", "new"]}}}
        fields = R.FIELDS[op]
        return {"type": "object", "properties": {k: kinds[t] for k, (t, _) in fields.items()},
                "required": [k for k, (_, need) in fields.items() if need], "additionalProperties": False}

    # ---- settlement (tool.md §4.2, §5) --------------------------------------------------------------------

    def settle(self, ctx, job: dict, kind: str, it: Any) -> dict:
        s, req, end = ctx.state, job["req"], job["end"]
        op = req["op"]
        mine = [u for u in s.unsettled
                if (kind == "scope" and u["end"] == end) or (kind == "resolver" and u["call_id"] in it["calls"])
                or (kind == "manage" and not u["handed"])]
        if op == "unsettled":
            rows = [{"call_id": u["call_id"], "key": u["key"], "op": u["op"], "since": u["since"]} for u in mine]
            return {"ok": self.page(rows, req, "calls")}
        if op == "resolver":
            calls, rights = req["calls"], req["rights"]
            ids = {u["call_id"] for u in mine}
            if not set(calls) <= ids:
                return refused("unknown_call")
            if kind == "resolver" and not set(rights) <= set(it["rights"]):
                return refused("not_permitted")
            if any(r["asker"] == end and set(r["calls"]) == set(calls) and set(r["rights"]) == set(rights)
                   for r in s.resolvers):
                return refused("already_given")
            if len(s.resolvers) >= MAX_RESOLVERS:
                return refused("too_many_resolvers")
            made = ctx.duplicate(Endpoint.from_json(job["ep"]))
            s.resolvers.append({"end": made.to_json(), "calls": list(calls), "rights": list(rights), "asker": end})
            for u in s.unsettled:
                if kind == "manage" and u["call_id"] in calls:
                    u["handed"] = True
            return {"ok": {"ep": made.dual.to_json()}}
        cid = req["call_id"]
        visible = (cid in it["calls"]) if kind == "resolver" else (
            any(u["call_id"] == cid for u in mine)
            or s.resolutions.get(cid, {}).get("end") == end
            or any(r.get("call_id") == cid for r in s.records.get(end, {}).values()))
        need = {"check_effect": "check"}.get(op, "settle")
        if kind == "resolver" and need not in it["rights"]:
            return refused("not_permitted")
        if not visible:
            return refused("unknown_call")
        entry = next((u for u in s.unsettled if u["call_id"] == cid), None)
        if op == "reconcile":
            return refused("unsupported")                            # no proof on this backend
        if op == "check_effect":
            base = {"fenced": None, "at": now_ms()}
            if cid in s.resolutions:
                return {"ok": {"allowed": False, "why": "already_resolved", **base,
                               "resolution": s.resolutions[cid]["resolution"]}}
            if entry is None:
                return {"ok": {"allowed": False, "why": "not_uncertain", **base}}
            return {"ok": {**self.judge(entry, req["disposition"]), **base}}
        res = req["resolution"]                                      # record_resolution
        bad = self.bad_resolution(res, cid)
        if bad:
            return refused("bad_request", field=bad)
        if cid in s.resolutions:
            first = s.resolutions[cid]["resolution"]
            if first["resolution_id"] == res["resolution_id"]:
                return {"ok": {"recorded": first["resolution_id"]}}
            return refused("already_resolved")
        if entry is None:
            return refused("disallowed", cause="not_uncertain")
        j = self.judge(entry, res["disposition"])
        if not j["allowed"]:
            return refused("disallowed", cause=j["why"])
        s.resolutions[cid] = {"resolution": res, "end": entry["end"]}
        while len(s.resolutions) > 256:
            del s.resolutions[next(iter(s.resolutions))]
        s.unsettled.remove(entry)
        rec = s.records.get(entry["end"], {}).get(json.dumps(entry["key"]))
        if rec is not None:                                          # the call asked again gets its decision
            d = res["disposition"]
            rec["out"] = ({"ok": {"resolved": "happened"}} if d == "happened" else
                          refused("resolved", disposition="not_happened") if d == "not_happened" else
                          {"ok": {"resolved": "superseded", "by": res["superseded_by"]}})
        return {"ok": {"recorded": res["resolution_id"]}}

    @staticmethod
    def judge(entry: dict, disposition: str) -> dict:
        """What may close an unsettled call here: nothing is ever fenced on a filesystem (§6.3)."""
        if disposition == "happened":     # no result is kept (`retain_results: false`) (tool.md §5, C4)
            return {"allowed": True, "basis": "statement", "kept": False}
        if disposition == "not_happened" and entry["free"]:
            return {"allowed": True, "basis": "no_effect"}
        return {"allowed": False, "why": "may_still_complete"}

    @staticmethod
    def bad_resolution(res: dict, cid: str) -> str | None:
        types = {"resolution_id": str, "call_id": str, "disposition": str, "by": str, "at": int, "basis": str,
                 "retry": str}
        for k, t in types.items():
            if not isinstance(res.get(k), t) or isinstance(res.get(k), bool):
                return k
        if not set(res) <= {*types, "under", "evidence", "note", "superseded_by"}:
            return "resolution"
        if res["call_id"] != cid:
            return "call_id"
        if res["disposition"] not in ("happened", "not_happened", "superseded"):
            return "disposition"
        if res["retry"] not in ("none", "new_call_allowed"):
            return "retry"
        if res["disposition"] == "superseded" and (not isinstance(res.get("superseded_by"), str)
                                                    or res["retry"] != "none"):
            return "superseded_by"
        for k in ("evidence", "note"):
            if k in res and (not isinstance(res[k], str) or len(res[k]) > 1024):
                return k
        try:
            if len(codec.encode(res)) > 16 * 1024:
                return "resolution"
        except codec.EncodingError:
            return "resolution"
        return None

    # ---- ending (§8) ---------------------------------------------------------------------------------------

    def closing(self, ctx) -> None:
        """Answers `close` once nothing is in flight, handing over the oldest unsettled entries (README §5)."""
        s = ctx.state
        if s.intent is not None:
            return
        if s.stage == "handing":
            if all(u["handed"] for u in s.unsettled):
                s.stage = "ended"
            return
        pending = [u for u in s.unsettled if not u["handed"]]
        first = pending[:64]
        out: dict = {"unknown": [{"call_id": u["call_id"], "what": {"op": u["op"]}} for u in first], "resolvers": []}
        if first and s.manage is not None:
            made = ctx.duplicate(Endpoint.from_json(s.manage))
            calls = [u["call_id"] for u in first]
            s.resolvers.append({"end": made.to_json(), "calls": calls, "rights": ["check", "settle"],
                                "asker": text_of(s.manage)})
            out["resolvers"] = [{"ep": made.dual.to_json(), "calls": calls}]
            for u in first:
                u["handed"] = True
        if len(pending) > len(first):
            out["more"] = True
            s.stage = "handing"
        else:
            s.stage = "ended"
        self.answer(ctx, s.closer, {"ok": out})
        s.closer = None

    def end(self, ctx) -> None:
        """Answers what is owed, gives every end back, then terminates in a later activation."""
        s = ctx.state
        if not ctx.view.endpoints:
            ctx.terminate()
            return
        for o in s.outbox:
            self.send(ctx, o["ep"], o["msg"])
        s.outbox = []
        done = set()
        for e in sorted(ctx.view.endpoints, key=Endpoint.sort_key):
            if e.chan in done:
                continue
            if ctx.owns(e.dual):
                if not (ctx.view.unread(e) or ctx.view.unread(e.dual)):
                    done.add(e.chan)
                    ctx.close(e)
            else:
                ctx.transfer(e, e)
        s.scopes, s.resolvers, s.manage = [], [], None
